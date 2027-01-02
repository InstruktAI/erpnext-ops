"""Child row connecting a Project (Job) to a Site Equipment unit."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:

    class _BaseDocument: ...
else:
    from frappe.model.document import Document as _BaseDocument


class ProjectSiteEquipment(_BaseDocument):
    """Stores one Site Equipment reference on a Project."""
