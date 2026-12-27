"""Dedicated read-only ERPNext source client, negative-access verifier, and generation-bound pager."""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import requests
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
    wait_exponential_jitter,
)

from calendar_publisher.models import (
    SOURCE_CONTRACT_VERSION,
    AuthorizationError,
    PermissionCheckError,
    PublisherConfig,
    SourceAbsence,
    SourceSnapshot,
    TransientOperationError,
)

PROJECTION_ENDPOINT_PATH = "/api/method/site_blueprint.calendar_source.list_approved_absences"
_ALLOWED_ITEM_KEYS = frozenset(
    {
        "source_name",
        "employee_id",
        "display_name",
        "from_date",
        "to_date",
        "half_day",
        "half_day_date",
    }
)
_MAX_SCAN_PAGES = 200
_RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})


@dataclass(frozen=True)
class ErpApiCredentials:
    """Dedicated read-only ERPNext API token pair."""

    api_key: str
    api_secret: str

    def authorization_header(self) -> str:
        return f"token {self.api_key}:{self.api_secret}"


def load_erp_api_credentials(path: Path) -> ErpApiCredentials:
    """Load read-only ERPNext API credentials from a protected slot file (JSON or key:secret)."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise AuthorizationError("unable to read ERPNext API token slot") from exc
    if not raw:
        raise AuthorizationError("ERPNext API token slot is empty")
    if raw.startswith("{"):
        try:
            parsed: object = json.loads(raw)
        except ValueError as exc:
            raise AuthorizationError("ERPNext API token slot contains invalid JSON") from exc
        if not isinstance(parsed, Mapping):
            raise AuthorizationError("ERPNext API token slot JSON must be an object")
        key = str(parsed.get("api_key") or "").strip()
        secret = str(parsed.get("api_secret") or "").strip()
    elif ":" in raw:
        key, secret = (part.strip() for part in raw.split(":", 1))
    else:
        raise AuthorizationError("ERPNext API token slot must be JSON or 'api_key:api_secret'")
    if not key or not secret:
        raise AuthorizationError("ERPNext API token slot is missing api_key or api_secret")
    return ErpApiCredentials(api_key=key, api_secret=secret)


def _extract_payload(response: requests.Response) -> Mapping[str, object]:
    try:
        body: object = response.json()
    except ValueError as exc:
        raise TransientOperationError("ERPNext source endpoint returned non-JSON response") from exc
    if not isinstance(body, Mapping):
        raise TransientOperationError("ERPNext source response root must be a JSON object")
    inner = body.get("message", body)
    if not isinstance(inner, Mapping):
        raise TransientOperationError("ERPNext source response payload must be a JSON object")
    return inner


def _parse_iso_date(value: object, field_name: str) -> date:
    if not isinstance(value, str):
        raise PermissionCheckError(f"ERPNext source item field '{field_name}' must be an ISO date string")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise PermissionCheckError(f"ERPNext source item field '{field_name}' is not a valid ISO date") from exc


def _is_retryable_response(response: object) -> bool:
    return isinstance(response, requests.Response) and response.status_code in _RETRYABLE_STATUS_CODES


class ErpNextSourceClient:
    """Read-only HTTP client for the site_blueprint approved-absence projection contract."""

    def __init__(
        self,
        config: PublisherConfig,
        credentials: ErpApiCredentials,
        *,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._config = config
        self._sleep = sleep_fn or time.sleep
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": credentials.authorization_header(),
                "Accept": "application/json",
            }
        )
        parsed = urlsplit(config.erpnext_base_url)
        if parsed.hostname and parsed.hostname.lower() != config.site_fqdn:
            self._session.headers["Host"] = config.site_fqdn
        if config.ca_cert_path:
            self._session.verify = config.ca_cert_path
        self.api_calls = 0

    def close(self) -> None:
        self._session.close()

    def _get(
        self,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> requests.Response:
        url = f"{self._config.erpnext_base_url}{path}"
        attempts = max(1, self._config.max_retries + 1)
        retrying = Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(multiplier=0.25, max=4.0),
            retry=retry_if_exception_type(requests.RequestException) | retry_if_result(_is_retryable_response),
            sleep=self._sleep,
            reraise=True,
        )

        def _call() -> requests.Response:
            self.api_calls += 1
            return self._session.get(
                url,
                params=params,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )

        try:
            response = retrying(_call)
        except RetryError as exc:
            last = exc.last_attempt.result() if not exc.last_attempt.failed else None
            if isinstance(last, requests.Response):
                response = last
            else:
                raise TransientOperationError("ERPNext source retries exhausted") from exc
        except requests.RequestException as exc:
            raise TransientOperationError("ERPNext source unreachable") from exc
        if 300 <= response.status_code < 400:
            raise PermissionCheckError("ERPNext source unexpectedly redirected credential-bearing request")
        return response

    def fetch_approved_absences(self) -> SourceSnapshot:
        """Fetch a complete, generation-consistent paginated snapshot of submitted approved leaves."""
        absences: list[SourceAbsence] = []
        seen_names: set[str] = set()
        seen_cursors: set[str] = set()
        after_name: str | None = None
        generation: str | None = None
        expected_total: int | None = None
        site_fqdn = ""
        company = ""
        authenticated_user = ""
        display_name_field = ""

        for _ in range(_MAX_SCAN_PAGES):
            params: dict[str, str | int] = {
                "company": self._config.accounting_company,
                "page_size": self._config.page_size,
            }
            if after_name is not None:
                params["after_name"] = after_name
            if generation is not None:
                params["expected_generation"] = generation

            response = self._get(PROJECTION_ENDPOINT_PATH, params=params)
            if response.status_code == 401:
                raise AuthorizationError("ERPNext source rejected integration credentials (401)")
            if response.status_code == 403:
                raise PermissionCheckError("ERPNext source denied approved-absence projection (403)")
            if response.status_code in {409, 417}:
                raise TransientOperationError("ERPNext source snapshot changed during paginated scan")
            if response.status_code >= 500 or response.status_code == 429:
                raise TransientOperationError(f"ERPNext source transient error ({response.status_code})")
            if response.status_code != 200:
                raise PermissionCheckError(f"ERPNext source returned unexpected HTTP {response.status_code}")

            payload = _extract_payload(response)
            if str(payload.get("contract_version", "")) != SOURCE_CONTRACT_VERSION:
                raise PermissionCheckError("ERPNext source contract_version mismatch")

            resp_site = str(payload.get("site_fqdn") or "").strip().lower()
            resp_company = str(payload.get("company") or "").strip()
            resp_user = str(payload.get("authenticated_user") or "").strip()
            resp_field = str(payload.get("display_name_field") or "").strip()
            if resp_site != self._config.site_fqdn:
                raise PermissionCheckError("ERPNext source site_fqdn does not match configured site")
            if resp_company != self._config.accounting_company:
                raise PermissionCheckError("ERPNext source company does not match configured accounting company")
            if resp_user != self._config.expected_source_user:
                raise PermissionCheckError("ERPNext source authenticated_user does not match dedicated identity")
            if resp_field != self._config.expected_display_name_field:
                raise PermissionCheckError("ERPNext source display_name_field does not match approved policy")

            resp_gen = str(payload.get("generation") or "").strip()
            raw_total = payload.get("total_count")
            if not resp_gen or not isinstance(raw_total, int) or isinstance(raw_total, bool) or raw_total < 0:
                raise TransientOperationError("ERPNext source missing snapshot generation or total_count")
            if generation is None:
                generation = resp_gen
                expected_total = raw_total
                site_fqdn = resp_site
                company = resp_company
                authenticated_user = resp_user
                display_name_field = resp_field
            elif resp_gen != generation or raw_total != expected_total:
                raise TransientOperationError("ERPNext source snapshot drifted mid-scan")

            raw_items = payload.get("items")
            if not isinstance(raw_items, list):
                raise TransientOperationError("ERPNext source page items must be a list")

            for entry in raw_items:
                if not isinstance(entry, Mapping):
                    raise PermissionCheckError("ERPNext source item must be an object")
                extra_keys = set(entry.keys()) - _ALLOWED_ITEM_KEYS
                if extra_keys:
                    raise PermissionCheckError(
                        f"ERPNext source returned unpermitted field(s): {', '.join(sorted(extra_keys))}"
                    )
                source_name = str(entry.get("source_name") or "").strip()
                employee_id = str(entry.get("employee_id") or "").strip()
                display_name = str(entry.get("display_name") or "").strip()
                if not source_name or not employee_id or not display_name:
                    raise PermissionCheckError("ERPNext source item is missing required minimized identity/name")
                if source_name in seen_names:
                    raise TransientOperationError("ERPNext source pagination returned duplicate record")
                seen_names.add(source_name)
                from_date = _parse_iso_date(entry.get("from_date"), "from_date")
                to_date = _parse_iso_date(entry.get("to_date"), "to_date")
                half_day = bool(entry.get("half_day"))
                raw_half_date = entry.get("half_day_date")
                half_day_date = _parse_iso_date(raw_half_date, "half_day_date") if raw_half_date is not None else None
                absences.append(
                    SourceAbsence(
                        source_name=source_name,
                        employee_id=employee_id,
                        display_name=display_name,
                        from_date=from_date,
                        to_date=to_date,
                        half_day=half_day,
                        half_day_date=half_day_date,
                    )
                )

            has_more = payload.get("has_more")
            if not isinstance(has_more, bool):
                raise TransientOperationError("ERPNext source missing boolean has_more flag")
            if not has_more:
                if expected_total is None or len(absences) != expected_total:
                    raise TransientOperationError(
                        "ERPNext source completed scan with item count mismatch against total_count"
                    )
                return SourceSnapshot(
                    site_fqdn=site_fqdn,
                    company=company,
                    authenticated_user=authenticated_user,
                    display_name_field=display_name_field,
                    generation=generation,
                    total_count=expected_total,
                    absences=tuple(absences),
                    complete=True,
                )

            next_cursor = payload.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                raise TransientOperationError("ERPNext source indicated has_more without next_cursor")
            if next_cursor in seen_cursors or (after_name is not None and next_cursor <= after_name):
                raise TransientOperationError("ERPNext source pagination cursor did not advance")
            seen_cursors.add(next_cursor)
            after_name = next_cursor

        raise TransientOperationError("ERPNext source scan exceeded maximum bounded page count")

    def verify_source_access(self) -> SourceSnapshot:
        """Prove positive binding and read-only negative-access denial without issuing any ERP write requests."""
        snapshot = self.fetch_approved_absences()

        negative_get_probes: tuple[tuple[str, str, Mapping[str, str] | None], ...] = (
            ("generic Leave Application list", "/api/resource/Leave%20Application", None),
            ("generic Employee list", "/api/resource/Employee", None),
            ("generic Event list", "/api/resource/Event", None),
            ("generic Timesheet list", "/api/resource/Timesheet", None),
            (
                "excluded field query parameter",
                PROJECTION_ENDPOINT_PATH,
                {"company": self._config.accounting_company, "fields": '["description","leave_type"]'},
            ),
            (
                "alternate cmd dispatch override",
                PROJECTION_ENDPOINT_PATH,
                {"cmd": "frappe.client.get_list"},
            ),
            (
                "foreign accounting company",
                PROJECTION_ENDPOINT_PATH,
                {"company": f"{self._config.accounting_company} (Forbidden Probe)"},
            ),
            ("MCP GET endpoint", "/api/v2/mcp", None),
        )

        for label, path, params in negative_get_probes:
            resp = self._get(path, params=params)
            if resp.status_code not in {403, 405}:
                raise PermissionCheckError(
                    f"negative source-access check failed: '{label}' returned HTTP {resp.status_code} instead of 403/405"
                )
        return snapshot
