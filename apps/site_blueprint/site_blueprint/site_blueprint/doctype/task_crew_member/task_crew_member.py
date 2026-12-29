"""One staff member expected at the work site of a task during its planned interval."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:

    class _BaseDocument: ...
else:
    from frappe.model.document import Document as _BaseDocument


class TaskCrewMember(_BaseDocument):
    """`calendar_entries.py` reads these rows; the record has no behaviour of its own."""
