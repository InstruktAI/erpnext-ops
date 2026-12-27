"""The names a company's welcome mail uses for its team chat and its assistant."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:

    class _BaseDocument: ...
else:
    from frappe.model.document import Document as _BaseDocument


class WelcomeMailSettings(_BaseDocument):
    """`templates/emails/new_user.html` reads these fields; the record has no behaviour of its own."""
