"""Google Calendar v3 runtime adapter: destination verification, complete pagination, and idempotent writes."""

import time
from collections.abc import Callable, Mapping
from urllib.parse import quote

import requests
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    retry_if_result,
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
    DesiredOccurrence,
    ObservedEvent,
    PermissionCheckError,
    ProviderUncertaintyError,
    PublisherConfig,
    TransientOperationError,
)
from calendar_publisher.projection import (
    PROP_CONTENT_HASH,
    build_ownership_properties,
    derive_provider_event_id,
    tenant_hash,
    verify_ownership_properties,
)

_MAX_PROVIDER_PAGES = 200
_MAX_INCARNATION_ADVANCES = 8
_QUOTA_ERROR_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded"})
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _parse_json_mapping(resp: requests.Response, *, context: str, mapping_id: str) -> Mapping[str, object]:
    try:
        body: object = resp.json()
    except ValueError as exc:
        raise TransientOperationError(
            f"Google Calendar {context} returned non-JSON response", mapping_id=mapping_id
        ) from exc
    if not isinstance(body, Mapping):
        raise ProviderUncertaintyError(f"Google Calendar {context} must be a JSON object", mapping_id=mapping_id)
    return body


def _is_quota_403(resp: requests.Response) -> bool:
    if resp.status_code != 403:
        return False
    try:
        body: object = resp.json()
    except ValueError:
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


def _is_retryable_google_response(response: object) -> bool:
    if not isinstance(response, requests.Response):
        return False
    return response.status_code in _RETRYABLE_HTTP_CODES or _is_quota_403(response)


def _parse_observed_event(raw: Mapping[str, object], *, mapping_id: str) -> ObservedEvent:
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

    start_obj = raw.get("start")
    end_obj = raw.get("end")
    start_date = str(start_obj.get("date")) if isinstance(start_obj, Mapping) and start_obj.get("date") else None
    end_date = str(end_obj.get("date")) if isinstance(end_obj, Mapping) and end_obj.get("date") else None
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
        start_date=start_date,
        end_date=end_date,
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
) -> dict[str, object]:
    """Construct a sanitized Google Calendar v3 all-day event payload."""
    props = build_ownership_properties(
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
        "description": "",
        "location": "",
        "start": {"date": desired.start_date.isoformat()},
        "end": {"date": desired.end_date_exclusive.isoformat()},
        "transparency": "opaque",
        "visibility": "default",
        "attendees": [],
        "guestsCanInviteOthers": False,
        "guestsCanModify": False,
        "guestsCanSeeOtherGuests": False,
        "reminders": {"useDefault": False, "overrides": []},
        "extendedProperties": {"private": props},
    }


def _verify_written_event(written: ObservedEvent, desired: DesiredOccurrence) -> None:
    if (
        written.status == "cancelled"
        or written.summary != desired.summary
        or written.start_date != desired.start_date.isoformat()
        or written.end_date != desired.end_date_exclusive.isoformat()
        or written.private_properties.get(PROP_CONTENT_HASH) != desired.content_hash
    ):
        raise ProviderUncertaintyError(
            "Google Calendar write response did not confirm desired sanitized event fields",
            mapping_id=desired.mapping_id,
        )


class GoogleCalendarRuntimeAdapter:
    """Runtime-scoped Google Calendar v3 client (event writes + read-only metadata/ACL checks)."""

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
        self._tenant_digest = tenant_hash(
            ownership_key,
            company_key=config.company_key,
            site_fqdn=config.site_fqdn,
            accounting_company=config.accounting_company,
        )
        self._sleep = sleep_fn or time.sleep
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/json"})
        if config.ca_cert_path:
            self._session.verify = config.ca_cert_path
        self.api_calls = 0

    def close(self) -> None:
        self._session.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, object] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        retry_transient: bool = True,
        mapping_id: str | None = None,
    ) -> requests.Response:
        url = f"{self._config.google_api_base_url}{path}"
        attempts = max(1, self._config.max_retries + 1) if retry_transient else 1
        refreshed_on_401 = False

        def _send_once() -> requests.Response:
            nonlocal refreshed_on_401
            token = self._tokens.get_access_token(force_refresh=refreshed_on_401)
            headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
            if extra_headers:
                headers.update(extra_headers)
            self.api_calls += 1
            resp = self._session.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )
            if resp.status_code == 401 and not refreshed_on_401:
                refreshed_on_401 = True
                token = self._tokens.get_access_token(force_refresh=True)
                headers["Authorization"] = f"Bearer {token}"
                self.api_calls += 1
                resp = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=self._config.request_timeout_seconds,
                    allow_redirects=False,
                )
            return resp

        retrying = Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(multiplier=0.25, max=4.0),
            retry=retry_if_exception_type(requests.RequestException) | retry_if_result(_is_retryable_google_response),
            sleep=self._sleep,
            reraise=True,
        )
        try:
            resp = retrying(_send_once)
        except RetryError as exc:
            last = exc.last_attempt.result() if not exc.last_attempt.failed else None
            if isinstance(last, requests.Response):
                resp = last
            else:
                raise TransientOperationError("Google Calendar API retries exhausted", mapping_id=mapping_id) from exc
        except requests.RequestException as exc:
            raise TransientOperationError("Google Calendar API unreachable", mapping_id=mapping_id) from exc

        if 300 <= resp.status_code < 400:
            raise PermissionCheckError(
                "Google Calendar API unexpectedly redirected credential-bearing request",
                mapping_id=mapping_id,
            )
        if resp.status_code == 401:
            raise AuthorizationError(
                "Google Calendar API rejected publisher authorization (401)", mapping_id=mapping_id
            )
        if _is_quota_403(resp):
            raise TransientOperationError("Google Calendar API quota/rate limit exceeded", mapping_id=mapping_id)
        return resp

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

        cal_path = f"/calendars/{quote(destination.calendar_id, safe='')}"
        meta_resp = self._request("GET", cal_path, mapping_id=mapping_id)
        if meta_resp.status_code == 403:
            raise PermissionCheckError("publisher lacks access to destination calendar", mapping_id=mapping_id)
        if meta_resp.status_code == 404:
            raise PermissionCheckError("destination calendar does not exist", mapping_id=mapping_id)
        if meta_resp.status_code != 200:
            raise TransientOperationError(
                f"unable to read destination calendar metadata (HTTP {meta_resp.status_code})",
                mapping_id=mapping_id,
            )
        meta = _parse_json_mapping(meta_resp, context="calendar metadata", mapping_id=mapping_id)

        observed_id = str(meta.get("id") or "").strip()
        if observed_id != destination.calendar_id:
            raise PermissionCheckError("destination calendar ID mismatch", mapping_id=mapping_id)

        data_owner = str(meta.get("dataOwner") or "").strip().lower()
        if not data_owner or data_owner != destination.expected_data_owner:
            raise PermissionCheckError(
                "destination calendar dataOwner does not match expected company owner",
                mapping_id=mapping_id,
            )

        # Scope-vs-ownership check: calendar.events.owned only covers calendars owned by the runtime principal.
        if data_owner == runtime_email and destination.ownership_mode is CalendarOwnershipMode.OWNED:
            if not (granted_scopes & {GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_ADOPTED_SCOPE}):
                raise PermissionCheckError(
                    "runtime publisher grant lacks event write scope for owned calendar",
                    mapping_id=mapping_id,
                )
        elif GOOGLE_RUNTIME_ADOPTED_SCOPE not in granted_scopes:
            raise PermissionCheckError(
                "runtime publisher grant requires calendar.events scope for calendars owned by another principal",
                mapping_id=mapping_id,
            )

        cal_tz = str(meta.get("timeZone") or "").strip()
        if cal_tz and cal_tz != self._config.timezone:
            raise PermissionCheckError(
                "destination calendar timezone does not match configured company timezone",
                mapping_id=mapping_id,
            )

        acl_entries = self._list_acl(destination.calendar_id, mapping_id=mapping_id)
        observed_readers: set[str] = set()
        observed_writers: set[str] = set()
        observed_owners: set[str] = set()

        expected_readers = set(destination.expected_reader_groups)
        expected_writers = set(destination.expected_writer_accounts)
        allowed_owners = set(destination.allowed_owner_accounts) | {destination.expected_data_owner}
        if destination.ownership_mode is CalendarOwnershipMode.OWNED:
            allowed_owners.add(runtime_email)

        for entry in acl_entries:
            role = str(entry.get("role") or "").strip()
            scope = entry.get("scope")
            if not isinstance(scope, Mapping):
                raise ProviderUncertaintyError("malformed Google Calendar ACL entry", mapping_id=mapping_id)
            scope_type = str(scope.get("type") or "").strip()
            scope_value = str(scope.get("value") or "").strip().lower()

            if scope_type in {"default", "domain"}:
                raise PermissionCheckError(
                    f"destination calendar has overbroad '{scope_type}' ACL grant",
                    mapping_id=mapping_id,
                )
            if role == "owner":
                if scope_type != "user" or scope_value not in allowed_owners:
                    raise PermissionCheckError(
                        "destination calendar has unexpected owner ACL grant",
                        mapping_id=mapping_id,
                    )
                observed_owners.add(scope_value)
            elif role == "writer":
                if scope_type != "user" or scope_value not in (expected_writers | allowed_owners):
                    raise PermissionCheckError(
                        "destination calendar has unexpected writer ACL grant",
                        mapping_id=mapping_id,
                    )
                observed_writers.add(scope_value)
            elif role in {"reader", "freeBusyReader"}:
                if scope_type != "group" or scope_value not in expected_readers or role != "reader":
                    raise PermissionCheckError(
                        "destination calendar has unexpected or non-group reader ACL grant",
                        mapping_id=mapping_id,
                    )
                observed_readers.add(scope_value)
            else:
                raise PermissionCheckError(
                    f"destination calendar has unsupported ACL role '{role}'",
                    mapping_id=mapping_id,
                )

        if not expected_readers.issubset(observed_readers):
            raise PermissionCheckError(
                "destination calendar is missing one or more expected audience reader groups",
                mapping_id=mapping_id,
            )
        if runtime_email not in (observed_writers | observed_owners):
            raise PermissionCheckError(
                "authenticated runtime publisher principal lacks effective writer/owner ACL on destination calendar",
                mapping_id=mapping_id,
            )

    def _confirm_calendar_accessible(self, calendar_id: str, *, mapping_id: str) -> None:
        resp = self._request("GET", f"/calendars/{quote(calendar_id, safe='')}", mapping_id=mapping_id)
        if resp.status_code in {403, 404}:
            raise PermissionCheckError(
                "destination calendar is no longer accessible to runtime publisher",
                mapping_id=mapping_id,
            )
        if resp.status_code != 200:
            raise TransientOperationError(
                f"unable to confirm calendar accessibility (HTTP {resp.status_code})",
                mapping_id=mapping_id,
            )

    def _list_acl(self, calendar_id: str, *, mapping_id: str) -> list[Mapping[str, object]]:
        entries: list[Mapping[str, object]] = []
        seen_tokens: set[str] = set()
        page_token: str | None = None
        path = f"/calendars/{quote(calendar_id, safe='')}/acl"
        for _ in range(_MAX_PROVIDER_PAGES):
            params: dict[str, str] = {"maxResults": "250"}
            if page_token is not None:
                params["pageToken"] = page_token
            resp = self._request("GET", path, params=params, mapping_id=mapping_id)
            if resp.status_code == 403:
                raise PermissionCheckError(
                    "publisher lacks permission to inspect destination calendar ACLs",
                    mapping_id=mapping_id,
                )
            if resp.status_code != 200:
                raise TransientOperationError(
                    f"unable to list destination calendar ACLs (HTTP {resp.status_code})",
                    mapping_id=mapping_id,
                )
            body = _parse_json_mapping(resp, context="ACL list", mapping_id=mapping_id)
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("malformed ACL items list", mapping_id=mapping_id)
            for item in raw_items:
                if not isinstance(item, Mapping):
                    raise ProviderUncertaintyError("malformed ACL entry in page", mapping_id=mapping_id)
                entries.append(item)
            next_token = body.get("nextPageToken")
            if not next_token:
                if not body.get("nextSyncToken"):
                    raise TransientOperationError(
                        "Google Calendar ACL scan ended without terminal nextSyncToken",
                        mapping_id=mapping_id,
                    )
                return entries
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("Google Calendar ACL pagination looped", mapping_id=mapping_id)
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("Google Calendar ACL pagination exceeded bound", mapping_id=mapping_id)

    def list_events(self, calendar_id: str, *, mapping_id: str) -> tuple[ObservedEvent, ...]:
        """Fetch complete paginated event inventory (showDeleted=true), requiring terminal nextSyncToken."""
        events: list[ObservedEvent] = []
        seen_ids: set[str] = set()
        seen_tokens: set[str] = set()
        page_token: str | None = None
        path = f"/calendars/{quote(calendar_id, safe='')}/events"

        for _ in range(_MAX_PROVIDER_PAGES):
            params: dict[str, str] = {
                "showDeleted": "true",
                "singleEvents": "false",
                "maxResults": "250",
            }
            if page_token is not None:
                params["pageToken"] = page_token
            resp = self._request("GET", path, params=params, mapping_id=mapping_id)
            if resp.status_code == 403:
                raise PermissionCheckError("publisher lacks read permission on calendar events", mapping_id=mapping_id)
            if resp.status_code == 404:
                raise PermissionCheckError("destination calendar not found or inaccessible", mapping_id=mapping_id)
            if resp.status_code != 200:
                raise TransientOperationError(
                    f"failed to list Google Calendar events (HTTP {resp.status_code})",
                    mapping_id=mapping_id,
                )
            body = _parse_json_mapping(resp, context="events list", mapping_id=mapping_id)
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("malformed Google Calendar items array", mapping_id=mapping_id)
            for item in raw_items:
                if not isinstance(item, Mapping):
                    raise ProviderUncertaintyError("malformed Google Calendar event item", mapping_id=mapping_id)
                parsed = _parse_observed_event(item, mapping_id=mapping_id)
                if parsed.event_id in seen_ids:
                    raise TransientOperationError(
                        "duplicate event_id encountered during paginated provider scan",
                        mapping_id=mapping_id,
                    )
                seen_ids.add(parsed.event_id)
                events.append(parsed)

            next_token = body.get("nextPageToken")
            if not next_token:
                if not body.get("nextSyncToken"):
                    raise TransientOperationError(
                        "Google Calendar event scan ended without terminal nextSyncToken",
                        mapping_id=mapping_id,
                    )
                return tuple(events)
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("Google Calendar event pagination looped", mapping_id=mapping_id)
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("Google Calendar event inventory exceeded page limit", mapping_id=mapping_id)

    def get_event(self, calendar_id: str, event_id: str, *, mapping_id: str) -> ObservedEvent | None:
        """Fetch a single event by ID (returns None on 404)."""
        path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}"
        resp = self._request("GET", path, mapping_id=mapping_id)
        if resp.status_code == 404:
            return None
        if resp.status_code == 403:
            raise PermissionCheckError("publisher lacks permission to read event", mapping_id=mapping_id)
        if resp.status_code != 200:
            raise TransientOperationError(
                f"failed to fetch event (HTTP {resp.status_code})",
                mapping_id=mapping_id,
            )
        body = _parse_json_mapping(resp, context="event get", mapping_id=mapping_id)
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
            )
            path = f"/calendars/{quote(calendar_id, safe='')}/events"
            try:
                resp = self._request(
                    "POST",
                    path,
                    params={"sendUpdates": "none"},
                    json_body=body,
                    retry_transient=False,
                    mapping_id=desired.mapping_id,
                )
            except TransientOperationError:
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is not None:
                    resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                    if resolved is not None:
                        return resolved
                    incarnation += 1
                    continue
                resp = self._request(
                    "POST",
                    path,
                    params={"sendUpdates": "none"},
                    json_body=body,
                    retry_transient=True,
                    mapping_id=desired.mapping_id,
                )

            if resp.status_code in {200, 201}:
                created_raw = _parse_json_mapping(resp, context="event insert", mapping_id=desired.mapping_id)
                created = _parse_observed_event(created_raw, mapping_id=desired.mapping_id)
                _verify_written_event(created, desired)
                return created

            if resp.status_code == 409:
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is None:
                    # Confirm calendar is still accessible before treating 409+404 as a tombstone.
                    self._confirm_calendar_accessible(calendar_id, mapping_id=desired.mapping_id)
                    incarnation += 1
                    continue
                resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                if resolved is not None:
                    return resolved
                incarnation += 1
                continue

            if resp.status_code == 403:
                raise PermissionCheckError(
                    "publisher lacks write permission on calendar", mapping_id=desired.mapping_id
                )
            if resp.status_code in _RETRYABLE_HTTP_CODES:
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is not None:
                    resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                    if resolved is not None:
                        return resolved
                    incarnation += 1
                    continue
                raise TransientOperationError(
                    f"Google Calendar insert transient failure (HTTP {resp.status_code})",
                    mapping_id=desired.mapping_id,
                )
            raise ProviderUncertaintyError(
                f"Google Calendar insert returned HTTP {resp.status_code}",
                mapping_id=desired.mapping_id,
            )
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
        if (
            existing.summary == desired.summary
            and existing.start_date == desired.start_date.isoformat()
            and existing.end_date == desired.end_date_exclusive.isoformat()
            and existing.private_properties.get(PROP_CONTENT_HASH) == desired.content_hash
        ):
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
        """Conditionally update a managed event with mandatory If-Match; re-read and re-verify once on 412."""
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
            )
            path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(current.event_id, safe='')}"
            resp = self._request(
                "PUT",
                path,
                params={"sendUpdates": "none"},
                json_body=body,
                extra_headers={"If-Match": current.etag},
                mapping_id=desired.mapping_id,
            )
            if resp.status_code == 200:
                updated_raw = _parse_json_mapping(resp, context="event update", mapping_id=desired.mapping_id)
                updated = _parse_observed_event(updated_raw, mapping_id=desired.mapping_id)
                _verify_written_event(updated, desired)
                return updated
            if resp.status_code == 412 and attempt == 0:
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
                        "managed event ownership or participants changed concurrently",
                        mapping_id=desired.mapping_id,
                    )
                current = reread
                continue
            if resp.status_code == 403:
                raise PermissionCheckError(
                    "publisher lacks update permission on calendar",
                    mapping_id=desired.mapping_id,
                )
            raise TransientOperationError(
                f"Google Calendar conditional update failed (HTTP {resp.status_code})",
                mapping_id=desired.mapping_id,
            )
        raise TransientOperationError(
            "Google Calendar conditional update exhausted conflict retry",
            mapping_id=desired.mapping_id,
        )

    def delete_event_conditional(
        self,
        calendar_id: str,
        observed: ObservedEvent,
        *,
        mapping_id: str,
    ) -> None:
        """Conditionally delete a verified managed event with mandatory If-Match and positive absence verification."""
        current = observed
        for attempt in range(2):
            if not current.etag:
                raise ProviderUncertaintyError(
                    "managed event lacks ETag required for conditional deletion",
                    mapping_id=mapping_id,
                )
            path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(current.event_id, safe='')}"
            resp = self._request(
                "DELETE",
                path,
                params={"sendUpdates": "none"},
                extra_headers={"If-Match": current.etag},
                mapping_id=mapping_id,
            )
            if resp.status_code in {200, 204, 410}:
                return
            if resp.status_code == 404:
                # Google returns 404 for inaccessible calendars too; confirm access and event absence before succeeding.
                self._confirm_calendar_accessible(calendar_id, mapping_id=mapping_id)
                after = self.get_event(calendar_id, current.event_id, mapping_id=mapping_id)
                if after is None or after.status == "cancelled":
                    return
                raise ProviderUncertaintyError("event still present after 404 delete response", mapping_id=mapping_id)
            if resp.status_code == 412 and attempt == 0:
                reread = self.get_event(calendar_id, current.event_id, mapping_id=mapping_id)
                if reread is None:
                    self._confirm_calendar_accessible(calendar_id, mapping_id=mapping_id)
                    return
                if reread.status == "cancelled":
                    return
                is_ours, is_uncertain, _, _ = verify_ownership_properties(
                    self._ownership_key,
                    calendar_id=calendar_id,
                    event_id=reread.event_id,
                    tenant_digest=self._tenant_digest,
                    mapping_id=mapping_id,
                    properties=reread.private_properties,
                )
                if is_uncertain or not is_ours or reread.attendees_count > 0:
                    raise ProviderUncertaintyError(
                        "managed event ownership changed before deletion",
                        mapping_id=mapping_id,
                    )
                current = reread
                continue
            if resp.status_code == 403:
                raise PermissionCheckError("publisher lacks delete permission on calendar", mapping_id=mapping_id)
            raise TransientOperationError(
                f"Google Calendar delete failed (HTTP {resp.status_code})",
                mapping_id=mapping_id,
            )
        raise TransientOperationError("Google Calendar conditional delete exhausted retry", mapping_id=mapping_id)
