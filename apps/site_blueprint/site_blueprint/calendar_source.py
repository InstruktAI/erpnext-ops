"""GET-only calendar source confinement, binding, paging, and the approved-absence projection."""

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, TypeVar
from urllib.parse import urlsplit

import frappe

_F = TypeVar("_F", bound=Callable[..., object])

CONTRACT_VERSION = "1"
CALENDAR_PUBLISHER_ROLE = "Calendar Publisher Read"
PROJECTION_METHOD = "site_blueprint.calendar_source.list_approved_absences"
ENTRIES_METHOD = "site_blueprint.calendar_entries.list_calendar_entries"
_PAGING_PARAMS = frozenset({"company", "after_name", "page_size", "expected_generation"})
ALLOWED_PARAMS_BY_METHOD: Mapping[str, frozenset[str]] = {
    PROJECTION_METHOD: _PAGING_PARAMS,
    ENTRIES_METHOD: _PAGING_PARAMS | {"source"},
}
_METHOD_PATH_PREFIX = "/api/method/"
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

    def whitelist(*, methods: list[str] | None = None) -> Callable[[_F], _F]: ...

else:
    whitelist = frappe.whitelist


@dataclass(frozen=True)
class PublisherBinding:
    """Validated site-side binding of one calendar-publisher identity."""

    user: str
    company: str
    site_fqdn: str
    display_name_field: str
    absences_permitted: bool
    sources: Mapping[str, object]


def deny(message: str) -> NoReturn:
    """Refuse the request because the caller is not authorised for it."""
    _throw(message, frappe.PermissionError)


def reject(message: str) -> NoReturn:
    """Refuse the request because its input or the stored records are not usable."""
    _throw(message, frappe.ValidationError)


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


def _read_binding(user: str) -> PublisherBinding:
    """Return the validated site-side binding for the integration user."""
    conf = getattr(frappe, "conf", None)
    bindings = conf.get("calendar_publisher_bindings") if isinstance(conf, Mapping) else None
    if not isinstance(bindings, Mapping):
        deny("Calendar publisher binding is not configured for this site")
    entry = bindings.get(user)
    if not isinstance(entry, Mapping):
        deny("Calendar publisher identity is not bound to an accounting company")
    company = entry.get("company")
    configured_site = entry.get("site_fqdn")
    display_field = entry.get("display_name_field")
    absences_permitted = entry.get("absences", True)
    sources = entry.get("sources", {})
    if not isinstance(company, str) or not company.strip():
        deny("Bound accounting company is missing")
    if not isinstance(configured_site, str) or not configured_site.strip():
        deny("Bound site FQDN is missing")
    if not isinstance(display_field, str) or display_field not in APPROVED_DISPLAY_NAME_FIELDS:
        deny("Approved display-name field policy is missing or not in the allowlist")
    if not isinstance(absences_permitted, bool):
        deny("Absence permission in the binding must be true or false")
    if not isinstance(sources, Mapping):
        deny("Calendar source grants in the binding must be an object")

    canonical_site = _resolve_site_fqdn()
    expected_site = _normalize_fqdn(configured_site)
    if not canonical_site or canonical_site != expected_site:
        deny("Canonical site identity does not match binding")
    return PublisherBinding(
        user=user,
        company=company.strip(),
        site_fqdn=canonical_site,
        display_name_field=display_field,
        absences_permitted=absences_permitted,
        sources=sources,
    )


def _check_mapping_keys(
    params: Mapping[str, object],
    *,
    method: str,
    source_label: str,
    allow_routed_cmd: bool = False,
) -> None:
    if "cmd" in params and (not allow_routed_cmd or str(params.get("cmd") or "") != method):
        deny(f"Alternate cmd dispatch in {source_label} is forbidden for calendar publisher")
    allowed = ALLOWED_PARAMS_BY_METHOD[method] | ({"cmd"} if allow_routed_cmd else set())
    if set(params.keys()) - allowed:
        deny(f"Unexpected parameters in {source_label} are forbidden for calendar publisher")


def _enforce_request_confinement(request: object | None, *, routed_method: str | None = None) -> None:
    """Enforce GET-only projection paths, empty body, no client cmd override, and allowlisted params.

    During auth_hooks (routed_method=None), form_dict holds only client-supplied inputs and must
    contain no `cmd`. Inside a whitelisted endpoint, `routed_method` names that endpoint: Frappe's
    RPC dispatcher has set `form_dict['cmd']` to it; client query `cmd` remains forbidden while
    that exact framework-routed `cmd` is permitted in `form_dict`.
    """
    if request is None:
        deny("Direct HTTP request context is required")
    path = str(getattr(request, "path", ""))
    args = getattr(request, "args", None)
    form = getattr(request, "form", None)
    raw_data = getattr(request, "data", b"")

    if str(getattr(request, "method", "")).upper() != "GET":
        deny("Calendar publisher integration identity is restricted to GET requests")
    method = path.removeprefix(_METHOD_PATH_PREFIX)
    if (
        not path.startswith(_METHOD_PATH_PREFIX)
        or method not in ALLOWED_PARAMS_BY_METHOD
        or (routed_method is not None and method != routed_method)
    ):
        deny("Calendar publisher integration identity may only call the calendar projection endpoints")
    if isinstance(form, Mapping) and len(form) > 0:
        deny("Form parameters are forbidden for calendar publisher requests")
    if isinstance(raw_data, (bytes, bytearray)) and len(raw_data) > 0:
        deny("Request bodies are forbidden for calendar publisher GET requests")
    if isinstance(raw_data, str) and raw_data.strip():
        deny("Request bodies are forbidden for calendar publisher GET requests")
    if isinstance(args, Mapping):
        _check_mapping_keys(args, method=method, source_label="query")
    form_dict = _get_form_dict()
    if form_dict is not None:
        _check_mapping_keys(
            form_dict,
            method=method,
            source_label="form_dict",
            allow_routed_cmd=routed_method is not None,
        )


def authorize_projection_caller(method: str, *, company: str | None) -> PublisherBinding:
    """Admit only a bound, exclusively scoped publisher identity calling `method` for its own company."""
    user = _get_current_user()
    if not user or user in {"Guest", "Administrator"}:
        deny("Dedicated calendar publisher identity is required")
    roles = _get_user_roles(user)
    if CALENDAR_PUBLISHER_ROLE not in roles or (roles & FORBIDDEN_PUBLISHER_ROLES):
        deny("Caller does not hold an exclusively scoped calendar publisher identity")
    _enforce_request_confinement(_get_active_request(), routed_method=method)
    binding = _read_binding(user)
    if company is not None and company.strip() != binding.company:
        deny("Requested accounting company does not match bound company")
    return binding


def restrict_calendar_publisher_request() -> None:
    """Frappe auth_hooks entry confining dedicated calendar-publisher users to the projection endpoints."""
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
        deny("Calendar publisher identity must not hold Desk or administrative roles")
    _enforce_request_confinement(_get_active_request())


def _parse_page_size(raw: object) -> int:
    if raw is None or raw == "":
        return DEFAULT_PAGE_SIZE
    try:
        parsed = int(str(raw))
    except ValueError:
        reject("Invalid page_size parameter")
    if parsed < 1 or parsed > MAX_PAGE_SIZE:
        reject("page_size must be between 1 and 200")
    return parsed


def _as_iso_date(value: object, field_label: str) -> str:
    if value is None:
        reject(f"Missing required {field_label}")
    text = str(value).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        reject(f"Invalid date format for {field_label}")
    return text


def _compute_generation(payload: object) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def paginate_projection(
    projected: list[dict[str, object]],
    *,
    key: str,
    policy: Mapping[str, object] | None = None,
    after_name: str | None,
    page_size: int | str | None,
    expected_generation: str | None,
) -> dict[str, object]:
    """Return one keyset page of the ordered set, bound to a digest of that whole set and its policy."""
    limit = _parse_page_size(page_size)
    if expected_generation is not None and not _GENERATION_HEX.match(expected_generation):
        reject("Invalid expected_generation digest")
    if after_name is not None and not after_name.strip():
        reject("Invalid after_name cursor")

    projected.sort(key=lambda item: str(item[key]))
    generation = _compute_generation(projected if policy is None else {"items": projected, "policy": policy})
    if expected_generation is not None and generation != expected_generation:
        reject("generation_mismatch")

    cursor = after_name.strip() if after_name is not None else None
    remaining = [item for item in projected if cursor is None or str(item[key]) > cursor]
    page_items = remaining[:limit]
    has_more = len(remaining) > limit
    return {
        "generation": generation,
        "total_count": len(projected),
        "has_more": has_more,
        "next_cursor": str(page_items[-1][key]) if has_more and page_items else None,
        "items": page_items,
    }


@whitelist(methods=["GET"])
def list_approved_absences(
    company: str | None = None,
    after_name: str | None = None,
    page_size: int | str | None = None,
    expected_generation: str | None = None,
) -> dict[str, object]:
    """Return a minimized, generation-bound keyset page of submitted approved leave applications."""
    binding = authorize_projection_caller(PROJECTION_METHOD, company=company)
    if not binding.absences_permitted:
        deny("Approved absences are not granted to this calendar publisher identity")
    bound_company = binding.company
    display_name_field = binding.display_name_field

    raw_leaves: object = frappe.get_all(
        "Leave Application",
        filters={"docstatus": 1, "status": "Approved", "company": bound_company},
        fields=["name", "employee", "from_date", "to_date", "half_day", "half_day_date"],
        order_by="name asc",
        limit_page_length=0,
    )
    if not isinstance(raw_leaves, list):
        reject("Unexpected leave query result")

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
            reject("Unexpected employee query result")
        for emp in raw_employees:
            if isinstance(emp, Mapping) and emp.get("name"):
                employees_by_id[str(emp["name"])] = emp

    projected: list[dict[str, object]] = []
    for row in raw_leaves:
        if not isinstance(row, Mapping):
            reject("Malformed leave record")
        source_name = str(row.get("name") or "").strip()
        employee_id = str(row.get("employee") or "").strip()
        if not source_name or not employee_id:
            reject("Approved leave record lacks required identity")
        employee_record = employees_by_id.get(employee_id)
        if employee_record is None or str(employee_record.get("company") or "").strip() != bound_company:
            reject("Approved leave employee is missing or outside bound accounting company")
        display_name = str(employee_record.get(display_name_field) or "").strip()
        if not display_name:
            reject("Approved employee display name is missing")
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

    return {
        "contract_version": CONTRACT_VERSION,
        "site_fqdn": binding.site_fqdn,
        "company": bound_company,
        "authenticated_user": binding.user,
        "display_name_field": display_name_field,
        **paginate_projection(
            projected,
            key="source_name",
            after_name=after_name,
            page_size=page_size,
            expected_generation=expected_generation,
        ),
    }
