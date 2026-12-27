"""Google Calendar v3 runtime adapter built on google-api-python-client + tenacity."""

import json
import time
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httplib2
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from calendar_publisher.google_auth import (
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
    GOOGLE_RUNTIME_ADOPTED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
    OfflineTokenManager,
)
from calendar_publisher.models import (
    AuthorizationError,
    CalendarDestination,
    CalendarOwnershipMode,
    CivilSpan,
    DesiredOccurrence,
    ObservedEvent,
    PermissionCheckError,
    ProviderUncertaintyError,
    PublisherConfig,
    TimedSpan,
    TransientOperationError,
)
from calendar_publisher.projection import (
    build_ownership_properties,
    derive_provider_event_id,
    event_needs_update,
    tenant_hash,
    verify_ownership_properties,
)

_MAX_PROVIDER_PAGES = 200
_MAX_INCARNATION_ADVANCES = 8
_QUOTA_ERROR_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded"})
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _http_error_status(err: HttpError) -> int:
    return int(err.resp.status)


def _is_quota_403_http_error(err: HttpError) -> bool:
    if _http_error_status(err) != 403:
        return False
    raw = err.content if isinstance(err.content, bytes) else b""
    try:
        body: object = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(body, Mapping):
        return False
    error_obj = body.get("error")
    if isinstance(error_obj, str):
        return error_obj in _QUOTA_ERROR_REASONS
    if isinstance(error_obj, Mapping):
        errors = error_obj.get("errors")
        if isinstance(errors, list):
            return any(isinstance(e, Mapping) and str(e.get("reason") or "") in _QUOTA_ERROR_REASONS for e in errors)
    return False


def _is_retryable_exception(exc: BaseException) -> bool:
    if isinstance(exc, (OSError, httplib2.HttpLib2Error)):
        return True
    if isinstance(exc, HttpError):
        status = _http_error_status(exc)
        return status in _RETRYABLE_HTTP_CODES or _is_quota_403_http_error(exc)
    return False


def _parse_observed_span(start: object, end: object) -> CivilSpan | TimedSpan | None:
    """Return the span an event occupies, or None for a form this publisher never writes."""
    if not isinstance(start, Mapping) or not isinstance(end, Mapping):
        return None
    try:
        if start.get("date") and end.get("date"):
            return CivilSpan(date.fromisoformat(str(start["date"])), date.fromisoformat(str(end["date"])))
        moments = [datetime.fromisoformat(str(side.get("dateTime"))) for side in (start, end)]
    except ValueError:
        return None
    if any(moment.tzinfo is None for moment in moments):
        return None
    return TimedSpan(moments[0], moments[1])


def _span_body(span: CivilSpan | TimedSpan, timezone: str) -> dict[str, object]:
    if isinstance(span, CivilSpan):
        return {"start": {"date": span.start.isoformat()}, "end": {"date": span.end_exclusive.isoformat()}}
    zone = ZoneInfo(timezone)
    return {
        "start": {"dateTime": span.start.astimezone(zone).isoformat(), "timeZone": timezone},
        "end": {"dateTime": span.end.astimezone(zone).isoformat(), "timeZone": timezone},
    }


def _parse_observed_event(raw: object, *, mapping_id: str) -> ObservedEvent:
    if not isinstance(raw, Mapping):
        raise ProviderUncertaintyError("Google Calendar event item must be a JSON object", mapping_id=mapping_id)
    event_id = str(raw.get("id") or "").strip()
    if not event_id:
        raise ProviderUncertaintyError("Google Calendar event item missing id", mapping_id=mapping_id)
    etag = str(raw.get("etag") or "").strip()
    status = str(raw.get("status") or "confirmed").strip().lower()
    summary = str(raw.get("summary") or "")
    description = str(raw.get("description") or "")
    location = str(raw.get("location") or "")
    visibility = str(raw.get("visibility") or "default")
    transparency = str(raw.get("transparency") or "opaque")
    source_obj = raw.get("source")
    source_url = str(source_obj.get("url") or "") if isinstance(source_obj, Mapping) else ""
    raw_attachments = raw.get("attachments")
    attachments_count = len(raw_attachments) if isinstance(raw_attachments, list) else 0
    has_conference_data = bool(raw.get("conferenceData"))
    raw_recurrence = raw.get("recurrence")
    recurrence_count = len(raw_recurrence) if isinstance(raw_recurrence, list) else 0

    raw_attendees = raw.get("attendees")
    attendees_count = len(raw_attendees) if isinstance(raw_attendees, list) else 0
    raw_reminders = raw.get("reminders")
    use_default_reminders = False
    reminder_overrides_count = 0
    if isinstance(raw_reminders, Mapping):
        use_default_reminders = bool(raw_reminders.get("useDefault", False))
        overrides = raw_reminders.get("overrides")
        reminder_overrides_count = len(overrides) if isinstance(overrides, list) else 0
    ext = raw.get("extendedProperties")
    private_props: dict[str, str] = {}
    if isinstance(ext, Mapping):
        raw_priv = ext.get("private")
        if isinstance(raw_priv, Mapping):
            private_props = {str(k): str(v) for k, v in raw_priv.items()}
    return ObservedEvent(
        event_id=event_id,
        etag=etag,
        status=status,
        summary=summary,
        span=_parse_observed_span(raw.get("start"), raw.get("end")),
        description=description,
        attendees_count=attendees_count,
        use_default_reminders=use_default_reminders,
        reminder_overrides_count=reminder_overrides_count,
        private_properties=private_props,
        location=location,
        source_url=source_url,
        attachments_count=attachments_count,
        has_conference_data=has_conference_data,
        visibility=visibility,
        transparency=transparency,
        recurrence_count=recurrence_count,
    )


def _build_event_body(
    desired: DesiredOccurrence,
    *,
    event_id: str,
    incarnation: int,
    calendar_id: str,
    ownership_key: bytes,
    tenant_digest: str,
    timezone: str,
) -> dict[str, object]:
    private_props = build_ownership_properties(
        ownership_key,
        calendar_id=calendar_id,
        event_id=event_id,
        tenant_digest=tenant_digest,
        mapping_id=desired.mapping_id,
        logical_key=desired.logical_key,
        incarnation=incarnation,
        content_hash=desired.content_hash,
    )
    return {
        "id": event_id,
        "summary": desired.summary,
        "description": desired.description,
        "location": "",
        **_span_body(desired.span, timezone),
        "attendees": [],
        "attachments": [],
        "conferenceData": None,
        "recurrence": [],
        "reminders": {"useDefault": False, "overrides": []},
        "visibility": "default",
        "transparency": "opaque",
        "extendedProperties": {"private": private_props},
    }


def _verify_written_event(
    written: ObservedEvent,
    desired: DesiredOccurrence,
    *,
    ownership_key: bytes,
    calendar_id: str,
    tenant_digest: str,
) -> None:
    """Confirm returned Google event matches desired occurrence, valid ownership MAC, and has ZERO forbidden fields."""
    if written.status == "cancelled":
        raise ProviderUncertaintyError(
            "provider returned cancelled status immediately after write",
            mapping_id=desired.mapping_id,
        )
    is_ours, is_uncertain, lkey, _ = verify_ownership_properties(
        ownership_key,
        calendar_id=calendar_id,
        event_id=written.event_id,
        tenant_digest=tenant_digest,
        mapping_id=desired.mapping_id,
        properties=written.private_properties,
    )
    if is_uncertain or not is_ours or lkey != desired.logical_key:
        raise ProviderUncertaintyError(
            "provider write response failed ownership authentication check",
            mapping_id=desired.mapping_id,
        )
    if event_needs_update(desired, written):
        raise ProviderUncertaintyError(
            "provider write response still contains drifted or forbidden fields",
            mapping_id=desired.mapping_id,
        )


class GoogleCalendarRuntimeAdapter:
    """Runtime Google Calendar v3 adapter using google-api-python-client with strict verification and retries."""

    def __init__(
        self,
        config: PublisherConfig,
        token_manager: OfflineTokenManager,
        *,
        ownership_key: bytes,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._config = config
        self._tokens = token_manager
        self._ownership_key = ownership_key
        self._sleep = sleep_fn or time.sleep
        self._tenant_digest = tenant_hash(
            ownership_key,
            company_key=config.company_key,
            site_fqdn=config.site_fqdn,
            accounting_company=config.accounting_company,
        )
        self.api_calls = 0
        self._http = token_manager.build_authorized_http(on_request=self._record_calendar_call)
        self._service: Any = build(
            "calendar",
            "v3",
            http=self._http,
            static_discovery=True,
            client_options={"api_endpoint": config.google_api_base_url},
        )

    def _record_calendar_call(self) -> None:
        self.api_calls += 1

    def close(self) -> None:
        self._service.close()

    def _execute(
        self,
        request_factory: Callable[[], Any],
        *,
        mapping_id: str,
        retry_transient: bool = True,
    ) -> Any:
        attempts = max(1, self._config.max_retries + 1) if retry_transient else 1

        def _run_once() -> Any:
            req = request_factory()
            return req.execute(num_retries=0)

        retrying = Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(multiplier=0.25, max=4.0),
            retry=retry_if_exception(_is_retryable_exception),
            sleep=self._sleep,
            reraise=True,
        )
        try:
            return retrying(_run_once)
        except AuthorizationError:
            raise
        except RetryError as exc:
            raise TransientOperationError("Google Calendar API retries exhausted", mapping_id=mapping_id) from exc
        except HttpError as exc:
            status = _http_error_status(exc)
            if 300 <= status < 400:
                raise PermissionCheckError(
                    "Google Calendar API unexpectedly redirected credential-bearing request",
                    mapping_id=mapping_id,
                ) from exc
            if status == 401:
                raise AuthorizationError(
                    "Google Calendar API rejected publisher authorization (401)",
                    mapping_id=mapping_id,
                ) from exc
            if _is_quota_403_http_error(exc):
                raise TransientOperationError(
                    "Google Calendar API quota/rate limit exceeded",
                    mapping_id=mapping_id,
                ) from exc
            if status in _RETRYABLE_HTTP_CODES:
                raise TransientOperationError(
                    f"Google Calendar API transient error (HTTP {status})",
                    mapping_id=mapping_id,
                ) from exc
            raise
        except (OSError, httplib2.HttpLib2Error) as exc:
            raise TransientOperationError("Google Calendar API unreachable", mapping_id=mapping_id) from exc

    def _confirm_calendar_accessible(self, calendar_id: str, *, mapping_id: str) -> None:
        try:
            self._execute(
                lambda: self._service.calendars().get(calendarId=calendar_id),
                mapping_id=mapping_id,
            )
        except HttpError as exc:
            status = _http_error_status(exc)
            if status in {403, 404}:
                raise PermissionCheckError(
                    f"calendar is inaccessible or removed (HTTP {status})",
                    mapping_id=mapping_id,
                ) from exc
            raise TransientOperationError(
                f"unable to confirm calendar accessibility (HTTP {status})",
                mapping_id=mapping_id,
            ) from exc

    def verify_destination(self, destination: CalendarDestination, *, mapping_id: str) -> None:
        """Verify calendar ownership, timezone, runtime principal scopes/role, and complete paginated audience ACLs."""
        runtime_email = self._tokens.grant.account_email.lower()
        granted_scopes = set(self._tokens.grant.scopes)

        if GOOGLE_RUNTIME_CALENDAR_READ_SCOPE not in granted_scopes:
            raise PermissionCheckError(
                "runtime publisher grant lacks calendar metadata read scope",
                mapping_id=mapping_id,
            )
        if GOOGLE_RUNTIME_ACL_READ_SCOPE not in granted_scopes:
            raise PermissionCheckError(
                "runtime publisher grant lacks read-only ACL inspection scope",
                mapping_id=mapping_id,
            )

        try:
            meta_body: object = self._execute(
                lambda: self._service.calendars().get(calendarId=destination.calendar_id),
                mapping_id=mapping_id,
            )
        except HttpError as exc:
            status = _http_error_status(exc)
            if status in {403, 404}:
                raise PermissionCheckError(
                    f"destination calendar inaccessible or missing (HTTP {status})",
                    mapping_id=mapping_id,
                ) from exc
            raise TransientOperationError(
                f"destination calendar metadata failed (HTTP {status})",
                mapping_id=mapping_id,
            ) from exc

        if not isinstance(meta_body, Mapping):
            raise ProviderUncertaintyError("destination calendar metadata must be a JSON object", mapping_id=mapping_id)

        observed_id = str(meta_body.get("id") or "").strip()
        observed_owner = str(meta_body.get("dataOwner") or "").strip().lower()
        observed_tz = str(meta_body.get("timeZone") or "").strip()
        if observed_id != destination.calendar_id:
            raise PermissionCheckError("destination calendar ID mismatch", mapping_id=mapping_id)
        if not observed_owner or observed_owner != destination.expected_data_owner.lower():
            raise PermissionCheckError(
                "destination calendar dataOwner does not match configured company owner",
                mapping_id=mapping_id,
            )
        if (
            destination.ownership_mode is CalendarOwnershipMode.OWNED
            and observed_tz
            and observed_tz != self._config.timezone
        ):
            raise PermissionCheckError(
                "owned destination calendar timezone does not match company timezone",
                mapping_id=mapping_id,
            )

        if observed_owner == runtime_email:
            if not (granted_scopes & {GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_ADOPTED_SCOPE}):
                raise PermissionCheckError(
                    "runtime publisher grant lacks calendar event write scope for owned calendar",
                    mapping_id=mapping_id,
                )
        else:
            if GOOGLE_RUNTIME_ADOPTED_SCOPE not in granted_scopes:
                raise PermissionCheckError(
                    "runtime publisher grant needs calendar.events scope to write to an admin-owned or adopted calendar",
                    mapping_id=mapping_id,
                )

        # Paginate ACL rules completely and require terminal nextSyncToken.
        acl_rules: list[Mapping[str, object]] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(_MAX_PROVIDER_PAGES):
            current_token = page_token

            def _make_acl_req(tok: str | None = current_token) -> Any:
                return self._service.acl().list(
                    calendarId=destination.calendar_id,
                    maxResults=250,
                    **({"pageToken": tok} if tok is not None else {}),
                )

            try:
                acl_body: object = self._execute(_make_acl_req, mapping_id=mapping_id)
            except HttpError as exc:
                status = _http_error_status(exc)
                if status in {403, 404}:
                    raise PermissionCheckError(
                        f"unable to inspect destination calendar ACLs (HTTP {status})",
                        mapping_id=mapping_id,
                    ) from exc
                raise TransientOperationError(
                    f"ACL inspection failed (HTTP {status})",
                    mapping_id=mapping_id,
                ) from exc

            if not isinstance(acl_body, Mapping):
                raise ProviderUncertaintyError("Google Calendar ACL list must be a JSON object", mapping_id=mapping_id)
            raw_items = acl_body.get("items")
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("Google Calendar ACL list missing items array", mapping_id=mapping_id)
            for item in raw_items:
                if not isinstance(item, Mapping):
                    raise ProviderUncertaintyError("Google Calendar ACL item is malformed", mapping_id=mapping_id)
                acl_rules.append(item)
            next_token = acl_body.get("nextPageToken")
            if not next_token:
                if not acl_body.get("nextSyncToken"):
                    raise TransientOperationError(
                        "Google Calendar ACL list ended without terminal nextSyncToken",
                        mapping_id=mapping_id,
                    )
                break
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("Google Calendar ACL pagination looped", mapping_id=mapping_id)
            seen_tokens.add(token_str)
            page_token = token_str
        else:
            raise TransientOperationError("Google Calendar ACL pagination exceeded bound", mapping_id=mapping_id)

        allowed_groups = set(destination.expected_reader_groups)
        allowed_writers = set(destination.expected_writer_accounts)
        allowed_owners = set(destination.allowed_owner_accounts) | {destination.expected_data_owner.lower()}
        seen_reader_groups: set[str] = set()
        runtime_has_write_acl = False

        for rule in acl_rules:
            role = str(rule.get("role") or "").strip()
            scope = rule.get("scope")
            if not isinstance(scope, Mapping):
                raise ProviderUncertaintyError("Google Calendar ACL entry missing scope", mapping_id=mapping_id)
            scope_type = str(scope.get("type") or "").strip().lower()
            scope_value = str(scope.get("value") or "").strip().lower()

            if scope_type in {"default", "domain"}:
                raise PermissionCheckError(
                    f"destination calendar has forbidden broad ACL scope '{scope_type}'",
                    mapping_id=mapping_id,
                )
            if scope_type == "group":
                if role != "reader" or scope_value not in allowed_groups:
                    raise PermissionCheckError(
                        f"destination calendar has unexpected group ACL ({scope_value}: {role})",
                        mapping_id=mapping_id,
                    )
                seen_reader_groups.add(scope_value)
            elif scope_type == "user":
                if role == "owner":
                    if scope_value not in allowed_owners:
                        raise PermissionCheckError(
                            f"destination calendar has unexpected owner ACL ({scope_value})",
                            mapping_id=mapping_id,
                        )
                    if scope_value == runtime_email:
                        runtime_has_write_acl = True
                elif role == "writer":
                    if scope_value not in allowed_writers:
                        raise PermissionCheckError(
                            f"destination calendar has unexpected writer ACL ({scope_value})",
                            mapping_id=mapping_id,
                        )
                    if scope_value == runtime_email:
                        runtime_has_write_acl = True
                else:
                    raise PermissionCheckError(
                        f"destination calendar has unexpected individual user ACL ({scope_value}: {role})",
                        mapping_id=mapping_id,
                    )
            else:
                raise PermissionCheckError(
                    f"destination calendar has unsupported ACL scope type '{scope_type}'",
                    mapping_id=mapping_id,
                )

        if not allowed_groups.issubset(seen_reader_groups):
            raise PermissionCheckError(
                "destination calendar is missing required audience reader group ACL(s)",
                mapping_id=mapping_id,
            )
        if not runtime_has_write_acl:
            raise PermissionCheckError(
                "authenticated runtime publisher principal lacks writer or owner ACL on destination calendar",
                mapping_id=mapping_id,
            )

    def list_events(self, calendar_id: str, *, mapping_id: str) -> tuple[ObservedEvent, ...]:
        """Perform a complete paginated inventory of events (including deleted tombstones) with terminal nextSyncToken."""
        events: list[ObservedEvent] = []
        seen_ids: set[str] = set()
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(_MAX_PROVIDER_PAGES):
            current_token = page_token

            def _make_list_req(tok: str | None = current_token) -> Any:
                return self._service.events().list(
                    calendarId=calendar_id,
                    showDeleted=True,
                    maxResults=250,
                    **({"pageToken": tok} if tok is not None else {}),
                )

            try:
                body: object = self._execute(_make_list_req, mapping_id=mapping_id)
            except HttpError as exc:
                status = _http_error_status(exc)
                if status in {403, 404}:
                    raise PermissionCheckError(
                        f"unable to list calendar events (HTTP {status})",
                        mapping_id=mapping_id,
                    ) from exc
                raise TransientOperationError(
                    f"calendar event listing failed (HTTP {status})",
                    mapping_id=mapping_id,
                ) from exc

            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError(
                    "Google Calendar events list must be a JSON object", mapping_id=mapping_id
                )
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("Google Calendar events list missing items array", mapping_id=mapping_id)
            for item in raw_items:
                observed = _parse_observed_event(item, mapping_id=mapping_id)
                if observed.event_id in seen_ids:
                    raise TransientOperationError(
                        "Google Calendar event listing returned duplicate event ID across pages",
                        mapping_id=mapping_id,
                    )
                seen_ids.add(observed.event_id)
                events.append(observed)

            next_token = body.get("nextPageToken")
            if not next_token:
                if not body.get("nextSyncToken"):
                    raise TransientOperationError(
                        "Google Calendar event listing ended without terminal nextSyncToken",
                        mapping_id=mapping_id,
                    )
                return tuple(events)
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("Google Calendar event pagination looped", mapping_id=mapping_id)
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("Google Calendar event pagination exceeded bound", mapping_id=mapping_id)

    def get_event(self, calendar_id: str, event_id: str, *, mapping_id: str) -> ObservedEvent | None:
        """Fetch a single event by ID (returns None on 404)."""
        try:
            body: object = self._execute(
                lambda: self._service.events().get(calendarId=calendar_id, eventId=event_id),
                mapping_id=mapping_id,
            )
        except HttpError as exc:
            status = _http_error_status(exc)
            if status == 404:
                return None
            if status == 403:
                raise PermissionCheckError("publisher lacks permission to read event", mapping_id=mapping_id) from exc
            raise TransientOperationError(f"failed to fetch event (HTTP {status})", mapping_id=mapping_id) from exc
        return _parse_observed_event(body, mapping_id=mapping_id)

    def create_event_idempotent(
        self,
        calendar_id: str,
        desired: DesiredOccurrence,
        *,
        initial_incarnation: int,
    ) -> ObservedEvent:
        """Insert a sanitized event with deterministic ID, ambiguous-write lookup, and verified tombstone succession."""
        incarnation = initial_incarnation
        for _ in range(_MAX_INCARNATION_ADVANCES):
            event_id = derive_provider_event_id(
                self._ownership_key,
                logical_key=desired.logical_key,
                incarnation=incarnation,
            )
            body = _build_event_body(
                desired,
                event_id=event_id,
                incarnation=incarnation,
                calendar_id=calendar_id,
                ownership_key=self._ownership_key,
                tenant_digest=self._tenant_digest,
                timezone=self._config.timezone,
            )

            def _make_insert_req(b: dict[str, object] = body) -> Any:
                return self._service.events().insert(
                    calendarId=calendar_id,
                    body=b,
                    sendUpdates="none",
                    conferenceDataVersion=1,
                    supportsAttachments=True,
                )

            try:
                created_raw: object = self._execute(
                    _make_insert_req,
                    mapping_id=desired.mapping_id,
                    retry_transient=False,
                )
                created = _parse_observed_event(created_raw, mapping_id=desired.mapping_id)
                _verify_written_event(
                    created,
                    desired,
                    ownership_key=self._ownership_key,
                    calendar_id=calendar_id,
                    tenant_digest=self._tenant_digest,
                )
                return created
            except TransientOperationError:
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is not None:
                    resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                    if resolved is not None:
                        return resolved
                    incarnation += 1
                    continue
                try:
                    retry_raw: object = self._execute(
                        _make_insert_req,
                        mapping_id=desired.mapping_id,
                        retry_transient=True,
                    )
                    created = _parse_observed_event(retry_raw, mapping_id=desired.mapping_id)
                    _verify_written_event(
                        created,
                        desired,
                        ownership_key=self._ownership_key,
                        calendar_id=calendar_id,
                        tenant_digest=self._tenant_digest,
                    )
                    return created
                except HttpError as retry_exc:
                    if _http_error_status(retry_exc) == 409:
                        existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                        if existing is None:
                            self._confirm_calendar_accessible(calendar_id, mapping_id=desired.mapping_id)
                            incarnation += 1
                            continue
                        resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                        if resolved is not None:
                            return resolved
                        incarnation += 1
                        continue
                    raise
            except HttpError as exc:
                status = _http_error_status(exc)
                if status == 409:
                    existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                    if existing is None:
                        self._confirm_calendar_accessible(calendar_id, mapping_id=desired.mapping_id)
                        incarnation += 1
                        continue
                    resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                    if resolved is not None:
                        return resolved
                    incarnation += 1
                    continue
                if status == 403:
                    raise PermissionCheckError(
                        "publisher lacks write permission on calendar",
                        mapping_id=desired.mapping_id,
                    ) from exc
                raise ProviderUncertaintyError(
                    f"Google Calendar insert returned HTTP {status}",
                    mapping_id=desired.mapping_id,
                ) from exc
        raise ProviderUncertaintyError(
            "exceeded deterministic tombstone incarnation bound",
            mapping_id=desired.mapping_id,
        )

    def _resolve_existing_on_conflict(
        self,
        calendar_id: str,
        desired: DesiredOccurrence,
        existing: ObservedEvent,
        incarnation: int,
    ) -> ObservedEvent | None:
        if existing.status == "cancelled":
            return None
        is_ours, is_uncertain, lkey, _ = verify_ownership_properties(
            self._ownership_key,
            calendar_id=calendar_id,
            event_id=existing.event_id,
            tenant_digest=self._tenant_digest,
            mapping_id=desired.mapping_id,
            properties=existing.private_properties,
        )
        if is_uncertain or not is_ours or lkey != desired.logical_key:
            raise ProviderUncertaintyError(
                "event ID collision with unowned or mismatched event",
                mapping_id=desired.mapping_id,
            )
        if existing.attendees_count > 0:
            raise ProviderUncertaintyError(
                "conflicting managed event unexpectedly carries attendees",
                mapping_id=desired.mapping_id,
            )
        if not event_needs_update(desired, existing):
            return existing
        return self.update_event_conditional(
            calendar_id,
            desired,
            observed=existing,
            incarnation=incarnation,
        )

    def update_event_conditional(
        self,
        calendar_id: str,
        desired: DesiredOccurrence,
        *,
        observed: ObservedEvent,
        incarnation: int,
    ) -> ObservedEvent:
        """Conditionally update a managed event with If-Match, attachment/conference flags, and full read-back check."""
        current = observed
        for attempt in range(2):
            if not current.etag:
                raise ProviderUncertaintyError(
                    "managed event lacks ETag required for conditional update",
                    mapping_id=desired.mapping_id,
                )
            body = _build_event_body(
                desired,
                event_id=current.event_id,
                incarnation=incarnation,
                calendar_id=calendar_id,
                ownership_key=self._ownership_key,
                tenant_digest=self._tenant_digest,
                timezone=self._config.timezone,
            )
            etag_to_match = current.etag
            ev_id_to_update = current.event_id

            def _make_put_req(b: dict[str, object] = body, eid: str = ev_id_to_update, et: str = etag_to_match) -> Any:
                req = self._service.events().update(
                    calendarId=calendar_id,
                    eventId=eid,
                    body=b,
                    sendUpdates="none",
                    conferenceDataVersion=1,
                    supportsAttachments=True,
                )
                req.headers["If-Match"] = et
                return req

            try:
                updated_raw: object = self._execute(_make_put_req, mapping_id=desired.mapping_id)
                updated = _parse_observed_event(updated_raw, mapping_id=desired.mapping_id)
                _verify_written_event(
                    updated,
                    desired,
                    ownership_key=self._ownership_key,
                    calendar_id=calendar_id,
                    tenant_digest=self._tenant_digest,
                )
                return updated
            except HttpError as exc:
                status = _http_error_status(exc)
                if status == 412 and attempt == 0:
                    reread = self.get_event(calendar_id, current.event_id, mapping_id=desired.mapping_id)
                    if reread is None:
                        self._confirm_calendar_accessible(calendar_id, mapping_id=desired.mapping_id)
                        return self.create_event_idempotent(
                            calendar_id,
                            desired,
                            initial_incarnation=incarnation + 1,
                        )
                    if reread.status == "cancelled":
                        return self.create_event_idempotent(
                            calendar_id,
                            desired,
                            initial_incarnation=incarnation + 1,
                        )
                    is_ours, is_uncertain, lkey, _ = verify_ownership_properties(
                        self._ownership_key,
                        calendar_id=calendar_id,
                        event_id=reread.event_id,
                        tenant_digest=self._tenant_digest,
                        mapping_id=desired.mapping_id,
                        properties=reread.private_properties,
                    )
                    if is_uncertain or not is_ours or lkey != desired.logical_key or reread.attendees_count > 0:
                        raise ProviderUncertaintyError(
                            "managed event ownership became uncertain after 412 conflict",
                            mapping_id=desired.mapping_id,
                        ) from exc
                    current = reread
                    continue
                if status == 403:
                    raise PermissionCheckError(
                        "publisher lacks permission to update event",
                        mapping_id=desired.mapping_id,
                    ) from exc
                raise ProviderUncertaintyError(
                    f"conditional event update failed (HTTP {status})",
                    mapping_id=desired.mapping_id,
                ) from exc
        raise ProviderUncertaintyError("conditional update failed after 412 retry", mapping_id=desired.mapping_id)

    def delete_event_conditional(
        self,
        calendar_id: str,
        observed: ObservedEvent,
        *,
        mapping_id: str,
    ) -> None:
        """Conditionally delete a MAC-verified managed event with mandatory If-Match and verified 404 check."""
        if not observed.etag:
            raise ProviderUncertaintyError(
                "managed event lacks ETag required for conditional delete",
                mapping_id=mapping_id,
            )

        def _make_delete_req() -> Any:
            req = self._service.events().delete(
                calendarId=calendar_id,
                eventId=observed.event_id,
                sendUpdates="none",
            )
            req.headers["If-Match"] = observed.etag
            return req

        try:
            self._execute(_make_delete_req, mapping_id=mapping_id)
        except HttpError as exc:
            status = _http_error_status(exc)
            if status == 410:
                return
            if status == 404:
                self._confirm_calendar_accessible(calendar_id, mapping_id=mapping_id)
                return
            if status == 412:
                raise ProviderUncertaintyError(
                    "concurrent modification prevented conditional delete (412)",
                    mapping_id=mapping_id,
                ) from exc
            if status == 403:
                raise PermissionCheckError(
                    "publisher lacks permission to delete event",
                    mapping_id=mapping_id,
                ) from exc
            raise TransientOperationError(
                f"conditional event delete failed (HTTP {status})",
                mapping_id=mapping_id,
            ) from exc
