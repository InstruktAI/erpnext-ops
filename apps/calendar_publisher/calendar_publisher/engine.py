"""High-level bounded execution engine for check, preview, run, migrate, cleanup, and rotate-key."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from calendar_publisher.crypto import (
    EnvelopeContext,
    read_key_file,
    reencrypt_grant_file,
)
from calendar_publisher.google_auth import (
    OfflineTokenManager,
    load_oauth_grant_file,
)
from calendar_publisher.google_calendar import GoogleCalendarRuntimeAdapter
from calendar_publisher.locking import exclusive_run_lock
from calendar_publisher.models import (
    CREDENTIAL_SLOT_ERP_API_TOKEN,
    CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT,
    CREDENTIAL_SLOT_OWNERSHIP_KEY,
    PACKAGE_NAME,
    STATE_SCHEMA_VERSION,
    AbsenceMappingConfig,
    ActionKind,
    ApiCallCounts,
    AuthorizationError,
    BoundedResult,
    CivilSpan,
    CommandName,
    CommandOutcome,
    ConfigValidationError,
    DesiredOccurrence,
    ExitCode,
    FailureClass,
    MappingConfig,
    ObservedEvent,
    PublisherConfig,
    PublisherError,
    PublisherState,
    RedactedAlert,
    ResultStatus,
    RunMetrics,
    SourceAbsence,
    SourceUnavailableError,
    TimedSpan,
    load_config,
)
from calendar_publisher.projection import (
    plan_cleanup,
    plan_reconciliation,
    project_absence_occurrences,
    project_source_entries,
)
from calendar_publisher.source_erpnext import ErpNextSourceClient, load_erp_api_credentials
from calendar_publisher.state_and_alerts import (
    AlertSink,
    StderrRedactedAlertSink,
    build_redacted_alert,
    ensure_state_dir_clean,
    load_state,
    save_state,
    write_result_file,
)


@dataclass(frozen=True)
class RuntimePaths:
    """Single typed boundary resolving all filesystem paths once at startup."""

    config_file: Path
    credentials_dir: Path
    state_dir: Path
    credential_updates_dir: Path | None = None
    result_file: Path | None = None
    lock_file: Path | None = None
    host_lock_held: bool = False
    envelope_key_file: Path | None = None
    app_id: str = PACKAGE_NAME
    allow_synthetic_loopback: bool = False


def _iso_now(now_fn: Callable[[], datetime]) -> str:
    return now_fn().astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _format_preview_lines(
    *,
    company_key: str,
    mapping: MappingConfig,
    created: int,
    updated: int,
    deleted: int,
    unchanged: int,
    unrelated: int,
    entries: list[str],
) -> list[str]:
    lines = [
        f"Company: {company_key}",
        f"Mapping: {mapping.mapping_id} (enabled={str(mapping.enabled).lower()})",
        f"Destination: {mapping.destination.calendar_id} (ownership={mapping.destination.ownership_mode.value})",
        f"Audience: {mapping.destination.audience} (groups={', '.join(mapping.destination.expected_reader_groups)})",
        f"Planned: create={created} update={updated} delete={deleted} unchanged={unchanged} unrelated_preserved={unrelated}",
    ]
    lines.extend(entries)
    return lines


def _preview_span(span: CivilSpan | TimedSpan | None, timezone: str) -> str:
    if span is None:
        return "[unreadable time)"
    if isinstance(span, CivilSpan):
        return f"[{span.start.isoformat()}..{span.end_exclusive.isoformat()})"
    zone = ZoneInfo(timezone)
    return f"[{span.start.astimezone(zone).isoformat()}..{span.end.astimezone(zone).isoformat()})"


def _preview_entry(symbol: str, desired: DesiredOccurrence, timezone: str) -> list[str]:
    details = [f"      {line}" for line in desired.description.splitlines()]
    return [f"  {symbol} {_preview_span(desired.span, timezone)} {desired.summary}", *details]


def _preview_removal(observed: ObservedEvent, timezone: str) -> str:
    """Name an entry by date and ID only: its text comes from the provider and may have been edited."""
    return f"  - {_preview_span(observed.span, timezone)} managed entry (id={observed.event_id})"


def _build_token_manager(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    now_fn: Callable[[], datetime],
) -> OfflineTokenManager:
    """Load runtime Google OAuth grant enforcing strict custody separation.

    - Hosted guest tmpfs custody (host_lock_held=True): accepts protected 0400 tmpfs grant
      and writes rotated payloads to INSTRUKT_APP_CREDENTIAL_UPDATES_DIR for host re-encryption.
    - Standalone encrypted custody (host_lock_held=False): requires AES-GCM encrypted grant
      and ALWAYS re-encrypts grant_path in place (never writing plaintext to updates dir).
    """
    envelope_key = read_key_file(paths.envelope_key_file) if paths.envelope_key_file is not None else None
    grant_path = paths.credentials_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
    standalone_mode = not paths.host_lock_held
    grant, was_encrypted = load_oauth_grant_file(
        grant_path,
        company_key=config.company_key,
        expected_account=config.expected_google_account,
        expected_token_uri=config.google_oauth_token_url,
        envelope_key=envelope_key,
        require_encrypted=standalone_mode,
        require_runtime_scopes=True,
        allow_synthetic_loopback=config.allow_synthetic_loopback,
        app_id=paths.app_id,
    )
    if standalone_mode:
        update_path: Path | None = grant_path
        encrypt_on_write = True
    else:
        update_path = (
            paths.credential_updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
            if paths.credential_updates_dir is not None
            else (grant_path if was_encrypted else None)
        )
        encrypt_on_write = was_encrypted and paths.credential_updates_dir is None

    return OfflineTokenManager(
        grant,
        company_key=config.company_key,
        update_write_path=update_path,
        encrypt_on_write=encrypt_on_write,
        envelope_key=envelope_key,
        timeout_seconds=config.request_timeout_seconds,
        ca_cert_path=config.ca_cert_path,
        now_fn=now_fn,
    )


def _load_runtime_credentials(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    now_fn: Callable[[], datetime],
    sleep_fn: Callable[[float], None] | None,
) -> tuple[ErpNextSourceClient, OfflineTokenManager, bytes]:
    erp_creds = load_erp_api_credentials(paths.credentials_dir / CREDENTIAL_SLOT_ERP_API_TOKEN)
    ownership_key = read_key_file(paths.credentials_dir / CREDENTIAL_SLOT_OWNERSHIP_KEY)
    grant_client = _build_token_manager(config, paths, now_fn=now_fn)
    source_client = ErpNextSourceClient(config, erp_creds, sleep_fn=sleep_fn)
    return source_client, grant_client, ownership_key


def _load_desired(
    source_client: ErpNextSourceClient,
    config: PublisherConfig,
    mappings: tuple[MappingConfig, ...],
    *,
    ownership_key: bytes,
) -> dict[str, tuple[DesiredOccurrence, ...] | PublisherError]:
    """Read every source the mappings need, before any calendar is touched.

    A refused or changing source concerns only the mappings that publish it, so its failure is
    returned in their place. An unreachable site or a rejected login concerns them all and raises.
    """
    loaded: dict[str, tuple[DesiredOccurrence, ...] | PublisherError] = {}
    absences: tuple[SourceAbsence, ...] | None = None
    for mapping in mappings:
        try:
            if isinstance(mapping, AbsenceMappingConfig):
                if absences is None:
                    absences = source_client.fetch_approved_absences()
                loaded[mapping.mapping_id] = project_absence_occurrences(
                    absences,
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                )
            else:
                loaded[mapping.mapping_id] = project_source_entries(
                    source_client.fetch_entries(mapping),
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                )
        except (SourceUnavailableError, AuthorizationError):
            raise
        except PublisherError as exc:
            exc.mapping_id = mapping.mapping_id
            loaded[mapping.mapping_id] = exc
    return loaded


def _desired_or_raise(
    loaded: dict[str, tuple[DesiredOccurrence, ...] | PublisherError], mapping: MappingConfig
) -> tuple[DesiredOccurrence, ...]:
    outcome = loaded[mapping.mapping_id]
    if isinstance(outcome, PublisherError):
        raise outcome
    return outcome


def _emit_alert(
    sink: AlertSink,
    *,
    company_key: str,
    mapping_id: str,
    failure_class: FailureClass,
    freshness: str,
    retryable: bool,
) -> tuple[RedactedAlert, bool]:
    alert = build_redacted_alert(
        company_key=company_key,
        mapping_id=mapping_id,
        failure_class=failure_class,
        freshness=freshness,
        retryable=retryable,
    )
    try:
        delivered = bool(sink.emit(alert))
    except (OSError, ValueError, RuntimeError):
        delivered = False
    return alert, delivered


def execute_command(
    command: CommandName,
    paths: RuntimePaths,
    *,
    dry_run: bool = False,
    cleanup_mapping_id: str | None = None,
    new_envelope_key_file: Path | None = None,
    alert_sink: AlertSink | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> CommandOutcome:
    """Execute one bounded publisher command with exclusive locking, isolation, and redacted reporting."""
    clock = now_fn or (lambda: datetime.now(UTC))
    sink = alert_sink or StderrRedactedAlertSink()
    now_iso = _iso_now(clock)

    try:
        config = load_config(paths.config_file, allow_synthetic_loopback=paths.allow_synthetic_loopback)
    except PublisherError as exc:
        result = BoundedResult(
            status=ResultStatus.FAILED,
            failure_class=exc.failure_class,
            retryable=exc.retryable,
            state_dirty=False,
            metrics=RunMetrics(errors=1),
        )
        write_result_file(paths.result_file, result)
        alert, delivered = _emit_alert(
            sink,
            company_key="unknown",
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        return CommandOutcome(
            exit_code=exc.exit_code,
            result=result,
            alerts=(alert,),
            alert_delivery_errors=0 if delivered else 1,
            detail=str(exc),
        )

    try:
        with exclusive_run_lock(
            paths.lock_file,
            state_dir=paths.state_dir,
            company_key=config.company_key,
            app_id=paths.app_id,
            host_lock_held=paths.host_lock_held,
        ):
            if command is CommandName.MIGRATE:
                outcome = _run_migrate(paths)
            elif command is CommandName.ROTATE_KEY:
                outcome = _run_rotate_key(config, paths, new_envelope_key_file=new_envelope_key_file)
            elif command is CommandName.CHECK:
                outcome = _run_check(config, paths, sink=sink, now_fn=clock, now_iso=now_iso, sleep_fn=sleep_fn)
            elif command is CommandName.PREVIEW:
                outcome = _run_preview(config, paths, sink=sink, now_fn=clock, now_iso=now_iso, sleep_fn=sleep_fn)
            elif command is CommandName.RUN:
                outcome = _run_sync(config, paths, sink=sink, now_fn=clock, now_iso=now_iso, sleep_fn=sleep_fn)
            elif command is CommandName.CLEANUP:
                outcome = _run_cleanup(
                    config,
                    paths,
                    dry_run=dry_run,
                    only_mapping_id=cleanup_mapping_id,
                    sink=sink,
                    now_fn=clock,
                    now_iso=now_iso,
                    sleep_fn=sleep_fn,
                )
            else:  # pragma: no cover — exhaustive over CommandName
                raise ConfigValidationError(f"unsupported command: {command}")
    except PublisherError as exc:
        result = BoundedResult(
            status=ResultStatus.FAILED,
            failure_class=exc.failure_class,
            retryable=exc.retryable,
            state_dirty=False,
            metrics=RunMetrics(errors=1),
        )
        alert, delivered = _emit_alert(
            sink,
            company_key=config.company_key,
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        outcome = CommandOutcome(
            exit_code=exc.exit_code,
            result=result,
            alerts=(alert,),
            alert_delivery_errors=0 if delivered else 1,
            detail=str(exc),
        )
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        result = BoundedResult(
            status=ResultStatus.FAILED,
            failure_class=FailureClass.RUNTIME_ERROR,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(errors=1),
        )
        alert, delivered = _emit_alert(
            sink,
            company_key=config.company_key,
            mapping_id="global",
            failure_class=FailureClass.RUNTIME_ERROR,
            freshness=now_iso,
            retryable=False,
        )
        outcome = CommandOutcome(
            exit_code=ExitCode.RUNTIME_ERROR,
            result=result,
            alerts=(alert,),
            alert_delivery_errors=0 if delivered else 1,
            detail=f"unexpected runtime error ({type(exc).__name__})",
        )

    write_result_file(paths.result_file, outcome.result)
    return outcome


def _run_migrate(paths: RuntimePaths) -> CommandOutcome:
    state = load_state(paths.state_dir)
    migrated = PublisherState(
        schema_version=STATE_SCHEMA_VERSION,
        unresolved_cleanup=state.unresolved_cleanup,
    )
    save_state(paths.state_dir, migrated)
    return CommandOutcome(
        exit_code=ExitCode.OK,
        result=BoundedResult(
            status=ResultStatus.OK,
            failure_class=FailureClass.NONE,
            retryable=False,
            state_dirty=True,
            metrics=RunMetrics(),
        ),
        detail="state verified and compatible",
    )


def _run_rotate_key(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    new_envelope_key_file: Path | None,
) -> CommandOutcome:
    if paths.envelope_key_file is None or new_envelope_key_file is None:
        raise ConfigValidationError("rotate-key requires both current and new envelope key files")
    old_key = read_key_file(paths.envelope_key_file)
    new_key = read_key_file(new_envelope_key_file)
    grant_path = paths.credentials_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
    grant, was_encrypted = load_oauth_grant_file(
        grant_path,
        company_key=config.company_key,
        expected_account=config.expected_google_account,
        expected_token_uri=config.google_oauth_token_url,
        envelope_key=old_key,
        require_encrypted=True,
        require_runtime_scopes=True,
        allow_synthetic_loopback=config.allow_synthetic_loopback,
        app_id=paths.app_id,
    )
    if not was_encrypted:
        raise ConfigValidationError("rotate-key applies only to standalone encrypted grant envelopes")
    context = EnvelopeContext(
        company_key=config.company_key,
        app_id=paths.app_id,
        account_id=grant.account_email,
        client_id=grant.client_id,
    )
    reencrypt_grant_file(grant_path, old_key=old_key, new_key=new_key, context=context)
    return CommandOutcome(
        exit_code=ExitCode.OK,
        result=BoundedResult(
            status=ResultStatus.OK,
            failure_class=FailureClass.NONE,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(),
        ),
        detail="encrypted grant envelope rotated cleanly",
    )


def _run_check(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    sink: AlertSink,
    now_fn: Callable[[], datetime],
    now_iso: str,
    sleep_fn: Callable[[float], None] | None,
) -> CommandOutcome:
    ensure_state_dir_clean(paths.state_dir)
    source_client, grant_client, ownership_key = _load_runtime_credentials(
        config, paths, now_fn=now_fn, sleep_fn=sleep_fn
    )
    provider = GoogleCalendarRuntimeAdapter(
        config,
        grant_client,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    try:
        loaded = _load_desired(source_client, config, config.mappings, ownership_key=ownership_key)
        source_client.verify_negative_access()
        for mapping in config.mappings:
            _desired_or_raise(loaded, mapping)
            provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
    except PublisherError as exc:
        alert, delivered = _emit_alert(
            sink,
            company_key=config.company_key,
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        return CommandOutcome(
            exit_code=exc.exit_code,
            result=BoundedResult(
                status=ResultStatus.FAILED,
                failure_class=exc.failure_class,
                retryable=exc.retryable,
                state_dirty=False,
                metrics=RunMetrics(errors=1),
            ),
            alerts=(alert,),
            auth_health=grant_client.auth_health,
            api_calls=ApiCallCounts(
                source=source_client.api_calls,
                idp=grant_client.api_calls,
                calendar=provider.api_calls,
            ),
            alert_delivery_errors=0 if delivered else 1,
            detail=str(exc),
        )
    finally:
        source_client.close()
        provider.close()
        grant_client.close()

    return CommandOutcome(
        exit_code=ExitCode.OK,
        result=BoundedResult(
            status=ResultStatus.OK,
            failure_class=FailureClass.NONE,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(),
        ),
        auth_health=grant_client.auth_health,
        api_calls=ApiCallCounts(
            source=source_client.api_calls,
            idp=grant_client.api_calls,
            calendar=provider.api_calls,
        ),
        detail="pre-activation checks passed",
    )


def _run_preview(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    sink: AlertSink,
    now_fn: Callable[[], datetime],
    now_iso: str,
    sleep_fn: Callable[[float], None] | None,
) -> CommandOutcome:
    ensure_state_dir_clean(paths.state_dir)
    source_client, grant_client, ownership_key = _load_runtime_credentials(
        config, paths, now_fn=now_fn, sleep_fn=sleep_fn
    )
    provider = GoogleCalendarRuntimeAdapter(
        config,
        grant_client,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    created = updated = deleted = unchanged = 0
    preview_lines: list[str] = []
    try:
        loaded = _load_desired(source_client, config, config.mappings, ownership_key=ownership_key)
        for mapping in config.mappings:
            desired = _desired_or_raise(loaded, mapping)
            provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
            observed = provider.list_events(mapping.destination.calendar_id, mapping_id=mapping.mapping_id)
            plan = plan_reconciliation(
                desired,
                observed,
                ownership_key=ownership_key,
                company_key=config.company_key,
                site_fqdn=config.site_fqdn,
                accounting_company=config.accounting_company,
                mapping=mapping,
            )
            m_created = m_updated = m_deleted = m_unchanged = 0
            entry_lines: list[str] = []
            for action in plan.actions:
                if action.kind is ActionKind.CREATE and action.desired is not None:
                    m_created += 1
                    entry_lines.extend(_preview_entry("+", action.desired, config.timezone))
                elif action.kind is ActionKind.UPDATE and action.desired is not None:
                    m_updated += 1
                    entry_lines.extend(_preview_entry("~", action.desired, config.timezone))
                elif action.kind is ActionKind.DELETE and action.observed is not None:
                    m_deleted += 1
                    entry_lines.append(_preview_removal(action.observed, config.timezone))
                elif action.kind is ActionKind.UNCHANGED and action.desired is not None:
                    m_unchanged += 1
                    entry_lines.extend(_preview_entry("=", action.desired, config.timezone))
            created += m_created
            updated += m_updated
            deleted += m_deleted
            unchanged += m_unchanged
            preview_lines.extend(
                _format_preview_lines(
                    company_key=config.company_key,
                    mapping=mapping,
                    created=m_created,
                    updated=m_updated,
                    deleted=m_deleted,
                    unchanged=m_unchanged,
                    unrelated=plan.unrelated_count,
                    entries=entry_lines,
                )
            )
    except PublisherError as exc:
        alert, delivered = _emit_alert(
            sink,
            company_key=config.company_key,
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        return CommandOutcome(
            exit_code=exc.exit_code,
            result=BoundedResult(
                status=ResultStatus.FAILED,
                failure_class=exc.failure_class,
                retryable=exc.retryable,
                state_dirty=False,
                metrics=RunMetrics(errors=1),
            ),
            alerts=(alert,),
            auth_health=grant_client.auth_health,
            api_calls=ApiCallCounts(
                source=source_client.api_calls,
                idp=grant_client.api_calls,
                calendar=provider.api_calls,
            ),
            alert_delivery_errors=0 if delivered else 1,
            detail=str(exc),
        )
    finally:
        source_client.close()
        provider.close()
        grant_client.close()

    return CommandOutcome(
        exit_code=ExitCode.OK,
        result=BoundedResult(
            status=ResultStatus.OK,
            failure_class=FailureClass.NONE,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(created=created, updated=updated, deleted=deleted, unchanged=unchanged, errors=0),
        ),
        preview_lines=tuple(preview_lines),
        auth_health=grant_client.auth_health,
        api_calls=ApiCallCounts(
            source=source_client.api_calls,
            idp=grant_client.api_calls,
            calendar=provider.api_calls,
        ),
        detail="preview completed with zero provider mutations",
    )


def _run_sync(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    sink: AlertSink,
    now_fn: Callable[[], datetime],
    now_iso: str,
    sleep_fn: Callable[[float], None] | None,
) -> CommandOutcome:
    ensure_state_dir_clean(paths.state_dir)
    enabled_mappings = tuple(m for m in config.mappings if m.enabled)
    if not enabled_mappings:
        return CommandOutcome(
            exit_code=ExitCode.OK,
            result=BoundedResult(
                status=ResultStatus.OK,
                failure_class=FailureClass.NONE,
                retryable=False,
                state_dirty=False,
                metrics=RunMetrics(),
            ),
            detail="all mappings disabled; zero external calls made",
        )

    source_client, grant_client, ownership_key = _load_runtime_credentials(
        config, paths, now_fn=now_fn, sleep_fn=sleep_fn
    )
    provider = GoogleCalendarRuntimeAdapter(
        config,
        grant_client,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    created = updated = deleted = unchanged = errors = 0
    alert_delivery_errors = 0
    alerts: list[RedactedAlert] = []
    worst_failure: PublisherError | None = None
    succeeded_mappings = 0

    try:
        try:
            loaded = _load_desired(source_client, config, enabled_mappings, ownership_key=ownership_key)
        except PublisherError as exc:
            alert, delivered = _emit_alert(
                sink,
                company_key=config.company_key,
                mapping_id="source",
                failure_class=exc.failure_class,
                freshness=now_iso,
                retryable=exc.retryable,
            )
            return CommandOutcome(
                exit_code=exc.exit_code,
                result=BoundedResult(
                    status=ResultStatus.FAILED,
                    failure_class=exc.failure_class,
                    retryable=exc.retryable,
                    state_dirty=False,
                    metrics=RunMetrics(errors=1),
                ),
                alerts=(alert,),
                auth_health=grant_client.auth_health,
                api_calls=ApiCallCounts(
                    source=source_client.api_calls,
                    idp=grant_client.api_calls,
                    calendar=provider.api_calls,
                ),
                alert_delivery_errors=0 if delivered else 1,
                detail=str(exc),
            )

        for mapping in enabled_mappings:
            try:
                desired = _desired_or_raise(loaded, mapping)
                provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
                observed = provider.list_events(mapping.destination.calendar_id, mapping_id=mapping.mapping_id)
                plan = plan_reconciliation(
                    desired,
                    observed,
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                )
                for action in plan.actions:
                    if action.kind is ActionKind.CREATE and action.desired is not None:
                        provider.create_event_idempotent(
                            mapping.destination.calendar_id,
                            action.desired,
                            initial_incarnation=action.incarnation,
                        )
                        created += 1
                    elif (
                        action.kind is ActionKind.UPDATE and action.desired is not None and action.observed is not None
                    ):
                        provider.update_event_conditional(
                            mapping.destination.calendar_id,
                            action.desired,
                            observed=action.observed,
                            incarnation=action.incarnation,
                        )
                        updated += 1
                    elif action.kind is ActionKind.DELETE and action.observed is not None:
                        provider.delete_event_conditional(
                            mapping.destination.calendar_id,
                            action.observed,
                            mapping_id=mapping.mapping_id,
                        )
                        deleted += 1
                    elif action.kind is ActionKind.UNCHANGED:
                        unchanged += 1
                succeeded_mappings += 1
            except PublisherError as exc:
                errors += 1
                alert, delivered = _emit_alert(
                    sink,
                    company_key=config.company_key,
                    mapping_id=mapping.mapping_id,
                    failure_class=exc.failure_class,
                    freshness=now_iso,
                    retryable=exc.retryable,
                )
                alerts.append(alert)
                if not delivered:
                    alert_delivery_errors += 1
                if worst_failure is None or exc.exit_code > worst_failure.exit_code:
                    worst_failure = exc
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                errors += 1
                wrapped = PublisherError(
                    f"unexpected mapping error ({type(exc).__name__})",
                    failure_class=FailureClass.RUNTIME_ERROR,
                    exit_code=ExitCode.RUNTIME_ERROR,
                    retryable=False,
                    mapping_id=mapping.mapping_id,
                )
                alert, delivered = _emit_alert(
                    sink,
                    company_key=config.company_key,
                    mapping_id=mapping.mapping_id,
                    failure_class=FailureClass.RUNTIME_ERROR,
                    freshness=now_iso,
                    retryable=False,
                )
                alerts.append(alert)
                if not delivered:
                    alert_delivery_errors += 1
                if worst_failure is None or wrapped.exit_code > worst_failure.exit_code:
                    worst_failure = wrapped

        if worst_failure is None:
            status = ResultStatus.OK
            failure_class = FailureClass.NONE
            retryable = False
            exit_code = ExitCode.OK
        else:
            status = ResultStatus.PARTIAL if succeeded_mappings > 0 else ResultStatus.FAILED
            failure_class = worst_failure.failure_class
            retryable = worst_failure.retryable
            exit_code = worst_failure.exit_code

        return CommandOutcome(
            exit_code=exit_code,
            result=BoundedResult(
                status=status,
                failure_class=failure_class,
                retryable=retryable,
                state_dirty=False,
                metrics=RunMetrics(
                    created=created,
                    updated=updated,
                    deleted=deleted,
                    unchanged=unchanged,
                    errors=errors,
                ),
            ),
            alerts=tuple(alerts),
            auth_health=grant_client.auth_health,
            api_calls=ApiCallCounts(
                source=source_client.api_calls,
                idp=grant_client.api_calls,
                calendar=provider.api_calls,
            ),
            alert_delivery_errors=alert_delivery_errors,
            detail="reconciliation completed" if worst_failure is None else str(worst_failure),
        )
    finally:
        source_client.close()
        provider.close()
        grant_client.close()


def _run_cleanup(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    dry_run: bool,
    only_mapping_id: str | None,
    sink: AlertSink,
    now_fn: Callable[[], datetime],
    now_iso: str,
    sleep_fn: Callable[[float], None] | None,
) -> CommandOutcome:
    mappings = tuple(m for m in config.mappings if only_mapping_id in (None, m.mapping_id))
    if not mappings:
        raise ConfigValidationError(f"no configured mapping is named '{only_mapping_id}'")
    prior_state = load_state(paths.state_dir)
    ownership_key = read_key_file(paths.credentials_dir / CREDENTIAL_SLOT_OWNERSHIP_KEY)
    grant_client = _build_token_manager(config, paths, now_fn=now_fn)
    provider = GoogleCalendarRuntimeAdapter(
        config,
        grant_client,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    deleted = errors = 0
    alert_delivery_errors = 0
    succeeded_mappings = 0
    unresolved_mappings = set(prior_state.unresolved_cleanup)
    preview_lines: list[str] = []
    alerts: list[RedactedAlert] = []
    worst_failure: PublisherError | None = None

    try:
        for mapping in mappings:
            try:
                observed = provider.list_events(mapping.destination.calendar_id, mapping_id=mapping.mapping_id)
                plan = plan_cleanup(
                    observed,
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                )
                entry_lines: list[str] = []
                m_deleted = 0
                for action in plan.actions:
                    if action.kind is ActionKind.DELETE and action.observed is not None:
                        if dry_run:
                            m_deleted += 1
                            entry_lines.append(_preview_removal(action.observed, config.timezone))
                        else:
                            provider.delete_event_conditional(
                                mapping.destination.calendar_id,
                                action.observed,
                                mapping_id=mapping.mapping_id,
                            )
                            m_deleted += 1
                            deleted += 1
                if dry_run:
                    deleted += m_deleted
                    preview_lines.extend(
                        _format_preview_lines(
                            company_key=config.company_key,
                            mapping=mapping,
                            created=0,
                            updated=0,
                            deleted=m_deleted,
                            unchanged=0,
                            unrelated=plan.unrelated_count,
                            entries=entry_lines,
                        )
                    )
                else:
                    unresolved_mappings.discard(mapping.mapping_id)
                succeeded_mappings += 1
            except PublisherError as exc:
                errors += 1
                unresolved_mappings.add(mapping.mapping_id)
                alert, delivered = _emit_alert(
                    sink,
                    company_key=config.company_key,
                    mapping_id=mapping.mapping_id,
                    failure_class=exc.failure_class,
                    freshness=now_iso,
                    retryable=exc.retryable,
                )
                alerts.append(alert)
                if not delivered:
                    alert_delivery_errors += 1
                if worst_failure is None or exc.exit_code > worst_failure.exit_code:
                    worst_failure = exc
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                errors += 1
                unresolved_mappings.add(mapping.mapping_id)
                wrapped = PublisherError(
                    f"unexpected cleanup error ({type(exc).__name__})",
                    failure_class=FailureClass.RUNTIME_ERROR,
                    exit_code=ExitCode.RUNTIME_ERROR,
                    retryable=False,
                    mapping_id=mapping.mapping_id,
                )
                alert, delivered = _emit_alert(
                    sink,
                    company_key=config.company_key,
                    mapping_id=mapping.mapping_id,
                    failure_class=FailureClass.RUNTIME_ERROR,
                    freshness=now_iso,
                    retryable=False,
                )
                alerts.append(alert)
                if not delivered:
                    alert_delivery_errors += 1
                if worst_failure is None or wrapped.exit_code > worst_failure.exit_code:
                    worst_failure = wrapped

        state_dirty = False
        if not dry_run:
            new_state = PublisherState(
                schema_version=STATE_SCHEMA_VERSION,
                unresolved_cleanup=tuple(sorted(unresolved_mappings)),
            )
            save_state(paths.state_dir, new_state)
            state_dirty = True

        if worst_failure is None:
            status = ResultStatus.OK
            failure_class = FailureClass.NONE
            retryable = False
            exit_code = ExitCode.OK
        else:
            status = ResultStatus.PARTIAL if succeeded_mappings > 0 else ResultStatus.FAILED
            failure_class = worst_failure.failure_class
            retryable = worst_failure.retryable
            exit_code = worst_failure.exit_code

        return CommandOutcome(
            exit_code=exit_code,
            result=BoundedResult(
                status=status,
                failure_class=failure_class,
                retryable=retryable,
                state_dirty=state_dirty,
                metrics=RunMetrics(deleted=deleted, errors=errors),
            ),
            preview_lines=tuple(preview_lines),
            alerts=tuple(alerts),
            auth_health=grant_client.auth_health,
            api_calls=ApiCallCounts(
                idp=grant_client.api_calls,
                calendar=provider.api_calls,
            ),
            alert_delivery_errors=alert_delivery_errors,
            detail="cleanup completed" if worst_failure is None else str(worst_failure),
        )
    finally:
        provider.close()
        grant_client.close()
