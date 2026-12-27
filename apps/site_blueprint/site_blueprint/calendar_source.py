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
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 200
_SAFE_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_FORBIDDEN_DISPLAY_FIELDS = frozenset(
    {
        "personal_email",
        "company_email",
        "prefered_email",
        "cell_number",
        "emergency_phone_number",
        "bank_ac_no",
        "iban",
        "salary_mode",
        "ctc",
        "passport_number",
        "date_of_birth",
        "health_details",
        "user_id",
        "description",
        "reason",
        "leave_type",
    }
)
_GENERATION_HEX = re.compile(r"^[0-9a-f]{64}$")


if TYPE_CHECKING:

    def _whitelist(*, methods: list[str] | None = None) -> Callable[[_F], _F]: ...

else:
    _whitelist = frappe.whitelist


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
    if (
        not isinstance(display_field, str)
        or not _SAFE_FIELD_NAME.match(display_field)
        or display_field in _FORBIDDEN_DISPLAY_FIELDS
    ):
        _throw("Approved display-name field policy is missing or forbidden", frappe.PermissionError)

    canonical_site = _resolve_site_fqdn()
    expected_site = _normalize_fqdn(configured_site)
    if not canonical_site or canonical_site != expected_site:
        _throw("Canonical site identity does not match binding", frappe.PermissionError)
    return company.strip(), canonical_site, display_field


def _enforce_request_confinement(request: object | None) -> None:
    """Enforce GET-only path, no cmd override, and strict query-parameter allowlist."""
    if request is None:
        frappe.throw(frappe._("Direct HTTP request context is required"), frappe.PermissionError)
    method = str(getattr(request, "method", "")).upper()
    path = str(getattr(request, "path", ""))
    args = getattr(request, "args", None)
    form = getattr(request, "form", None)
    if method != "GET":
        frappe.throw(
            frappe._("Calendar publisher integration identity is restricted to GET requests"),
            frappe.PermissionError,
        )
    if path != PROJECTION_PATH:
        frappe.throw(
            frappe._("Calendar publisher integration identity may only call the approved-absence projection endpoint"),
            frappe.PermissionError,
        )
    if isinstance(form, Mapping) and len(form) > 0:
        frappe.throw(
            frappe._("Form parameters are forbidden for calendar publisher requests"),
            frappe.PermissionError,
        )
    if isinstance(args, Mapping):
        if "cmd" in args:
            frappe.throw(
                frappe._("Alternate cmd dispatch is forbidden for calendar publisher requests"),
                frappe.PermissionError,
            )
        unknown = set(args.keys()) - ALLOWED_QUERY_PARAMS
        if unknown:
            frappe.throw(
                frappe._("Unexpected query parameters are forbidden for calendar publisher requests"),
                frappe.PermissionError,
            )


def restrict_calendar_publisher_request() -> None:
    """Frappe auth_hooks entry confining dedicated calendar-publisher users to the single projection endpoint."""
    user = _get_current_user()
    if not user or user in {"Guest", "Administrator"}:
        return
    roles = _get_user_roles(user)
    if CALENDAR_PUBLISHER_ROLE not in roles:
        return
    if roles & FORBIDDEN_PUBLISHER_ROLES:
        frappe.throw(
            frappe._("Calendar publisher identity must not hold Desk or administrative roles"),
            frappe.PermissionError,
        )
    _enforce_request_confinement(_get_active_request())


def _throw(message: str, exc_type: object) -> NoReturn:
    frappe.throw(frappe._(message), exc_type)
    raise AssertionError(message)  # pragma: no cover — frappe.throw always raises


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
        frappe.throw(frappe._(f"Missing required {field_label}"), frappe.ValidationError)
    text = str(value).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        frappe.throw(frappe._(f"Invalid date format for {field_label}"), frappe.ValidationError)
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
        frappe.throw(frappe._("Dedicated calendar publisher identity is required"), frappe.PermissionError)
    roles = _get_user_roles(user)
    if CALENDAR_PUBLISHER_ROLE not in roles or (roles & FORBIDDEN_PUBLISHER_ROLES):
        frappe.throw(
            frappe._("Caller does not hold an exclusively scoped calendar publisher identity"),
            frappe.PermissionError,
        )
    _enforce_request_confinement(_get_active_request())

    bound_company, site_fqdn, display_name_field = _read_binding(user)
    if company is not None and company.strip() != bound_company:
        frappe.throw(
            frappe._("Requested accounting company does not match bound company"),
            frappe.PermissionError,
        )

    limit = _parse_page_size(page_size)
    if expected_generation is not None and not _GENERATION_HEX.match(expected_generation):
        frappe.throw(frappe._("Invalid expected_generation digest"), frappe.ValidationError)
    if after_name is not None and not after_name.strip():
        frappe.throw(frappe._("Invalid after_name cursor"), frappe.ValidationError)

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
            frappe.throw(
                frappe._("Approved employee display name is missing"),
                frappe.ValidationError,
            )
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
        frappe.throw(frappe._("generation_mismatch"), frappe.ValidationError)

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
        "generation": generation,
        "total_count": len(projected),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "items": page_items,
    }
