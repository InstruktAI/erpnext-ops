"""Whitelisted Material Request status-transition guard for site_blueprint."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, TypeVar

import frappe

_F = TypeVar("_F", bound=Callable[..., object])


class MaterialRequestDocument(Protocol):
    """Subset of ERPNext's MaterialRequest document used by the status-transition guard."""

    def check_permission(self, permtype: str = "read") -> None: ...

    def update_status(self, status: str) -> None: ...


if TYPE_CHECKING:

    def _whitelist() -> Callable[[_F], _F]: ...

else:
    _whitelist = frappe.whitelist


@_whitelist()
def update_status(name: str, status: str) -> None:
    """Require cancel permission alongside write before stopping or re-opening a Material Request."""
    material_request: MaterialRequestDocument = frappe.get_doc("Material Request", name)
    material_request.check_permission("write")
    material_request.check_permission("cancel")
    material_request.update_status(status)
