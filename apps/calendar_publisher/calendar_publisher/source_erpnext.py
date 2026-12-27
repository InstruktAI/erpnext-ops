"""Dedicated read-only ERPNext source client, negative-access verifier, and generation-bound pager."""

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
    CivilSpan,
    EntryDetail,
    EntryMappingConfig,
    EntrySegment,
    PermissionCheckError,
    PublisherConfig,
    SourceAbsence,
    SourceEntry,
    SourceUnavailableError,
    TimedSpan,
    TransientOperationError,
)

PROJECTION_ENDPOINT_PATH = "/api/method/site_blueprint.calendar_source.list_approved_absences"
ENTRIES_ENDPOINT_PATH = "/api/method/site_blueprint.calendar_entries.list_calendar_entries"
_ABSENCE_KEYS = frozenset(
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
_ENTRY_KEYS = frozenset({"entry_key", "segment", "timed", "start", "end", "details", "link_path"})
_MAX_SCAN_PAGES = 200
_LINK_PATH_RE = re.compile(r"^/(?!/)[^\s?#]+$")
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


def _parse_absence(item: Mapping[str, object]) -> SourceAbsence:
    employee_id = str(item.get("employee_id") or "").strip()
    display_name = str(item.get("display_name") or "").strip()
    if not employee_id or not display_name:
        raise PermissionCheckError("ERPNext source item is missing required minimized identity/name")
    raw_half_date = item.get("half_day_date")
    return SourceAbsence(
        source_name=str(item["source_name"]).strip(),
        employee_id=employee_id,
        display_name=display_name,
        from_date=_parse_iso_date(item.get("from_date"), "from_date"),
        to_date=_parse_iso_date(item.get("to_date"), "to_date"),
        half_day=bool(item.get("half_day")),
        half_day_date=_parse_iso_date(raw_half_date, "half_day_date") if raw_half_date is not None else None,
    )


def _parse_entry(item: Mapping[str, object], zone: ZoneInfo) -> SourceEntry:
    raw_details, raw_segment, link_path = item.get("details"), item.get("segment"), item.get("link_path")
    if not isinstance(raw_details, Mapping):
        raise PermissionCheckError("ERPNext source entry details must be an object")
    if link_path is not None and not (isinstance(link_path, str) and _LINK_PATH_RE.match(link_path)):
        raise PermissionCheckError("ERPNext source entry link must be a path on the site")
    try:
        return SourceEntry(
            entry_key=str(item["entry_key"]).strip(),
            segment=EntrySegment(str(raw_segment)) if raw_segment is not None else None,
            span=_parse_span(item, zone),
            details={EntryDetail(str(name)): str(text) for name, text in raw_details.items()},
            link_path=link_path,
        )
    except ValueError as exc:
        raise PermissionCheckError("ERPNext source entry does not follow the agreed contract") from exc


def _parse_span(item: Mapping[str, object], zone: ZoneInfo) -> CivilSpan | TimedSpan:
    """Read inclusive civil days, or clock times as the site's local time."""
    raw_start, raw_end = str(item.get("start")), str(item.get("end"))
    if not item.get("timed"):
        first, last = date.fromisoformat(raw_start), date.fromisoformat(raw_end)
        if last < first:
            raise ValueError("entry ends before it starts")
        return CivilSpan(first, last + timedelta(days=1))
    start, end = datetime.fromisoformat(raw_start), datetime.fromisoformat(raw_end)
    if start.tzinfo is not None or end.tzinfo is not None or end <= start:
        raise ValueError("entry clock times must be local and in order")
    span = TimedSpan(start.replace(tzinfo=zone), end.replace(tzinfo=zone))
    # A start inside the skipped hour of a clock change lands after an end just past it.
    return span if span.start < span.end else TimedSpan(span.start, span.start + (end - start))


def _is_retryable_response(response: object) -> bool:
    return isinstance(response, requests.Response) and response.status_code in _RETRYABLE_STATUS_CODES


class ErpNextSourceClient:
    """Read-only HTTP client for the site_blueprint calendar projection contracts."""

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
                raise SourceUnavailableError("ERPNext source retries exhausted") from exc
        except requests.RequestException as exc:
            raise SourceUnavailableError("ERPNext source unreachable") from exc
        if 300 <= response.status_code < 400:
            raise PermissionCheckError("ERPNext source unexpectedly redirected credential-bearing request")
        return response

    def _scan(
        self,
        path: str,
        params: Mapping[str, str],
        *,
        label: str,
        key: str,
        allowed_keys: frozenset[str],
    ) -> tuple[Mapping[str, object], list[Mapping[str, object]]]:
        """Read every page of one projection; return its first page's header and all items.

        Returning means the scan was complete and consistent. Anything less raises.
        """
        header: Mapping[str, object] | None = None
        items: list[Mapping[str, object]] = []
        seen_keys: set[str] = set()
        cursor: str | None = None

        for _ in range(_MAX_SCAN_PAGES):
            page_params: dict[str, str | int] = {
                **params,
                "company": self._config.accounting_company,
                "page_size": self._config.page_size,
            }
            if header is not None and cursor is not None:
                page_params |= {"after_name": cursor, "expected_generation": str(header["generation"])}
            payload = self._read_page(path, page_params, label=label)
            if header is None:
                header = payload
            elif (payload["generation"], payload["total_count"]) != (header["generation"], header["total_count"]):
                raise TransientOperationError("ERPNext source snapshot drifted mid-scan")

            raw_items = payload.get("items")
            if not isinstance(raw_items, list):
                raise TransientOperationError("ERPNext source page items must be a list")
            for entry in raw_items:
                if not isinstance(entry, Mapping):
                    raise PermissionCheckError("ERPNext source item must be an object")
                extra_keys = set(entry) - allowed_keys
                if extra_keys:
                    raise PermissionCheckError(
                        f"ERPNext source returned unpermitted field(s): {', '.join(sorted(extra_keys))}"
                    )
                item_key = str(entry.get(key) or "").strip()
                if not item_key:
                    raise PermissionCheckError("ERPNext source item is missing its identity")
                if item_key in seen_keys:
                    raise TransientOperationError("ERPNext source pagination returned duplicate record")
                seen_keys.add(item_key)
                items.append(entry)

            has_more = payload.get("has_more")
            if not isinstance(has_more, bool):
                raise TransientOperationError("ERPNext source missing boolean has_more flag")
            if not has_more:
                if len(items) != header["total_count"]:
                    raise TransientOperationError(
                        "ERPNext source completed scan with item count mismatch against total_count"
                    )
                return header, items

            next_cursor = payload.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                raise TransientOperationError("ERPNext source indicated has_more without next_cursor")
            if cursor is not None and next_cursor <= cursor:
                raise TransientOperationError("ERPNext source pagination cursor did not advance")
            cursor = next_cursor

        raise TransientOperationError("ERPNext source scan exceeded maximum bounded page count")

    def _read_page(self, path: str, params: Mapping[str, str | int], *, label: str) -> Mapping[str, object]:
        """Read one page and prove that the bound site, company and identity answered it."""
        response = self._get(path, params=params)
        if response.status_code == 401:
            raise AuthorizationError("ERPNext source rejected integration credentials (401)")
        if response.status_code == 403:
            raise PermissionCheckError(f"ERPNext source denied {label} (403)")
        if response.status_code in {409, 417}:
            raise TransientOperationError(f"ERPNext source could not give a consistent snapshot of {label}")
        if response.status_code >= 500 or response.status_code == 429:
            raise SourceUnavailableError(f"ERPNext source transient error ({response.status_code})")
        if response.status_code != 200:
            raise PermissionCheckError(f"ERPNext source returned unexpected HTTP {response.status_code}")

        payload = _extract_payload(response)
        if str(payload.get("contract_version", "")) != SOURCE_CONTRACT_VERSION:
            raise PermissionCheckError("ERPNext source contract_version mismatch")
        if str(payload.get("site_fqdn") or "").strip().lower() != self._config.site_fqdn:
            raise PermissionCheckError("ERPNext source site_fqdn does not match configured site")
        if payload.get("company") != self._config.accounting_company:
            raise PermissionCheckError("ERPNext source company does not match configured accounting company")
        if payload.get("authenticated_user") != self._config.expected_source_user:
            raise PermissionCheckError("ERPNext source authenticated_user does not match dedicated identity")
        total = payload.get("total_count")
        if not payload.get("generation") or not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise TransientOperationError("ERPNext source missing snapshot generation or total_count")
        return payload

    def fetch_approved_absences(self) -> tuple[SourceAbsence, ...]:
        """Fetch a complete, generation-consistent snapshot of submitted approved leaves."""
        header, items = self._scan(
            PROJECTION_ENDPOINT_PATH,
            {},
            label="the approved-absence projection",
            key="source_name",
            allowed_keys=_ABSENCE_KEYS,
        )
        if header.get("display_name_field") != self._config.expected_display_name_field:
            raise PermissionCheckError("ERPNext source display_name_field does not match approved policy")
        return tuple(_parse_absence(item) for item in items)

    def fetch_entries(self, mapping: EntryMappingConfig) -> tuple[SourceEntry, ...]:
        """Fetch a complete snapshot of a mapping's source, once its grant admits the mapping's audience."""
        header, items = self._scan(
            ENTRIES_ENDPOINT_PATH,
            {"source": mapping.source},
            label=f"calendar source '{mapping.source}'",
            key="entry_key",
            allowed_keys=_ENTRY_KEYS,
        )
        if header.get("source") != mapping.source or header.get("kind") != mapping.kind.value:
            raise PermissionCheckError("ERPNext source grant is for another kind of record")
        granted = header.get("reader_groups")
        if not isinstance(granted, list) or not set(mapping.destination.expected_reader_groups) <= set(granted):
            raise PermissionCheckError("ERPNext source grant does not authorise every reader group of the calendar")
        try:
            zone = ZoneInfo(str(header.get("time_zone")))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise PermissionCheckError("ERPNext source did not name a valid site timezone") from exc
        return tuple(_parse_entry(item, zone) for item in items)

    def verify_negative_access(self) -> None:
        """Prove read-only negative-access denial without issuing any ERP write requests."""
        foreign_company = {"company": f"{self._config.accounting_company} (Forbidden Probe)"}
        negative_get_probes: tuple[tuple[str, str, Mapping[str, str] | None], ...] = (
            ("generic Leave Application list", "/api/resource/Leave%20Application", None),
            ("generic Employee list", "/api/resource/Employee", None),
            ("generic Event list", "/api/resource/Event", None),
            ("generic Timesheet list", "/api/resource/Timesheet", None),
            ("generic ToDo list", "/api/resource/ToDo", None),
            ("generic Sales Invoice list", "/api/resource/Sales%20Invoice", None),
            ("generic Purchase Invoice list", "/api/resource/Purchase%20Invoice", None),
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
            ("foreign accounting company", PROJECTION_ENDPOINT_PATH, foreign_company),
            ("foreign accounting company entries", ENTRIES_ENDPOINT_PATH, foreign_company),
            ("calendar source without a grant", ENTRIES_ENDPOINT_PATH, {"source": "(Forbidden Probe)"}),
            ("MCP GET endpoint", "/api/v2/mcp", None),
        )

        for label, path, params in negative_get_probes:
            resp = self._get(path, params=params)
            if resp.status_code not in {403, 405}:
                raise PermissionCheckError(
                    f"negative source-access check failed: '{label}' returned HTTP {resp.status_code} instead of 403/405"
                )
