"""Separate administrative Google Calendar provisioner built on google-api-python-client."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httplib2
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from calendar_publisher.google_auth import OfflineTokenManager
from calendar_publisher.models import (
    AuthorizationError,
    CalendarOwnershipMode,
    GoogleEndpointRole,
    PermissionCheckError,
    ProviderUncertaintyError,
    TransientOperationError,
    validate_google_origin,
)


@dataclass(frozen=True)
class CalendarSummary:
    """Discovered or provisioned Google Calendar metadata."""

    calendar_id: str
    summary: str
    timezone: str
    data_owner: str
    access_role: str


@dataclass(frozen=True)
class AclGrantRecord:
    """Recorded managed ACL rule introduced by provisioning for later safe retirement."""

    rule_id: str
    role: str
    scope_type: str
    scope_value: str

    def to_dict(self) -> dict[str, str]:
        return {
            "role": self.role,
            "rule_id": self.rule_id,
            "scope_type": self.scope_type,
            "scope_value": self.scope_value,
        }


@dataclass(frozen=True)
class ProvisionedCalendar:
    """Result of adopting or creating a calendar with managed audience ACL grants."""

    calendar: CalendarSummary
    ownership_mode: CalendarOwnershipMode
    managed_grants: tuple[AclGrantRecord, ...]


class _StaticBearerHttp:
    """httplib2 transport attaching a single member bearer token with follow_redirects=False."""

    def __init__(
        self,
        *,
        bearer_token: str,
        timeout_seconds: float,
        ca_cert_path: str | None,
        on_call: Callable[[], None] | None = None,
    ) -> None:
        self._bearer = bearer_token
        self._http = httplib2.Http(timeout=timeout_seconds, ca_certs=ca_cert_path)
        self._http.follow_redirects = False
        self._on_call = on_call
        self.calls = 0

    def close(self) -> None:
        self._http.close()

    def request(
        self,
        uri: str,
        method: str = "GET",
        body: object = None,
        headers: dict[str, str] | None = None,
        redirections: int = 0,
        connection_type: object = None,
    ) -> tuple[Any, bytes]:
        _ = redirections
        req_headers = dict(headers) if headers is not None else {}
        req_headers["Authorization"] = f"Bearer {self._bearer}"
        self.calls += 1
        if self._on_call is not None:
            self._on_call()
        resp, content = self._http.request(
            uri,
            method=method,
            body=body,
            headers=req_headers,
            redirections=0,
            connection_type=connection_type,
        )
        return resp, bytes(content)


def subscribe_member_calendar(
    *,
    api_base_url: str,
    member_token: str,
    calendar_id: str,
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
    allow_synthetic_loopback: bool = False,
    on_call: Callable[[], None] | None = None,
) -> tuple[Mapping[str, object], int]:
    """Subscribe a member's CalendarList to a shared calendar via google-api-python-client."""
    validated_base = validate_google_origin(
        api_base_url,
        role=GoogleEndpointRole.CALENDAR_API,
        label="api_base_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    transport = _StaticBearerHttp(
        bearer_token=member_token,
        timeout_seconds=timeout_seconds,
        ca_cert_path=ca_cert_path,
        on_call=on_call,
    )
    service: Any = build(
        "calendar",
        "v3",
        http=transport,
        static_discovery=True,
        client_options={"api_endpoint": validated_base},
    )
    try:
        body: object = service.calendarList().insert(body={"id": calendar_id}).execute(num_retries=0)
    except HttpError as exc:
        status = int(exc.resp.status)
        if 300 <= status < 400:
            raise PermissionCheckError("Google Calendar subscription endpoint unexpectedly redirected request") from exc
        if status == 401:
            raise AuthorizationError("member credentials rejected during calendar subscription") from exc
        if status == 403:
            raise PermissionCheckError(
                "member lacks access or CalendarList write scope to subscribe to calendar"
            ) from exc
        raise TransientOperationError(f"calendar subscription failed (HTTP {status})") from exc
    except (OSError, httplib2.HttpLib2Error) as exc:
        raise TransientOperationError("Google Calendar subscription endpoint unreachable") from exc
    finally:
        service.close()
    if not isinstance(body, Mapping):
        raise ProviderUncertaintyError("malformed calendarList insert response")
    return body, transport.calls


class GoogleCalendarAdminClient:
    """Administrative Google Calendar client built on google-api-python-client, isolated from runtime sync."""

    def __init__(
        self,
        *,
        api_base_url: str,
        token_manager: OfflineTokenManager,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
        allow_synthetic_loopback: bool = False,
    ) -> None:
        self._base_url = validate_google_origin(
            api_base_url,
            role=GoogleEndpointRole.CALENDAR_API,
            label="api_base_url",
            allow_synthetic_loopback=allow_synthetic_loopback,
        )
        self._tokens = token_manager
        self._timeout = timeout_seconds
        self._ca_cert_path = ca_cert_path
        self.api_calls = 0
        self._http = token_manager.build_authorized_http(on_request=self._record_admin_call)
        self._service: Any = build(
            "calendar",
            "v3",
            http=self._http,
            static_discovery=True,
            client_options={"api_endpoint": self._base_url},
        )

    def _record_admin_call(self) -> None:
        self.api_calls += 1

    def close(self) -> None:
        self._service.close()

    def _exec(self, request: Any) -> Any:
        try:
            return request.execute(num_retries=0)
        except AuthorizationError:
            raise
        except HttpError as exc:
            status = int(exc.resp.status)
            if 300 <= status < 400:
                raise PermissionCheckError(
                    "Google Calendar administrative API unexpectedly redirected request"
                ) from exc
            if status == 401:
                raise AuthorizationError("Google administrative credentials rejected (401)") from exc
            raise
        except (OSError, httplib2.HttpLib2Error) as exc:
            raise TransientOperationError("Google Calendar administrative API unreachable") from exc

    def discover_calendars(self) -> tuple[CalendarSummary, ...]:
        """List accessible calendars from CalendarList with immutable IDs and dataOwner."""
        results: list[CalendarSummary] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(100):
            try:
                body: object = self._exec(
                    self._service.calendarList().list(
                        maxResults=250,
                        **({"pageToken": page_token} if page_token is not None else {}),
                    )
                )
            except HttpError as exc:
                raise TransientOperationError(f"calendar discovery failed (HTTP {exc.resp.status})") from exc
            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError("malformed calendarList response")
            raw_items = body.get("items", [])
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("malformed calendarList items")
            for item in raw_items:
                if not isinstance(item, Mapping):
                    raise ProviderUncertaintyError("malformed calendarList entry")
                results.append(
                    CalendarSummary(
                        calendar_id=str(item.get("id") or ""),
                        summary=str(item.get("summary") or ""),
                        timezone=str(item.get("timeZone") or ""),
                        data_owner=str(item.get("dataOwner") or "").lower(),
                        access_role=str(item.get("accessRole") or ""),
                    )
                )
            next_token = body.get("nextPageToken")
            if not next_token:
                return tuple(results)
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("calendarList pagination looped")
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("calendarList discovery exceeded page limit")

    def adopt_calendar(
        self,
        calendar_id: str,
        *,
        expected_data_owner: str,
        expected_timezone: str,
    ) -> CalendarSummary:
        """Adopt an existing secondary calendar strictly by immutable ID after verifying ownership and timezone."""
        try:
            body: object = self._exec(self._service.calendars().get(calendarId=calendar_id))
        except HttpError as exc:
            status = int(exc.resp.status)
            if status == 404:
                raise PermissionCheckError("target calendar for adoption does not exist") from exc
            if status == 403:
                raise PermissionCheckError("administrative identity lacks access to adopt target calendar") from exc
            raise TransientOperationError(f"failed to inspect calendar for adoption (HTTP {status})") from exc
        if not isinstance(body, Mapping):
            raise ProviderUncertaintyError("malformed calendar metadata")
        observed_id = str(body.get("id") or "").strip()
        data_owner = str(body.get("dataOwner") or "").strip().lower()
        timezone = str(body.get("timeZone") or "").strip()
        if observed_id != calendar_id:
            raise PermissionCheckError("adopted calendar ID mismatch")
        if data_owner != expected_data_owner.lower():
            raise PermissionCheckError("adopted calendar dataOwner does not match expected company owner")
        if expected_timezone and timezone and timezone != expected_timezone:
            raise PermissionCheckError("adopted calendar timezone does not match configured company timezone")
        return CalendarSummary(
            calendar_id=observed_id,
            summary=str(body.get("summary") or ""),
            timezone=timezone,
            data_owner=data_owner,
            access_role="owner",
        )

    def create_calendar(self, *, summary: str, timezone: str) -> CalendarSummary:
        """Create a new company-owned secondary Google Calendar."""
        try:
            body: object = self._exec(self._service.calendars().insert(body={"summary": summary, "timeZone": timezone}))
        except HttpError as exc:
            status = int(exc.resp.status)
            if status == 403:
                raise PermissionCheckError("administrative identity lacks permission to create calendars") from exc
            raise TransientOperationError(f"calendar creation failed (HTTP {status})") from exc
        if not isinstance(body, Mapping):
            raise ProviderUncertaintyError("malformed create calendar response")
        return CalendarSummary(
            calendar_id=str(body.get("id") or ""),
            summary=str(body.get("summary") or ""),
            timezone=str(body.get("timeZone") or timezone),
            data_owner=str(body.get("dataOwner") or self._tokens.grant.account_email).lower(),
            access_role="owner",
        )

    def list_acls(self, calendar_id: str) -> dict[str, AclGrantRecord]:
        """Return existing ACL inventory keyed by rule_id."""
        existing: dict[str, AclGrantRecord] = {}
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(100):
            try:
                body: object = self._exec(
                    self._service.acl().list(
                        calendarId=calendar_id,
                        maxResults=250,
                        **({"pageToken": page_token} if page_token is not None else {}),
                    )
                )
            except HttpError as exc:
                status = int(exc.resp.status)
                if status == 403:
                    raise PermissionCheckError("administrative identity lacks ACL read permission") from exc
                raise TransientOperationError(f"ACL list failed (HTTP {status})") from exc
            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError("malformed ACL list response")
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raise ProviderUncertaintyError("malformed ACL items list")
            for item in raw_items:
                if not isinstance(item, Mapping):
                    raise ProviderUncertaintyError("malformed ACL entry")
                scope = item.get("scope")
                if not isinstance(scope, Mapping):
                    raise ProviderUncertaintyError("malformed ACL scope")
                rec = AclGrantRecord(
                    rule_id=str(item.get("id") or ""),
                    role=str(item.get("role") or ""),
                    scope_type=str(scope.get("type") or ""),
                    scope_value=str(scope.get("value") or "").lower(),
                )
                existing[rec.rule_id] = rec
            next_token = body.get("nextPageToken")
            if not next_token:
                return existing
            token_str = str(next_token)
            if token_str in seen_tokens:
                raise TransientOperationError("ACL pagination looped")
            seen_tokens.add(token_str)
            page_token = token_str
        raise TransientOperationError("ACL pagination exceeded bound")

    def sync_audience_acls(
        self,
        calendar_id: str,
        *,
        reader_groups: Sequence[str],
        writer_accounts: Sequence[str],
        on_grant_created: Callable[[AclGrantRecord], None] | None = None,
    ) -> tuple[AclGrantRecord, ...]:
        """Pre-validate all desired ACL rules before mutating, insert missing grants, and notify per confirmed grant."""
        existing = self.list_acls(calendar_id)
        existing_by_target = {(r.scope_type, r.scope_value): r for r in existing.values()}

        desired_rules: list[tuple[str, str, str]] = [
            ("reader", "group", group.strip().lower()) for group in reader_groups
        ] + [("writer", "user", account.strip().lower()) for account in writer_accounts]

        # Phase 1: Validate every desired rule against existing ACLs BEFORE performing ANY write.
        to_insert: list[tuple[str, str, str]] = []
        for role, scope_type, scope_value in desired_rules:
            preexisting = existing_by_target.get((scope_type, scope_value))
            if preexisting is not None:
                if preexisting.role == role:
                    continue
                raise PermissionCheckError(
                    f"pre-existing ACL grant for {scope_type}:{scope_value} has role '{preexisting.role}' instead of '{role}'"
                )
            to_insert.append((role, scope_type, scope_value))

        # Phase 2: Insert missing grants and invoke on_grant_created immediately upon each confirmed insert.
        newly_managed: list[AclGrantRecord] = []
        for role, scope_type, scope_value in to_insert:
            try:
                body: object = self._exec(
                    self._service.acl().insert(
                        calendarId=calendar_id,
                        sendNotifications=False,
                        body={
                            "role": role,
                            "scope": {"type": scope_type, "value": scope_value},
                        },
                    )
                )
            except HttpError as exc:
                status = int(exc.resp.status)
                if status == 403:
                    raise PermissionCheckError("administrative identity lacks ACL write permission") from exc
                raise TransientOperationError(f"ACL grant failed (HTTP {status})") from exc
            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError("malformed ACL insert response")
            record = AclGrantRecord(
                rule_id=str(body.get("id") or f"{scope_type}:{scope_value}"),
                role=role,
                scope_type=scope_type,
                scope_value=scope_value,
            )
            newly_managed.append(record)
            if on_grant_created is not None:
                on_grant_created(record)
        return tuple(newly_managed)

    def revoke_managed_acls(
        self,
        calendar_id: str,
        grants: Sequence[AclGrantRecord],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Remove only current ACL rules still matching recorded managed grants."""
        current = self.list_acls(calendar_id)
        revoked: list[str] = []
        skipped: list[str] = []
        for grant in grants:
            observed = current.get(grant.rule_id)
            if observed is None:
                continue
            if (
                observed.role != grant.role
                or observed.scope_type != grant.scope_type
                or observed.scope_value != grant.scope_value
            ):
                skipped.append(grant.rule_id)
                continue
            try:
                self._exec(self._service.acl().delete(calendarId=calendar_id, ruleId=grant.rule_id))
            except HttpError as exc:
                status = int(exc.resp.status)
                if status != 404:
                    raise TransientOperationError(f"ACL revocation failed (HTTP {status})") from exc
            revoked.append(grant.rule_id)
        return tuple(revoked), tuple(skipped)
