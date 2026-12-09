"""Shared live DocType permlevel read-permission evaluator for site_blueprint."""

from collections.abc import Sequence
from typing import Protocol

import frappe


class _DocField(Protocol):
    """Minimal Frappe DocField shape read for permlevel evaluation."""

    permlevel: int | None


class _PermlevelMeta(Protocol):
    """Minimal Frappe Meta shape used to evaluate scalar and Table field read permlevels."""

    def get_field(self, fieldname: str) -> _DocField | None: ...

    def get_permlevel_access(
        self,
        permission_type: str = "read",
        parenttype: str | None = None,
    ) -> Sequence[int]: ...


def has_field_read(doctype: str, fieldname: str, *, parenttype: str | None = None) -> bool:
    """Evaluate live read access for scalar and Table fields via Meta.get_permlevel_access."""
    if frappe.session.user == "Administrator":
        return True
    meta: _PermlevelMeta = frappe.get_meta(doctype)
    df = meta.get_field(fieldname)
    if df is None:
        return False
    return int(df.permlevel or 0) in meta.get_permlevel_access("read", parenttype=parenttype)
