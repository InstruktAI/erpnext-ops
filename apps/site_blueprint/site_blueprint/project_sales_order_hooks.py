"""Guard preventing a new Project from overwriting another Job's Sales Order link."""

from typing import Protocol

import frappe


class ProjectDocument(Protocol):
    """Subset of ERPNext's Project document inspected before insert."""

    name: str | None
    sales_order: str | None


def prevent_duplicate_sales_order_header_claim(doc: ProjectDocument, method: str | None = None) -> None:
    """Refuse setting Project.sales_order when that Sales Order already belongs to another Project.

    ERPNext's Project.after_insert() unconditionally overwrites Sales Order.project with the newly
    inserted Project's name, leaving the prior Project with stale stored sales totals and shifting
    unallocated order rows onto the second Project. Multi-job orders must leave both header links
    empty and allocate each Job on its Sales Order Item rows instead.
    """
    del method
    sales_order = str(doc.sales_order or "").strip()
    if not sales_order:
        return

    header_project = frappe.db.get_value("Sales Order", sales_order, "project")
    row_projects: object = frappe.get_all(
        "Sales Order Item",
        filters={"parent": sales_order, "parenttype": "Sales Order", "project": ["is", "set"]},
        pluck="project",
    )
    candidates: list[object] = [header_project]
    if isinstance(row_projects, list):
        candidates.extend(row_projects)

    other_projects = sorted({item for item in candidates if isinstance(item, str) and item and item != doc.name})
    if other_projects:
        frappe.throw(
            frappe._(
                "Sales Order {0} is already linked to another Project ({1}). "
                "Leave Project.sales_order empty and allocate multiple jobs on Sales Order Item rows instead."
            ).format(sales_order, ", ".join(other_projects)),
            frappe.ValidationError,
        )
