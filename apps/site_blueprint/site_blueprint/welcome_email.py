"""The email a new person receives with the link to choose their password."""

import frappe

PASSWORD_LINK_LIFETIME_SECONDS = 24 * 60 * 60


def subject() -> str:
    """Name the company the person joins; an empty answer leaves ERPNext's own subject."""
    company: object = frappe.db.get_single_value("Global Defaults", "default_company")
    return str(frappe._("Welcome to {0}").format(company)) if company else ""


def set_password_link_lifetime() -> None:
    """Let the link work for the day `new_user.html` promises, where ERPNext's default is twenty minutes."""
    frappe.db.set_single_value("System Settings", "reset_password_link_expiry_duration", PASSWORD_LINK_LIFETIME_SECONDS)
