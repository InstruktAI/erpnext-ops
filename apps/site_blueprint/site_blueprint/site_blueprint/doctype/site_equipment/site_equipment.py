"""Installed physical equipment unit at a Service Site, decoupled from warehouse stock transactions."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:

    class _BaseDocument: ...
else:
    from frappe.model.document import Document as _BaseDocument


class SiteEquipment(_BaseDocument):
    """Represents one installed unit at a Service Site without requiring stock ledger entries."""
