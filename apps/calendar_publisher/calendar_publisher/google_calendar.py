"""Google Calendar v3 runtime adapter: destination verification, paginated inventory, and idempotent writes."""

from collections.abc import Callable, Mapping
from urllib.parse import quote

import requests

from calendar_publisher.google_auth import OfflineTokenManager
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


def _parse_observed_event(raw: Mapping[str, object]) -> ObservedEvent:
    event_id = str(raw.get("id") or "").strip()
    etag = str(raw.get("etag") or "").strip()
    status = str(raw.get("status") or "confirmed").strip().lower()
    summary = str(raw.get("summary") or "")
    description = str(raw.get("description") or "")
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
        self._sleep = sleep_fn or (lambda _s: None)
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
    ) -> requests.Response:
        url = f"{self._config.google_api_base_url}{path}"
        attempts = max(1, self._config.max_retries + 1) if retry_transient else 1
        refreshed_on_401 = False
        last_exc: Exception | None = None
        for attempt in range(attempts):
            token = self._tokens.get_access_token(force_refresh=refreshed_on_401)
            headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
            if extra_headers:
                headers.update(extra_headers)
            self.api_calls += 1
            try:
                resp = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=self._config.request_timeout_seconds,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if retry_transient and attempt + 1 < attempts:
                    self._sleep(min(4.0, 0.25 * (2**attempt)))
                    continue
                raise TransientOperationError("Google Calendar API unreachable") from exc

            if resp.status_code == 401 and not refreshed_on_401:
                refreshed_on_401 = True
                continue
            if resp.status_code == 401:
                raise AuthorizationError("Google Calendar API rejected publisher authorization (401)")
            if resp.status_code in {429, 500, 502, 503, 504} and retry_transient and attempt + 1 < attempts:
                self._sleep(min(4.0, 0.25 * (2**attempt)))
                continue
            return resp
        raise TransientOperationError("Google Calendar API request exhausted retries") from last_exc

    def verify_destination(self, destination: CalendarDestination, *, mapping_id: str) -> None:
        """Verify calendar ownership, timezone, and complete paginated audience ACLs fail-closed."""
        cal_path = f"/calendars/{quote(destination.calendar_id, safe='')}"
        meta_resp = self._request("GET", cal_path)
        if meta_resp.status_code == 403:
            raise PermissionCheckError("publisher lacks access to destination calendar", mapping_id=mapping_id)
        if meta_resp.status_code == 404:
            raise PermissionCheckError("destination calendar does not exist", mapping_id=mapping_id)
        if meta_resp.status_code != 200:
            raise TransientOperationError(
                f"unable to read destination calendar metadata (HTTP {meta_resp.status_code})",
                mapping_id=mapping_id,
            )
        meta: object = meta_resp.json()
        if not isinstance(meta, Mapping):
            raise ProviderUncertaintyError("malformed destination calendar metadata", mapping_id=mapping_id)

        observed_id = str(meta.get("id") or "").strip()
        if observed_id != destination.calendar_id:
            raise PermissionCheckError("destination calendar ID mismatch", mapping_id=mapping_id)

        data_owner = str(meta.get("dataOwner") or "").strip().lower()
        if not data_owner or data_owner != destination.expected_data_owner:
            raise PermissionCheckError(
                "destination calendar dataOwner does not match expected company owner",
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
            allowed_owners.add(self._config.expected_google_account)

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
        if not (expected_writers & (observed_writers | observed_owners)):
            raise PermissionCheckError(
                "destination calendar lacks writer/owner grant for runtime publisher account",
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
            resp = self._request("GET", path, params=params)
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
            body: object = resp.json()
            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError("malformed ACL list response", mapping_id=mapping_id)
            raw_items = body.get("items", [])
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("malformed ACL items list", mapping_id=mapping_id)
            for item in raw_items:
                if isinstance(item, Mapping):
                    entries.append(item)
            next_token = body.get("nextPageToken")
            if not next_token:
                return entries
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("Google Calendar ACL pagination looped", mapping_id=mapping_id)
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("Google Calendar ACL pagination exceeded bound", mapping_id=mapping_id)

    def list_events(self, calendar_id: str, *, mapping_id: str) -> tuple[ObservedEvent, ...]:
        """Fetch the complete paginated event inventory (including tombstones via showDeleted=true)."""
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
            resp = self._request("GET", path, params=params)
            if resp.status_code == 403:
                raise PermissionCheckError("publisher lacks read permission on calendar events", mapping_id=mapping_id)
            if resp.status_code != 200:
                raise TransientOperationError(
                    f"failed to list Google Calendar events (HTTP {resp.status_code})",
                    mapping_id=mapping_id,
                )
            body: object = resp.json()
            if not isinstance(body, Mapping):
                raise TransientOperationError("malformed Google Calendar events response", mapping_id=mapping_id)
            raw_items = body.get("items", [])
            if not isinstance(raw_items, list):
                raise TransientOperationError("malformed Google Calendar items array", mapping_id=mapping_id)
            for item in raw_items:
                if not isinstance(item, Mapping):
                    continue
                parsed = _parse_observed_event(item)
                if not parsed.event_id:
                    continue
                if parsed.event_id in seen_ids:
                    raise TransientOperationError(
                        "duplicate event_id encountered during paginated provider scan",
                        mapping_id=mapping_id,
                    )
                seen_ids.add(parsed.event_id)
                events.append(parsed)

            next_token = body.get("nextPageToken")
            if not next_token:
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
        resp = self._request("GET", path)
        if resp.status_code == 404:
            return None
        if resp.status_code == 403:
            raise PermissionCheckError("publisher lacks permission to read event", mapping_id=mapping_id)
        if resp.status_code != 200:
            raise TransientOperationError(
                f"failed to fetch event (HTTP {resp.status_code})",
                mapping_id=mapping_id,
            )
        body: object = resp.json()
        if not isinstance(body, Mapping):
            raise TransientOperationError("malformed event response", mapping_id=mapping_id)
        return _parse_observed_event(body)

    def create_event_idempotent(
        self,
        calendar_id: str,
        desired: DesiredOccurrence,
        *,
        initial_incarnation: int,
    ) -> ObservedEvent:
        """Insert a sanitized event with deterministic ID, ambiguous-write lookup, and tombstone succession."""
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
                )
            except TransientOperationError:
                # Ambiguous network/timeout write: inspect exact deterministic ID before retrying.
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is not None:
                    resolved = self._resolve_existing_on_conflict(calendar_id, desired, existing, incarnation)
                    if resolved is not None:
                        return resolved
                    incarnation += 1
                    continue
                # Confirmed absent after ambiguous failure; retry once via normal loop at same incarnation.
                resp = self._request(
                    "POST",
                    path,
                    params={"sendUpdates": "none"},
                    json_body=body,
                    retry_transient=True,
                )

            if resp.status_code in {200, 201}:
                created_raw: object = resp.json()
                if not isinstance(created_raw, Mapping):
                    raise TransientOperationError("malformed insert response", mapping_id=desired.mapping_id)
                return _parse_observed_event(created_raw)

            if resp.status_code == 409:
                existing = self.get_event(calendar_id, event_id, mapping_id=desired.mapping_id)
                if existing is None:
                    # 409 on a deleted tombstone that returns 404 on GET -> advance deterministic incarnation.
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
            if resp.status_code in {429, 500, 502, 503, 504}:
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
            "exceeded deterministic tombstone incarnation bound", mapping_id=desired.mapping_id
        )

    def _resolve_existing_on_conflict(
        self,
        calendar_id: str,
        desired: DesiredOccurrence,
        existing: ObservedEvent,
        incarnation: int,
    ) -> ObservedEvent | None:
        """Inspect an existing event on 409 or ambiguous timeout. Returns None if it is a tombstone to advance past."""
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
        """Conditionally update a managed event with If-Match; re-read and re-verify once on 412."""
        current = observed
        for attempt in range(2):
            body = _build_event_body(
                desired,
                event_id=current.event_id,
                incarnation=incarnation,
                calendar_id=calendar_id,
                ownership_key=self._ownership_key,
                tenant_digest=self._tenant_digest,
            )
            path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(current.event_id, safe='')}"
            headers = {"If-Match": current.etag} if current.etag else None
            resp = self._request(
                "PUT",
                path,
                params={"sendUpdates": "none"},
                json_body=body,
                extra_headers=headers,
            )
            if resp.status_code == 200:
                updated_raw: object = resp.json()
                if not isinstance(updated_raw, Mapping):
                    raise TransientOperationError("malformed update response", mapping_id=desired.mapping_id)
                return _parse_observed_event(updated_raw)
            if resp.status_code == 412 and attempt == 0:
                reread = self.get_event(calendar_id, current.event_id, mapping_id=desired.mapping_id)
                if reread is None or reread.status == "cancelled":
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
                    "publisher lacks update permission on calendar", mapping_id=desired.mapping_id
                )
            raise TransientOperationError(
                f"Google Calendar conditional update failed (HTTP {resp.status_code})",
                mapping_id=desired.mapping_id,
            )
        raise TransientOperationError(
            "Google Calendar conditional update exhausted conflict retry", mapping_id=desired.mapping_id
        )

    def delete_event_conditional(
        self,
        calendar_id: str,
        observed: ObservedEvent,
        *,
        mapping_id: str,
    ) -> None:
        """Conditionally delete a verified managed event with If-Match."""
        current = observed
        for attempt in range(2):
            path = f"/calendars/{quote(calendar_id, safe='')}/events/{quote(current.event_id, safe='')}"
            headers = {"If-Match": current.etag} if current.etag else None
            resp = self._request("DELETE", path, params={"sendUpdates": "none"}, extra_headers=headers)
            if resp.status_code in {200, 204, 404, 410}:
                return
            if resp.status_code == 412 and attempt == 0:
                reread = self.get_event(calendar_id, current.event_id, mapping_id=mapping_id)
                if reread is None or reread.status == "cancelled":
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
