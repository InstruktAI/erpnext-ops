"""Scoped User lifecycle hook for automatic Worker Role Profile assignment."""

from collections.abc import Sequence
from typing import Protocol

import frappe


class RoleEntry(Protocol):
    """Subset of a Frappe Has Role child row inspected by the assignment hook."""

    role: str | None


class UserDocument(Protocol):
    """Subset of a Frappe User document used during before_validate profile assignment."""

    name: str
    role_profiles: Sequence[object]
    role_profile_name: str | None
    roles: Sequence[RoleEntry]

    def is_new(self) -> bool: ...

    def append(self, key: str, value: dict[str, str]) -> object: ...


def assign_worker_profile_for_employee(doc: UserDocument, method: str | None = None) -> None:
    """Assign the Worker Role Profile to a newly created staff-linked User.

    Runs in before_validate — after Document.insert() executes validate_higher_perm_levels()
    (preserving permlevel=1 stripping of caller-supplied role fields) and before User.validate()
    expands Role Profile roles via populate_role_profile_roles().
    """
    _ = method
    if not doc.is_new():
        return
    if doc.role_profiles or doc.role_profile_name:
        return
    assigned_roles = {entry.role for entry in doc.roles if entry.role}
    if not assigned_roles.issubset({"Employee", "All", "Guest"}):
        return
    if not frappe.db.exists("Employee", {"user_id": doc.name}):
        return
    doc.append("role_profiles", {"role_profile": "Worker"})
