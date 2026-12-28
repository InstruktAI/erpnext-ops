"""Whitelisted permlevel-protected timesheet rate, billing, and employee contact guards for site_blueprint."""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

import frappe

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

if TYPE_CHECKING:

    def _whitelist() -> Callable[[_F], _F]: ...

    def _upstream_get_activity_cost(
        employee: str | None = None,
        activity_type: str | None = None,
        currency: str | None = None,
        transaction_date: str | None = None,
    ) -> object: ...

    def _upstream_get_timesheet_detail_rate(
        timelog: str,
        currency: str,
    ) -> object: ...

    def _upstream_get_projectwise_timesheet_data(
        project: str | None = None,
        parent: str | None = None,
        from_time: object = None,
        to_time: object = None,
        customer: str | None = None,
    ) -> object: ...

    def _upstream_get_timesheet_data(
        name: str,
        project: str | None = None,
    ) -> object: ...

    def _upstream_get_contact_details(employee: str) -> object: ...

else:
    _whitelist = frappe.whitelist


def _can_read_timesheet_rates() -> bool:
    """Return True when the current login holds read permission on Activity Type or Timesheet Detail rates."""
    return (has_field_read("Activity Type", "billing_rate") and has_field_read("Activity Type", "costing_rate")) or (
        has_field_read("Timesheet Detail", "billing_rate", parenttype="Timesheet")
        and has_field_read("Timesheet Detail", "costing_rate", parenttype="Timesheet")
    )


def _require_timesheet_billing_data_read() -> None:
    """Refuse timesheet billing queries when the caller lacks Timesheet Detail billing read permission."""
    if not (
        has_field_read("Timesheet Detail", "billing_amount", parenttype="Timesheet")
        and has_field_read("Timesheet Detail", "billing_hours", parenttype="Timesheet")
    ):
        frappe.throw(
            frappe._("You do not have permission to read timesheet billing data"),
            frappe.PermissionError,
        )


@_whitelist()
def get_activity_cost(
    employee: str | None = None,
    activity_type: str | None = None,
    currency: str | None = None,
    transaction_date: str | None = None,
) -> object:
    """Preserve Desk Timesheet hour logging while returning zeroed rates for callers without rate read."""
    if TYPE_CHECKING:
        upstream = _upstream_get_activity_cost
    else:
        from erpnext.projects.doctype.timesheet.timesheet import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_activity_cost as upstream,
        )
    if not _can_read_timesheet_rates():
        # Desk timesheet.js calls get_activity_cost on employee and activity_type changes;
        # zeroing avoids 403 modals during ordinary hour logging, and currency=None suppresses
        # exchange-rate lookups so missing Currency Exchange records cannot act as an oracle.
        upstream(employee=employee, activity_type=activity_type, currency=None)
        return {"billing_rate": 0.0, "costing_rate": 0.0}
    return upstream(
        employee=employee,
        activity_type=activity_type,
        currency=currency,
        transaction_date=transaction_date,
    )


@_whitelist()
def get_timesheet_detail_rate(timelog: str, currency: str) -> object:
    """Refuse direct time-log billing amount lookups for callers without Timesheet Detail billing_amount read."""
    if not has_field_read("Timesheet Detail", "billing_amount", parenttype="Timesheet"):
        frappe.throw(
            frappe._("You do not have permission to read timesheet billing rates"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_timesheet_detail_rate
    else:
        from erpnext.projects.doctype.timesheet.timesheet import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_timesheet_detail_rate as upstream,
        )
    return upstream(timelog, currency)


@_whitelist()
def get_projectwise_timesheet_data(
    project: str | None = None,
    parent: str | None = None,
    from_time: object = None,
    to_time: object = None,
    customer: str | None = None,
) -> object:
    """Refuse projectwise timesheet billing queries for callers without Timesheet Detail billing read."""
    _require_timesheet_billing_data_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_projectwise_timesheet_data
    else:
        from erpnext.projects.doctype.timesheet.timesheet import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_projectwise_timesheet_data as upstream,
        )
    return upstream(
        project=project,
        parent=parent,
        from_time=from_time,
        to_time=to_time,
        customer=customer,
    )


@_whitelist()
def get_timesheet_data(name: str, project: str | None = None) -> object:
    """Refuse project-scoped timesheet billing summaries for callers without Timesheet Detail billing read."""
    if project:
        _require_timesheet_billing_data_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_timesheet_data
    else:
        from erpnext.projects.doctype.timesheet.timesheet import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_timesheet_data as upstream,
        )
    return upstream(name, project=project)


@_whitelist()
def get_contact_details(employee: str) -> object:
    """Refuse employee contact lookups for callers without Employee personal and preferred email read."""
    if not (has_field_read("Employee", "personal_email") and has_field_read("Employee", "prefered_email")):
        frappe.throw(
            frappe._("You do not have permission to read employee private contact details"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_contact_details
    else:
        from erpnext.setup.doctype.employee.employee import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_contact_details as upstream,
        )
    return upstream(employee)
