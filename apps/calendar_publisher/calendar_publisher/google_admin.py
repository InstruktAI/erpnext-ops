"""Separate administrative Google Calendar provisioner (discovery, adoption/creation, managed ACLs, subscription, retirement)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import requests

from calendar_publisher.google_auth import OfflineTokenManager
from calendar_publisher.models import (
    AuthorizationError,
    CalendarOwnershipMode,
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


def subscribe_member_calendar(
    *,
    api_base_url: str,
    member_token: str,
    calendar_id: str,
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
) -> Mapping[str, object]:
    """Subscribe a member's CalendarList to a shared calendar without administrative credentials."""
    validated_base = validate_google_origin(api_base_url, label="api_base_url")
    session = requests.Session()
    session.headers.update({"Accept": "application/json"})
    if ca_cert_path:
        session.verify = ca_cert_path
    try:
        resp = session.post(
            f"{validated_base}/users/me/calendarList",
            json={"id": calendar_id},
            headers={"Authorization": f"Bearer {member_token}"},
            timeout=timeout_seconds,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise TransientOperationError("Google Calendar subscription endpoint unreachable") from exc
    finally:
        session.close()
    if 300 <= resp.status_code < 400:
        raise PermissionCheckError("Google Calendar subscription endpoint unexpectedly redirected request")
    if resp.status_code == 401:
        raise AuthorizationError("member credentials rejected during calendar subscription")
    if resp.status_code == 403:
        raise PermissionCheckError("member lacks access or CalendarList write scope to subscribe to calendar")
    if resp.status_code not in {200, 201}:
        raise TransientOperationError(f"calendar subscription failed (HTTP {resp.status_code})")
    try:
        body: object = resp.json()
    except ValueError as exc:
        raise TransientOperationError("Google Calendar subscription returned non-JSON response") from exc
    if not isinstance(body, Mapping):
        raise ProviderUncertaintyError("malformed calendarList insert response")
    return body


class GoogleCalendarAdminClient:
    """Administrative Google Calendar client strictly isolated from runtime event publication."""

    def __init__(
        self,
        *,
        api_base_url: str,
        token_manager: OfflineTokenManager,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
    ) -> None:
        self._base_url = validate_google_origin(api_base_url, label="api_base_url")
        self._tokens = token_manager
        self._timeout = timeout_seconds
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/json"})
        if ca_cert_path:
            self._session.verify = ca_cert_path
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
    ) -> requests.Response:
        token = self._tokens.get_access_token()
        url = f"{self._base_url}{path}"
        self.api_calls += 1
        try:
            resp = self._session.request(
                method,
                url,
                params=params,
                json=json_body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise TransientOperationError("Google Calendar administrative API unreachable") from exc
        if 300 <= resp.status_code < 400:
            raise PermissionCheckError("Google Calendar administrative API unexpectedly redirected request")
        if resp.status_code == 401:
            raise AuthorizationError("Google administrative credentials rejected (401)")
        return resp

    def discover_calendars(self) -> tuple[CalendarSummary, ...]:
        """List accessible calendars from CalendarList with immutable IDs and dataOwner."""
        results: list[CalendarSummary] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(100):
            params: dict[str, str] = {"maxResults": "250"}
            if page_token is not None:
                params["pageToken"] = page_token
            resp = self._request("GET", "/users/me/calendarList", params=params)
            if resp.status_code != 200:
                raise TransientOperationError(f"calendar discovery failed (HTTP {resp.status_code})")
            body: object = resp.json()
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
        resp = self._request("GET", f"/calendars/{quote(calendar_id, safe='')}")
        if resp.status_code == 404:
            raise PermissionCheckError("target calendar for adoption does not exist")
        if resp.status_code == 403:
            raise PermissionCheckError("administrative identity lacks access to adopt target calendar")
        if resp.status_code != 200:
            raise TransientOperationError(f"failed to inspect calendar for adoption (HTTP {resp.status_code})")
        body: object = resp.json()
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
        resp = self._request("POST", "/calendars", json_body={"summary": summary, "timeZone": timezone})
        if resp.status_code == 403:
            raise PermissionCheckError("administrative identity lacks permission to create calendars")
        if resp.status_code not in {200, 201}:
            raise TransientOperationError(f"calendar creation failed (HTTP {resp.status_code})")
        body: object = resp.json()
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
        path = f"/calendars/{quote(calendar_id, safe='')}/acl"
        for _ in range(100):
            params: dict[str, str] = {"maxResults": "250"}
            if page_token is not None:
                params["pageToken"] = page_token
            resp = self._request("GET", path, params=params)
            if resp.status_code == 403:
                raise PermissionCheckError("administrative identity lacks ACL read permission")
            if resp.status_code != 200:
                raise TransientOperationError(f"ACL list failed (HTTP {resp.status_code})")
            body: object = resp.json()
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
    ) -> tuple[AclGrantRecord, ...]:
        """Ensure audience reader groups and publisher writer grants exist; return ONLY newly added managed grants."""
        existing = self.list_acls(calendar_id)
        existing_by_target = {(r.scope_type, r.scope_value): r for r in existing.values()}

        desired_rules: list[tuple[str, str, str]] = [
            ("reader", "group", group.strip().lower()) for group in reader_groups
        ] + [("writer", "user", account.strip().lower()) for account in writer_accounts]

        newly_managed: list[AclGrantRecord] = []
        path = f"/calendars/{quote(calendar_id, safe='')}/acl"
        for role, scope_type, scope_value in desired_rules:
            preexisting = existing_by_target.get((scope_type, scope_value))
            if preexisting is not None:
                if preexisting.role == role:
                    # Preserve pre-existing grant without claiming it as publisher-managed.
                    continue
                raise PermissionCheckError(
                    f"pre-existing ACL grant for {scope_type}:{scope_value} has role '{preexisting.role}' instead of '{role}'"
                )
            resp = self._request(
                "POST",
                path,
                params={"sendNotifications": "false"},
                json_body={
                    "role": role,
                    "scope": {"type": scope_type, "value": scope_value},
                },
            )
            if resp.status_code == 403:
                raise PermissionCheckError("administrative identity lacks ACL write permission")
            if resp.status_code not in {200, 201}:
                raise TransientOperationError(f"ACL grant failed (HTTP {resp.status_code})")
            body: object = resp.json()
            if not isinstance(body, Mapping):
                raise ProviderUncertaintyError("malformed ACL insert response")
            newly_managed.append(
                AclGrantRecord(
                    rule_id=str(body.get("id") or f"{scope_type}:{scope_value}"),
                    role=role,
                    scope_type=scope_type,
                    scope_value=scope_value,
                )
            )
        return tuple(newly_managed)

    def revoke_managed_acls(
        self,
        calendar_id: str,
        grants: Sequence[AclGrantRecord],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Remove only current ACL rules still matching recorded managed grants.

        Returns (revoked_rule_ids, skipped_changed_rule_ids).
        """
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
                # Grant was modified externally; do not blindly revoke.
                skipped.append(grant.rule_id)
                continue
            path = f"/calendars/{quote(calendar_id, safe='')}/acl/{quote(grant.rule_id, safe='')}"
            resp = self._request("DELETE", path)
            if resp.status_code not in {200, 204, 404}:
                raise TransientOperationError(f"ACL revocation failed (HTTP {resp.status_code})")
            revoked.append(grant.rule_id)
        return tuple(revoked), tuple(skipped)

    def subscribe_member_calendar(self, *, member_token: str, calendar_id: str) -> Mapping[str, object]:
        """Subscribe a member's CalendarList to a shared calendar (separate from group ACL grant)."""
        url = f"{self._base_url}/users/me/calendarList"
        self.api_calls += 1
        resp = self._session.post(
            url,
            json={"id": calendar_id},
            headers={"Authorization": f"Bearer {member_token}"},
            timeout=self._timeout,
            allow_redirects=False,
        )
        if resp.status_code == 403:
            raise PermissionCheckError("member lacks access or CalendarList write scope to subscribe to calendar")
        if resp.status_code not in {200, 201}:
            raise TransientOperationError(f"calendar subscription failed (HTTP {resp.status_code})")
        body: object = resp.json()
        if not isinstance(body, Mapping):
            raise ProviderUncertaintyError("malformed calendarList insert response")
        return body
