"""High-level bounded execution engine for check, preview, run, migrate, cleanup, and rotate-key."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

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
    AuthHealth,
    BoundedResult,
    CommandName,
    CommandOutcome,
    ConfigValidationError,
    ExitCode,
    FailureClass,
    PublisherConfig,
    PublisherError,
    PublisherState,
    RedactedAlert,
    ResultStatus,
    RunMetrics,
    load_config,
)
from calendar_publisher.projection import plan_cleanup, plan_reconciliation, project_absence_occurrences
from calendar_publisher.source_erpnext import ErpNextSourceClient, load_erp_api_credentials
from calendar_publisher.state_and_alerts import (
    AlertSink,
    CollectingAlertSink,
    build_redacted_alert,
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


def _iso_now(now_fn: Callable[[], datetime]) -> str:
    return now_fn().astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _format_preview_lines(
    *,
    company_key: str,
    mapping: AbsenceMappingConfig,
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


def _load_runtime_credentials(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    now_fn: Callable[[], datetime],
) -> tuple[ErpNextSourceClient, OfflineTokenManager, bytes]:
    erp_creds = load_erp_api_credentials(paths.credentials_dir / CREDENTIAL_SLOT_ERP_API_TOKEN)
    ownership_key = read_key_file(paths.credentials_dir / CREDENTIAL_SLOT_OWNERSHIP_KEY)
    envelope_key = read_key_file(paths.envelope_key_file) if paths.envelope_key_file is not None else None
    grant_path = paths.credentials_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
    grant, was_encrypted = load_oauth_grant_file(
        grant_path,
        company_key=config.company_key,
        expected_account=config.expected_google_account,
        default_token_uri=config.google_oauth_token_url,
        envelope_key=envelope_key,
        app_id=paths.app_id,
    )
    update_path: Path | None = None
    if paths.credential_updates_dir is not None:
        update_path = paths.credential_updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
    elif was_encrypted:
        update_path = grant_path

    token_manager = OfflineTokenManager(
        grant,
        company_key=config.company_key,
        update_write_path=update_path,
        encrypt_on_write=was_encrypted and paths.credential_updates_dir is None,
        envelope_key=envelope_key,
        timeout_seconds=config.request_timeout_seconds,
        ca_cert_path=config.ca_cert_path,
        now_fn=now_fn,
    )
    source_client = ErpNextSourceClient(config, erp_creds)
    return source_client, token_manager, ownership_key


def _emit_alert(
    sink: AlertSink,
    *,
    company_key: str,
    mapping_id: str,
    failure_class: FailureClass,
    freshness: str,
    retryable: bool,
) -> RedactedAlert:
    alert = build_redacted_alert(
        company_key=company_key,
        mapping_id=mapping_id,
        failure_class=failure_class,
        freshness=freshness,
        retryable=retryable,
    )
    sink.emit(alert)
    return alert


def execute_command(
    command: CommandName,
    paths: RuntimePaths,
    *,
    dry_run: bool = False,
    new_envelope_key_file: Path | None = None,
    alert_sink: AlertSink | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> CommandOutcome:
    """Execute one bounded publisher command with exclusive locking, isolation, and redacted reporting."""
    clock = now_fn or (lambda: datetime.now(UTC))
    sink = alert_sink or CollectingAlertSink()
    now_iso = _iso_now(clock)

    try:
        config = load_config(paths.config_file)
    except PublisherError as exc:
        result = BoundedResult(
            status=ResultStatus.FAILED,
            failure_class=exc.failure_class,
            retryable=exc.retryable,
            state_dirty=False,
            metrics=RunMetrics(errors=1),
        )
        write_result_file(paths.result_file, result)
        alert = _emit_alert(
            sink,
            company_key="unknown",
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        return CommandOutcome(exit_code=exc.exit_code, result=result, alerts=(alert,), detail=str(exc))

    try:
        with exclusive_run_lock(paths.lock_file, host_lock_held=paths.host_lock_held):
            if command is CommandName.MIGRATE:
                outcome = _run_migrate(config, paths, now_iso=now_iso)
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
        alert = _emit_alert(
            sink,
            company_key=config.company_key,
            mapping_id=exc.mapping_id or "global",
            failure_class=exc.failure_class,
            freshness=now_iso,
            retryable=exc.retryable,
        )
        outcome = CommandOutcome(exit_code=exc.exit_code, result=result, alerts=(alert,), detail=str(exc))

    write_result_file(paths.result_file, outcome.result)
    return outcome


def _run_migrate(config: PublisherConfig, paths: RuntimePaths, *, now_iso: str) -> CommandOutcome:
    state = load_state(paths.state_dir)
    migrated = PublisherState(
        schema_version=STATE_SCHEMA_VERSION,
        last_run_at=state.last_run_at or now_iso,
        last_successful_scan_at=state.last_successful_scan_at,
        last_status=state.last_status,
        last_failure_class=state.last_failure_class,
        consecutive_failures=state.consecutive_failures,
        oldest_discrepancy_at=state.oldest_discrepancy_at,
        outstanding_work=state.outstanding_work,
        cleanup_backlog=state.cleanup_backlog,
        auth_health=state.auth_health,
        api_calls_last_run=state.api_calls_last_run,
        active_mappings=tuple(m.mapping_id for m in config.mappings if m.enabled),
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
        default_token_uri=config.google_oauth_token_url,
        envelope_key=old_key,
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
    _ = load_state(paths.state_dir)
    source_client, token_manager, ownership_key = _load_runtime_credentials(config, paths, now_fn=now_fn)
    provider = GoogleCalendarRuntimeAdapter(
        config,
        token_manager,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    try:
        snapshot = source_client.verify_source_access()
        for mapping in config.mappings:
            provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
            _ = project_absence_occurrences(
                snapshot.absences,
                ownership_key=ownership_key,
                company_key=config.company_key,
                site_fqdn=config.site_fqdn,
                accounting_company=config.accounting_company,
                mapping=mapping,
            )
    except PublisherError as exc:
        alert = _emit_alert(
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
            detail=str(exc),
        )
    finally:
        source_client.close()
        provider.close()
        token_manager.close()

    return CommandOutcome(
        exit_code=ExitCode.OK,
        result=BoundedResult(
            status=ResultStatus.OK,
            failure_class=FailureClass.NONE,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(),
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
    _ = load_state(paths.state_dir)
    source_client, token_manager, ownership_key = _load_runtime_credentials(config, paths, now_fn=now_fn)
    provider = GoogleCalendarRuntimeAdapter(
        config,
        token_manager,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    created = updated = deleted = unchanged = 0
    preview_lines: list[str] = []
    try:
        snapshot = source_client.fetch_approved_absences()
        for mapping in config.mappings:
            provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
            desired = project_absence_occurrences(
                snapshot.absences,
                ownership_key=ownership_key,
                company_key=config.company_key,
                site_fqdn=config.site_fqdn,
                accounting_company=config.accounting_company,
                mapping=mapping,
            )
            observed = provider.list_events(mapping.destination.calendar_id, mapping_id=mapping.mapping_id)
            plan = plan_reconciliation(
                desired,
                observed,
                ownership_key=ownership_key,
                company_key=config.company_key,
                site_fqdn=config.site_fqdn,
                accounting_company=config.accounting_company,
                mapping=mapping,
                allow_deletions=snapshot.complete,
            )
            m_created = m_updated = m_deleted = m_unchanged = 0
            entry_lines: list[str] = []
            for action in plan.actions:
                if action.kind is ActionKind.CREATE and action.desired is not None:
                    m_created += 1
                    entry_lines.append(
                        f"  + [{action.desired.start_date.isoformat()}..{action.desired.end_date_exclusive.isoformat()}) "
                        f"{action.desired.summary}"
                    )
                elif action.kind is ActionKind.UPDATE and action.desired is not None:
                    m_updated += 1
                    entry_lines.append(
                        f"  ~ [{action.desired.start_date.isoformat()}..{action.desired.end_date_exclusive.isoformat()}) "
                        f"{action.desired.summary}"
                    )
                elif action.kind is ActionKind.DELETE and action.observed is not None:
                    m_deleted += 1
                    entry_lines.append(
                        f"  - [{action.observed.start_date}..{action.observed.end_date}) {action.observed.summary}"
                    )
                elif action.kind is ActionKind.UNCHANGED and action.desired is not None:
                    m_unchanged += 1
                    entry_lines.append(
                        f"  = [{action.desired.start_date.isoformat()}..{action.desired.end_date_exclusive.isoformat()}) "
                        f"{action.desired.summary}"
                    )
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
        alert = _emit_alert(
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
            detail=str(exc),
        )
    finally:
        source_client.close()
        provider.close()
        token_manager.close()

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
    prior_state = load_state(paths.state_dir)
    enabled_mappings = tuple(m for m in config.mappings if m.enabled)
    if not enabled_mappings:
        updated_state = PublisherState(
            schema_version=STATE_SCHEMA_VERSION,
            last_run_at=now_iso,
            last_successful_scan_at=prior_state.last_successful_scan_at,
            last_status=ResultStatus.OK,
            last_failure_class=FailureClass.NONE,
            consecutive_failures=0,
            oldest_discrepancy_at=None,
            outstanding_work=0,
            cleanup_backlog=prior_state.cleanup_backlog,
            auth_health=prior_state.auth_health,
            api_calls_last_run=0,
            active_mappings=(),
        )
        save_state(paths.state_dir, updated_state)
        return CommandOutcome(
            exit_code=ExitCode.OK,
            result=BoundedResult(
                status=ResultStatus.OK,
                failure_class=FailureClass.NONE,
                retryable=False,
                state_dirty=True,
                metrics=RunMetrics(),
            ),
            detail="all mappings disabled; zero external calls made",
        )

    source_client, token_manager, ownership_key = _load_runtime_credentials(config, paths, now_fn=now_fn)
    provider = GoogleCalendarRuntimeAdapter(
        config,
        token_manager,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    created = updated = deleted = unchanged = errors = 0
    alerts: list[RedactedAlert] = []
    worst_failure: PublisherError | None = None
    succeeded_mappings = 0

    try:
        try:
            snapshot = source_client.fetch_approved_absences()
        except PublisherError as exc:
            alert = _emit_alert(
                sink,
                company_key=config.company_key,
                mapping_id="source",
                failure_class=exc.failure_class,
                freshness=now_iso,
                retryable=exc.retryable,
            )
            failed_state = PublisherState(
                schema_version=STATE_SCHEMA_VERSION,
                last_run_at=now_iso,
                last_successful_scan_at=prior_state.last_successful_scan_at,
                last_status=ResultStatus.FAILED,
                last_failure_class=exc.failure_class,
                consecutive_failures=prior_state.consecutive_failures + 1,
                oldest_discrepancy_at=prior_state.oldest_discrepancy_at or now_iso,
                outstanding_work=prior_state.outstanding_work + 1,
                cleanup_backlog=prior_state.cleanup_backlog,
                auth_health=token_manager.auth_health,
                api_calls_last_run=source_client.api_calls + token_manager.api_calls + provider.api_calls,
                active_mappings=tuple(m.mapping_id for m in enabled_mappings),
            )
            save_state(paths.state_dir, failed_state)
            return CommandOutcome(
                exit_code=exc.exit_code,
                result=BoundedResult(
                    status=ResultStatus.FAILED,
                    failure_class=exc.failure_class,
                    retryable=exc.retryable,
                    state_dirty=True,
                    metrics=RunMetrics(errors=1),
                ),
                alerts=(alert,),
                detail=str(exc),
            )

        for mapping in enabled_mappings:
            try:
                provider.verify_destination(mapping.destination, mapping_id=mapping.mapping_id)
                desired = project_absence_occurrences(
                    snapshot.absences,
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                )
                observed = provider.list_events(mapping.destination.calendar_id, mapping_id=mapping.mapping_id)
                plan = plan_reconciliation(
                    desired,
                    observed,
                    ownership_key=ownership_key,
                    company_key=config.company_key,
                    site_fqdn=config.site_fqdn,
                    accounting_company=config.accounting_company,
                    mapping=mapping,
                    allow_deletions=snapshot.complete,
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
                alerts.append(
                    _emit_alert(
                        sink,
                        company_key=config.company_key,
                        mapping_id=mapping.mapping_id,
                        failure_class=exc.failure_class,
                        freshness=now_iso,
                        retryable=exc.retryable,
                    )
                )
                if worst_failure is None or exc.exit_code > worst_failure.exit_code:
                    worst_failure = exc

        total_calls = source_client.api_calls + token_manager.api_calls + provider.api_calls
        if worst_failure is None:
            status = ResultStatus.OK
            failure_class = FailureClass.NONE
            retryable = False
            exit_code = ExitCode.OK
            new_state = PublisherState(
                schema_version=STATE_SCHEMA_VERSION,
                last_run_at=now_iso,
                last_successful_scan_at=now_iso,
                last_status=status,
                last_failure_class=failure_class,
                consecutive_failures=0,
                oldest_discrepancy_at=None,
                outstanding_work=0,
                cleanup_backlog=prior_state.cleanup_backlog,
                auth_health=token_manager.auth_health,
                api_calls_last_run=total_calls,
                active_mappings=tuple(m.mapping_id for m in enabled_mappings),
            )
        else:
            status = ResultStatus.PARTIAL if succeeded_mappings > 0 else ResultStatus.FAILED
            failure_class = worst_failure.failure_class
            retryable = worst_failure.retryable
            exit_code = worst_failure.exit_code
            new_state = PublisherState(
                schema_version=STATE_SCHEMA_VERSION,
                last_run_at=now_iso,
                last_successful_scan_at=prior_state.last_successful_scan_at,
                last_status=status,
                last_failure_class=failure_class,
                consecutive_failures=prior_state.consecutive_failures + 1,
                oldest_discrepancy_at=prior_state.oldest_discrepancy_at or now_iso,
                outstanding_work=errors,
                cleanup_backlog=prior_state.cleanup_backlog,
                auth_health=token_manager.auth_health,
                api_calls_last_run=total_calls,
                active_mappings=tuple(m.mapping_id for m in enabled_mappings),
            )
        save_state(paths.state_dir, new_state)
        return CommandOutcome(
            exit_code=exit_code,
            result=BoundedResult(
                status=status,
                failure_class=failure_class,
                retryable=retryable,
                state_dirty=True,
                metrics=RunMetrics(
                    created=created,
                    updated=updated,
                    deleted=deleted,
                    unchanged=unchanged,
                    errors=errors,
                ),
            ),
            alerts=tuple(alerts),
            detail="reconciliation completed" if worst_failure is None else str(worst_failure),
        )
    finally:
        source_client.close()
        provider.close()
        token_manager.close()


def _run_cleanup(
    config: PublisherConfig,
    paths: RuntimePaths,
    *,
    dry_run: bool,
    sink: AlertSink,
    now_fn: Callable[[], datetime],
    now_iso: str,
    sleep_fn: Callable[[float], None] | None,
) -> CommandOutcome:
    prior_state = load_state(paths.state_dir)
    ownership_key = read_key_file(paths.credentials_dir / CREDENTIAL_SLOT_OWNERSHIP_KEY)
    envelope_key = read_key_file(paths.envelope_key_file) if paths.envelope_key_file is not None else None
    grant_path = paths.credentials_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
    grant, was_encrypted = load_oauth_grant_file(
        grant_path,
        company_key=config.company_key,
        expected_account=config.expected_google_account,
        default_token_uri=config.google_oauth_token_url,
        envelope_key=envelope_key,
        app_id=paths.app_id,
    )
    update_path = (
        paths.credential_updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        if paths.credential_updates_dir is not None
        else (grant_path if was_encrypted else None)
    )
    token_manager = OfflineTokenManager(
        grant,
        company_key=config.company_key,
        update_write_path=update_path,
        encrypt_on_write=was_encrypted and paths.credential_updates_dir is None,
        envelope_key=envelope_key,
        timeout_seconds=config.request_timeout_seconds,
        ca_cert_path=config.ca_cert_path,
        now_fn=now_fn,
    )
    provider = GoogleCalendarRuntimeAdapter(
        config,
        token_manager,
        ownership_key=ownership_key,
        sleep_fn=sleep_fn,
    )
    deleted = errors = backlog = 0
    preview_lines: list[str] = []
    alerts: list[RedactedAlert] = []
    worst_failure: PublisherError | None = None

    try:
        for mapping in config.mappings:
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
                            entry_lines.append(
                                f"  - [{action.observed.start_date}..{action.observed.end_date}) {action.observed.summary}"
                            )
                        else:
                            provider.delete_event_conditional(
                                mapping.destination.calendar_id,
                                action.observed,
                                mapping_id=mapping.mapping_id,
                            )
                            m_deleted += 1
                deleted += m_deleted
                if dry_run:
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
            except PublisherError as exc:
                errors += 1
                backlog += 1
                alerts.append(
                    _emit_alert(
                        sink,
                        company_key=config.company_key,
                        mapping_id=mapping.mapping_id,
                        failure_class=exc.failure_class,
                        freshness=now_iso,
                        retryable=exc.retryable,
                    )
                )
                if worst_failure is None or exc.exit_code > worst_failure.exit_code:
                    worst_failure = exc

        if not dry_run:
            new_state = PublisherState(
                schema_version=STATE_SCHEMA_VERSION,
                last_run_at=now_iso,
                last_successful_scan_at=prior_state.last_successful_scan_at,
                last_status=ResultStatus.OK if worst_failure is None else ResultStatus.FAILED,
                last_failure_class=FailureClass.NONE if worst_failure is None else worst_failure.failure_class,
                consecutive_failures=0 if worst_failure is None else prior_state.consecutive_failures + 1,
                oldest_discrepancy_at=None if worst_failure is None else (prior_state.oldest_discrepancy_at or now_iso),
                outstanding_work=errors,
                cleanup_backlog=backlog,
                auth_health=token_manager.auth_health if worst_failure is None else AuthHealth.REVOKED,
                api_calls_last_run=token_manager.api_calls + provider.api_calls,
                active_mappings=(),
            )
            save_state(paths.state_dir, new_state)

        return CommandOutcome(
            exit_code=ExitCode.OK if worst_failure is None else worst_failure.exit_code,
            result=BoundedResult(
                status=ResultStatus.OK if worst_failure is None else ResultStatus.FAILED,
                failure_class=FailureClass.NONE if worst_failure is None else worst_failure.failure_class,
                retryable=False if worst_failure is None else worst_failure.retryable,
                state_dirty=not dry_run,
                metrics=RunMetrics(deleted=deleted, errors=errors),
            ),
            preview_lines=tuple(preview_lines),
            alerts=tuple(alerts),
            detail="cleanup completed" if worst_failure is None else str(worst_failure),
        )
    finally:
        provider.close()
        token_manager.close()
