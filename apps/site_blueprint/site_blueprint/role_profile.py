"""Role Profile controller override ensuring synchronous user sync during bench migrate."""

from typing import TYPE_CHECKING

import frappe

if TYPE_CHECKING:

    class _BaseRoleProfile:
        def clear_cache(self) -> None: ...

        def queue_action(
            self,
            action: str,
            *,
            now: bool = False,
            enqueue_after_commit: bool = True,
            queue: str = "default",
        ) -> object: ...
else:
    from frappe.core.doctype.role_profile.role_profile import RoleProfile as _BaseRoleProfile


class BlueprintRoleProfile(_BaseRoleProfile):
    """Run RoleProfile user-role propagation synchronously during bench migrate.

    Frappe v16's RoleProfile.on_update checks `frappe.in_test or frappe.flags.in_install`
    but omits `frappe.flags.in_migrate`, leaving a document lock queued on `queue="long"`
    that fails consecutive `bench migrate` runs or migrations executed before workers start.
    """

    def on_update(self) -> None:
        self.clear_cache()
        self.queue_action(
            "update_all_users",
            now=bool(frappe.in_test or frappe.flags.in_install or frappe.flags.in_migrate),
            enqueue_after_commit=True,
            queue="long",
        )
