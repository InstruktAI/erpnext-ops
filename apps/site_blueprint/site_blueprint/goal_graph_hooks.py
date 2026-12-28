"""Guard that keeps Frappe's monthly goal graph to the fields its caller may read."""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

import frappe
from frappe.model import default_fields

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

if TYPE_CHECKING:

    def _whitelist() -> Callable[[_F], _F]: ...

    def _upstream_get_monthly_goal_graph_data(**arguments: object) -> object: ...

else:
    _whitelist = frappe.whitelist


def _may_draw(doctype: str, fieldname: str) -> bool:
    # The standard columns, such as the creation date, have no level: whoever may read the record reads them.
    if fieldname in default_fields:
        return True
    # A table is no figure to draw, and upstream would return its rows with every field they hold.
    if fieldname in {table.fieldname for table in frappe.get_meta(doctype).get_table_fields(include_computed=True)}:
        return False
    return has_field_read(doctype, fieldname)


@_whitelist()
def get_monthly_goal_graph_data(
    title: str,
    doctype: str,
    docname: str,
    goal_value_field: str,
    goal_total_field: str,
    goal_history_field: str,
    goal_doctype: str,
    goal_doctype_link: str,
    goal_field: str,
    date_field: str,
    aggregation: str = "sum",
    filters: str | dict[str, object] | None = None,
) -> object:
    """Draw the graph only from fields the caller may read; upstream checks the record alone."""
    drawn = (
        (doctype, goal_value_field),
        (doctype, goal_total_field),
        (doctype, goal_history_field),
        (goal_doctype, goal_field),
        (goal_doctype, date_field),
    )
    if not all(_may_draw(record_type, name) for record_type, name in drawn):
        frappe.throw(
            frappe._("You do not have permission to read the fields of this graph"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_monthly_goal_graph_data
    else:
        from frappe.utils.goal import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_monthly_goal_graph_data as upstream,
        )
    return upstream(
        title=title,
        doctype=doctype,
        docname=docname,
        goal_value_field=goal_value_field,
        goal_total_field=goal_total_field,
        goal_history_field=goal_history_field,
        goal_doctype=goal_doctype,
        goal_doctype_link=goal_doctype_link,
        goal_field=goal_field,
        date_field=date_field,
        aggregation=aggregation,
        filters=filters,
    )
