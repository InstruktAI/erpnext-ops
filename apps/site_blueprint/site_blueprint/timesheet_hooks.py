"""Lifecycle hooks that keep a login without access to the rates and billing hours of time logs from deciding them.

ERPNext takes a rate or billing hours other than zero as given, and derives a zero from the
activity cost and the hours. The hooks for before_validate run after Frappe has reset the
fields the login may not write, and set to zero what that reset leaves wrong. After
submission ERPNext derives nothing any more, so there the stored totals stay.
"""

from collections.abc import Sequence
from typing import Protocol

import frappe

from .permlevel import has_field_write

_RATES = ("billing_rate", "costing_rate")
_BILLING_HOURS = "billing_hours"
_OPEN_TOTALS = ("total_hours", "total_billable_hours")


class TimeLog(Protocol):
    """Subset of an ERPNext Timesheet Detail row, saved with its Timesheet or by itself."""

    idx: int
    activity_type: str | None

    def is_new(self) -> bool: ...

    def get_doc_before_save(self) -> "TimeLog | None": ...

    def is_hours_changed(self) -> bool: ...

    def set(self, key: str, value: float) -> None: ...


class TimesheetDocument(Protocol):
    """Subset of an ERPNext Timesheet document."""

    time_logs: Sequence[TimeLog]

    def is_new(self) -> bool: ...

    def has_value_changed(self, fieldname: str) -> bool: ...

    def get_value_before_save(self, fieldname: str) -> object: ...

    def set(self, key: str, value: object) -> None: ...


def derive_hidden_values(doc: TimesheetDocument, method: str | None = None) -> None:
    """Let ERPNext derive the values the login may not write, on every time log of a Timesheet."""
    _ = method
    hidden = _hidden_fields()
    if not hidden:
        return
    currency_changed = doc.has_value_changed("currency")
    for row in doc.time_logs:
        if row.get_doc_before_save() is None and not (row.is_new() or doc.is_new()):
            frappe.throw(frappe._("Row {0}: this time log does not belong to this Timesheet").format(row.idx))
        _clear_outdated(row, hidden, currency_changed=currency_changed)


def derive_hidden_values_of_row(doc: TimeLog, method: str | None = None) -> None:
    """Do the same for a time log that is saved by itself.

    Its Timesheet is saved afterwards, if at all, and then finds the change already stored.
    """
    _ = method
    _clear_outdated(doc, _hidden_fields(), currency_changed=False)


def keep_submitted_totals(doc: TimesheetDocument, method: str | None = None) -> None:
    """Keep the hours of a submitted Timesheet, which ERPNext opens to changes after submission."""
    _ = method
    if not _hidden_fields():
        return
    for field in _OPEN_TOTALS:
        doc.set(field, doc.get_value_before_save(field))


def _hidden_fields() -> set[str]:
    return {
        field
        for field in (*_RATES, _BILLING_HOURS)
        if not has_field_write("Timesheet Detail", field, parenttype="Timesheet")
    }


def _clear_outdated(row: TimeLog, hidden: set[str], *, currency_changed: bool) -> None:
    """Set to zero each hidden value that is not a stored one whose basis is unchanged."""
    before = row.get_doc_before_save()
    outdated: set[str] = set()
    if before is None or currency_changed or before.activity_type != row.activity_type:
        outdated.update(_RATES)
    if before is None or row.is_hours_changed():
        outdated.add(_BILLING_HOURS)
    for field in outdated & hidden:
        row.set(field, 0.0)
