"""Physical site carrying durable technical history across customer changes and repeated jobs."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:

    class _BaseDocument: ...
else:
    from frappe.model.document import Document as _BaseDocument


class ServiceSite(_BaseDocument):
    """Durable physical site record; addresses and contacts link through Frappe Dynamic Link."""
