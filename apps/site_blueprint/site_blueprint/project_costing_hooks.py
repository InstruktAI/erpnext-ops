"""Guard that keeps a project's costs, margins, and billing behind the Project fields that hold them."""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

import frappe

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

_PROJECT_COSTING_FIELDS: tuple[str, ...] = (
    "estimated_costing",
    "gross_margin",
    "total_billed_amount",
    "total_costing_amount",
    "total_sales_amount",
)

if TYPE_CHECKING:

    def _whitelist(methods: list[str] | None = None) -> Callable[[_F], _F]: ...

    def _upstream_get_project_costing(project: str) -> object: ...

    def _upstream_get_cost_center_name(project: str) -> object: ...

else:
    _whitelist = frappe.whitelist


@_whitelist(methods=["GET"])
def get_project_costing(project: str) -> object:
    """Refuse the Costing tab's totals, which upstream shows to whoever may read the Project."""
    if not all(has_field_read("Project", fieldname) for fieldname in _PROJECT_COSTING_FIELDS):
        frappe.throw(
            frappe._("You do not have permission to read project costs"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_project_costing
    else:
        from erpnext.projects.doctype.project.costing.project_costing import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_project_costing as upstream,
        )
    return upstream(project)


@_whitelist()
def get_cost_center_name(project: str) -> object:
    """Refuse Project cost-center lookup when caller lacks read permission on Project.cost_center; import upstream locally."""
    if not has_field_read("Project", "cost_center"):
        frappe.throw(
            frappe._("You do not have permission to read project cost center"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_cost_center_name
    else:
        from erpnext.projects.doctype.project.project import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_cost_center_name as upstream,
        )
    return upstream(project)
