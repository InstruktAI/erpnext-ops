"""Guards that keep Frappe HR's employee profile page within the site_blueprint access profiles."""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeVar

import frappe

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

if TYPE_CHECKING:

    def _whitelist(methods: list[str] | None = None) -> Callable[[_F], _F]: ...

    def _upstream_get_profile(employee: str | None = None) -> object: ...

    def _upstream_save_details(values: object, employee: str | None = None) -> object: ...

    def _upstream_save_sections(sections: object) -> object: ...

    def _upstream_upload_document(
        document_type: str,
        file_url: str,
        document_number: str | None = None,
        expiry_date: str | None = None,
        employee: str | None = None,
    ) -> object: ...

    def _upstream_remove_document(document_type: str, employee: str | None = None) -> object: ...

else:
    _whitelist = frappe.whitelist


def _require_staff_documents_read() -> None:
    """Refuse the profile page to callers without Employee.documents read.

    Upstream shows the private part of a profile to whoever may read the Employee record, and saves
    a person's own changes with permissions ignored. Every Worker reads every staff record, and
    writes none, so both would reach past the profile.
    """
    if not has_field_read("Employee", "documents"):
        frappe.throw(
            frappe._("You do not have permission to use employee profiles"),
            frappe.PermissionError,
        )


@_whitelist()
def get_profile(employee: str | None = None) -> object:
    """Refuse documents, bank requests, and assets of staff to callers without staff documents read."""
    _require_staff_documents_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_profile
    else:
        from hrms.hr.page.employee_profile.employee_profile import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_profile as upstream,
        )
    return upstream(employee=employee)


@_whitelist(methods=["POST"])
def save_details(values: object, employee: str | None = None) -> object:
    """Refuse staff record changes that upstream saves with permissions ignored."""
    _require_staff_documents_read()
    if TYPE_CHECKING:
        upstream = _upstream_save_details
    else:
        from hrms.hr.page.employee_profile.employee_profile import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            save_details as upstream,
        )
    return upstream(values, employee=employee)


@_whitelist(methods=["POST"])
def save_sections(sections: object) -> object:
    """Refuse staff record changes that upstream saves with permissions ignored."""
    _require_staff_documents_read()
    if TYPE_CHECKING:
        upstream = _upstream_save_sections
    else:
        from hrms.hr.page.employee_profile.employee_profile import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            save_sections as upstream,
        )
    return upstream(sections)


@_whitelist(methods=["POST"])
def upload_document(
    document_type: str,
    file_url: str,
    document_number: str | None = None,
    expiry_date: str | None = None,
    employee: str | None = None,
) -> object:
    """Refuse staff record changes that upstream saves with permissions ignored."""
    _require_staff_documents_read()
    if TYPE_CHECKING:
        upstream = _upstream_upload_document
    else:
        from hrms.hr.page.employee_profile.employee_profile import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            upload_document as upstream,
        )
    return upstream(
        document_type,
        file_url,
        document_number=document_number,
        expiry_date=expiry_date,
        employee=employee,
    )


@_whitelist(methods=["POST"])
def remove_document(document_type: str, employee: str | None = None) -> object:
    """Refuse staff record changes that upstream saves with permissions ignored."""
    _require_staff_documents_read()
    if TYPE_CHECKING:
        upstream = _upstream_remove_document
    else:
        from hrms.hr.page.employee_profile.employee_profile import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            remove_document as upstream,
        )
    return upstream(document_type, employee=employee)
