"""Narrow GET-only approved-absence source projection and auth confinement for site_blueprint."""

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, NoReturn, TypeVar
from urllib.parse import urlsplit

import frappe

_F = TypeVar("_F", bound=Callable[..., object])

CONTRACT_VERSION = "1"
CALENDAR_PUBLISHER_ROLE = "Calendar Publisher Read"
PROJECTION_METHOD = "site_blueprint.calendar_source.list_approved_absences"
PROJECTION_PATH = f"/api/method/{PROJECTION_METHOD}"
ALLOWED_QUERY_PARAMS = frozenset({"company", "after_name", "page_size", "expected_generation"})
FORBIDDEN_PUBLISHER_ROLES = frozenset({"System Manager", "Desk User", "Administrator"})
APPROVED_DISPLAY_NAME_FIELDS = frozenset(
    {
        "first_name",
        "preferred_name",
        "nickname",
        "calendar_display_name",
    }
)
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 200
_GENERATION_HEX = re.compile(r"^[0-9a-f]{64}$")


if TYPE_CHECKING:

    def _whitelist(*, methods: list[str] | None = None) -> Callable[[_F], _F]: ...

else:
    _whitelist = frappe.whitelist


def _throw(message: str, exc_type: object) -> NoReturn:
    frappe.throw(frappe._(message), exc_type)
    raise AssertionError(message)  # pragma: no cover — frappe.throw always raises


def _get_current_user() -> str:
    session = getattr(frappe, "session", None)
    user = getattr(session, "user", None)
    return user if isinstance(user, str) else ""


def _get_user_roles(user: str) -> set[str]:
    roles: object = frappe.get_roles(user)
    if not isinstance(roles, (list, set, tuple)):
        return set()
    return {str(role) for role in roles}


def _get_active_request() -> object | None:
    local = getattr(frappe, "local", None)
    return getattr(local, "request", None)


def _get_form_dict() -> Mapping[str, object] | None:
    local = getattr(frappe, "local", None)
    form_dict = getattr(local, "form_dict", None)
    return form_dict if isinstance(form_dict, Mapping) else None


def _normalize_fqdn(raw: str) -> str:
    cleaned = raw.strip()
    if "://" in cleaned:
        parsed = urlsplit(cleaned)
        return (parsed.hostname or "").lower()
    return cleaned.split(":", 1)[0].strip().rstrip("/").lower()


def _resolve_site_fqdn() -> str:
    conf = getattr(frappe, "conf", None)
    if isinstance(conf, Mapping):
        host_name = conf.get("host_name")
        if isinstance(host_name, str) and host_name.strip():
            return _normalize_fqdn(host_name)
    local = getattr(frappe, "local", None)
    site = getattr(local, "site", None)
    if isinstance(site, str) and site.strip():
        return _normalize_fqdn(site)
    return ""


def _has_binding(user: str) -> bool:
    """Return True if `user` has an explicit site-side calendar_publisher_bindings entry."""
    conf = getattr(frappe, "conf", None)
    bindings = conf.get("calendar_publisher_bindings") if isinstance(conf, Mapping) else None
    return isinstance(bindings, Mapping) and isinstance(bindings.get(user), Mapping)


def _read_binding(user: str) -> tuple[str, str, str]:
    """Return validated (company, site_fqdn, display_name_field) for the integration user."""
    conf = getattr(frappe, "conf", None)
    bindings = conf.get("calendar_publisher_bindings") if isinstance(conf, Mapping) else None
    if not isinstance(bindings, Mapping):
        _throw("Calendar publisher binding is not configured for this site", frappe.PermissionError)
    entry = bindings.get(user)
    if not isinstance(entry, Mapping):
        _throw("Calendar publisher identity is not bound to an accounting company", frappe.PermissionError)
    company = entry.get("company")
    configured_site = entry.get("site_fqdn")
    display_field = entry.get("display_name_field")
    if not isinstance(company, str) or not company.strip():
        _throw("Bound accounting company is missing", frappe.PermissionError)
    if not isinstance(configured_site, str) or not configured_site.strip():
        _throw("Bound site FQDN is missing", frappe.PermissionError)
    if not isinstance(display_field, str) or display_field not in APPROVED_DISPLAY_NAME_FIELDS:
        _throw("Approved display-name field policy is missing or not in the allowlist", frappe.PermissionError)

    canonical_site = _resolve_site_fqdn()
    expected_site = _normalize_fqdn(configured_site)
    if not canonical_site or canonical_site != expected_site:
        _throw("Canonical site identity does not match binding", frappe.PermissionError)
    return company.strip(), canonical_site, display_field


def _check_mapping_keys(
    params: Mapping[str, object],
    *,
    source_label: str,
    allow_routed_cmd: bool = False,
) -> None:
    if "cmd" in params and (not allow_routed_cmd or str(params.get("cmd") or "") != PROJECTION_METHOD):
        _throw(
            f"Alternate cmd dispatch in {source_label} is forbidden for calendar publisher",
            frappe.PermissionError,
        )
    allowed = ALLOWED_QUERY_PARAMS | ({"cmd"} if allow_routed_cmd else set())
    unknown = set(params.keys()) - allowed
    if unknown:
        _throw(
            f"Unexpected parameters in {source_label} are forbidden for calendar publisher",
            frappe.PermissionError,
        )


def _enforce_request_confinement(request: object | None, *, allow_routed_cmd: bool = False) -> None:
    """Enforce GET-only path, empty body, no client cmd override, and allowlisted params.

    During auth_hooks (allow_routed_cmd=False), form_dict holds only client-supplied inputs and
    must contain no `cmd`. Inside the whitelisted endpoint (allow_routed_cmd=True), Frappe's
    RPC dispatcher has set `form_dict['cmd'] = PROJECTION_METHOD`; client query `cmd` remains
    forbidden while that exact framework-routed `cmd` is permitted in `form_dict`.
    """
    if request is None:
        _throw("Direct HTTP request context is required", frappe.PermissionError)
    method = str(getattr(request, "method", "")).upper()
    path = str(getattr(request, "path", ""))
    args = getattr(request, "args", None)
    form = getattr(request, "form", None)
    raw_data = getattr(request, "data", b"")

    if method != "GET":
        _throw("Calendar publisher integration identity is restricted to GET requests", frappe.PermissionError)
    if path != PROJECTION_PATH:
        _throw(
            "Calendar publisher integration identity may only call the approved-absence projection endpoint",
            frappe.PermissionError,
        )
    if isinstance(form, Mapping) and len(form) > 0:
        _throw("Form parameters are forbidden for calendar publisher requests", frappe.PermissionError)
    if isinstance(raw_data, (bytes, bytearray)) and len(raw_data) > 0:
        _throw("Request bodies are forbidden for calendar publisher GET requests", frappe.PermissionError)
    if isinstance(raw_data, str) and raw_data.strip():
        _throw("Request bodies are forbidden for calendar publisher GET requests", frappe.PermissionError)
    if isinstance(args, Mapping):
        _check_mapping_keys(args, source_label="query", allow_routed_cmd=False)
    form_dict = _get_form_dict()
    if form_dict is not None:
        _check_mapping_keys(form_dict, source_label="form_dict", allow_routed_cmd=allow_routed_cmd)


def restrict_calendar_publisher_request() -> None:
    """Frappe auth_hooks entry confining dedicated calendar-publisher users to the single projection endpoint."""
    user = _get_current_user()
    if not user or user in {"Guest", "Administrator"}:
        return
    roles = _get_user_roles(user)
    is_bound = _has_binding(user)
    if CALENDAR_PUBLISHER_ROLE not in roles and not is_bound:
        return
    # Preserve unbound System Manager logins (for example, a site's dedicated system administrator
    # that received every enabled role before excluding integration-only roles); bound publisher
    # identities and unbound non-admin holders remain strictly confined.
    if not is_bound and "System Manager" in roles:
        return
    if roles & FORBIDDEN_PUBLISHER_ROLES:
        _throw("Calendar publisher identity must not hold Desk or administrative roles", frappe.PermissionError)
    _enforce_request_confinement(_get_active_request())


def _parse_page_size(raw: object) -> int:
    if raw is None or raw == "":
        return DEFAULT_PAGE_SIZE
    try:
        parsed = int(str(raw))
    except ValueError:
        _throw("Invalid page_size parameter", frappe.ValidationError)
    if parsed < 1 or parsed > MAX_PAGE_SIZE:
        _throw("page_size must be between 1 and 200", frappe.ValidationError)
    return parsed


def _as_iso_date(value: object, field_label: str) -> str:
    if value is None:
        _throw(f"Missing required {field_label}", frappe.ValidationError)
    text = str(value).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        _throw(f"Invalid date format for {field_label}", frappe.ValidationError)
    return text


def _compute_generation(items: list[dict[str, object]]) -> str:
    canonical = json.dumps(items, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@_whitelist(methods=["GET"])
def list_approved_absences(
    company: str | None = None,
    after_name: str | None = None,
    page_size: int | str | None = None,
    expected_generation: str | None = None,
) -> dict[str, object]:
    """Return a minimized, generation-bound keyset page of submitted approved leave applications."""
    user = _get_current_user()
    if not user or user in {"Guest", "Administrator"}:
        _throw("Dedicated calendar publisher identity is required", frappe.PermissionError)
    roles = _get_user_roles(user)
    if CALENDAR_PUBLISHER_ROLE not in roles or (roles & FORBIDDEN_PUBLISHER_ROLES):
        _throw("Caller does not hold an exclusively scoped calendar publisher identity", frappe.PermissionError)
    _enforce_request_confinement(_get_active_request(), allow_routed_cmd=True)

    bound_company, site_fqdn, display_name_field = _read_binding(user)
    if company is not None and company.strip() != bound_company:
        _throw("Requested accounting company does not match bound company", frappe.PermissionError)

    limit = _parse_page_size(page_size)
    if expected_generation is not None and not _GENERATION_HEX.match(expected_generation):
        _throw("Invalid expected_generation digest", frappe.ValidationError)
    if after_name is not None and not after_name.strip():
        _throw("Invalid after_name cursor", frappe.ValidationError)

    raw_leaves: object = frappe.get_all(
        "Leave Application",
        filters={"docstatus": 1, "status": "Approved", "company": bound_company},
        fields=["name", "employee", "from_date", "to_date", "half_day", "half_day_date"],
        order_by="name asc",
        limit_page_length=0,
    )
    if not isinstance(raw_leaves, list):
        _throw("Unexpected leave query result", frappe.ValidationError)

    employee_ids = sorted(
        {str(row["employee"]).strip() for row in raw_leaves if isinstance(row, Mapping) and row.get("employee")}
    )
    employees_by_id: dict[str, Mapping[str, object]] = {}
    if employee_ids:
        raw_employees: object = frappe.get_all(
            "Employee",
            filters={"name": ["in", employee_ids]},
            fields=["name", "company", display_name_field],
            order_by="name asc",
            limit_page_length=0,
        )
        if not isinstance(raw_employees, list):
            _throw("Unexpected employee query result", frappe.ValidationError)
        for emp in raw_employees:
            if isinstance(emp, Mapping) and emp.get("name"):
                employees_by_id[str(emp["name"])] = emp

    projected: list[dict[str, object]] = []
    for row in raw_leaves:
        if not isinstance(row, Mapping):
            _throw("Malformed leave record", frappe.ValidationError)
        source_name = str(row.get("name") or "").strip()
        employee_id = str(row.get("employee") or "").strip()
        if not source_name or not employee_id:
            _throw("Approved leave record lacks required identity", frappe.ValidationError)
        employee_record = employees_by_id.get(employee_id)
        if employee_record is None or str(employee_record.get("company") or "").strip() != bound_company:
            _throw(
                "Approved leave employee is missing or outside bound accounting company",
                frappe.ValidationError,
            )
        display_name = str(employee_record.get(display_name_field) or "").strip()
        if not display_name:
            _throw("Approved employee display name is missing", frappe.ValidationError)
        from_date = _as_iso_date(row.get("from_date"), "from_date")
        to_date = _as_iso_date(row.get("to_date"), "to_date")
        half_day = bool(row.get("half_day"))
        raw_half_date = row.get("half_day_date")
        half_day_date = _as_iso_date(raw_half_date, "half_day_date") if half_day else None
        projected.append(
            {
                "source_name": source_name,
                "employee_id": employee_id,
                "display_name": display_name,
                "from_date": from_date,
                "to_date": to_date,
                "half_day": half_day,
                "half_day_date": half_day_date,
            }
        )

    projected.sort(key=lambda item: str(item["source_name"]))
    generation = _compute_generation(projected)
    if expected_generation is not None and generation != expected_generation:
        _throw("generation_mismatch", frappe.ValidationError)

    cursor = after_name.strip() if after_name is not None else None
    remaining = [item for item in projected if cursor is None or str(item["source_name"]) > cursor]
    page_items = remaining[:limit]
    has_more = len(remaining) > limit
    next_cursor = str(page_items[-1]["source_name"]) if has_more and page_items else None
    return {
        "contract_version": CONTRACT_VERSION,
        "site_fqdn": site_fqdn,
        "company": bound_company,
        "authenticated_user": user,
        "display_name_field": display_name_field,
        "generation": generation,
        "total_count": len(projected),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "items": page_items,
    }
