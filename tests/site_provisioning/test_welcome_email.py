"""Acceptance test for the mail that lets a new person choose their password."""

import email
import email.policy
import re
import uuid

import pytest
from syrupy.assertion import SnapshotAssertion

from tests.conftest import CleanupTracker, FrappeSandboxClient

pytestmark = pytest.mark.integration


def test_a_new_person_is_welcomed_by_their_company_with_a_link_to_choose_a_password(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """The company's welcome replaces ERPNext's own mail, and its button carries the password link."""
    # ERPNext's own switch for suspending outgoing mail keeps the message queued and readable.
    toggle = "/api/method/frappe.email.doctype.email_queue.email_queue.toggle_sending"
    assert admin_client.request("POST", toggle, json_body={"enable": 0}).ok
    cleanup.track_restore(lambda: admin_client.request("POST", toggle, json_body={"enable": 1}).raise_for_status())
    account = admin_client.create_doc(
        "Email Account",
        {
            "email_account_name": f"Welcome test {uuid.uuid4().hex[:8]}",
            "email_id": f"office-{uuid.uuid4().hex[:8]}@sandbox.invalid",
            "enable_outgoing": 1,
            "default_outgoing": 1,
            "smtp_server": "127.0.0.1",
            "no_smtp_authentication": 1,
            "awaiting_password": 1,
        },
    )
    cleanup.track_doc("Email Account", str(account["name"]))
    address = f"kim-{uuid.uuid4().hex[:8]}@sandbox.invalid"
    admin_client.create_doc("User", {"email": address, "first_name": "Kim", "send_welcome_email": 1})
    cleanup.track_doc("User", address)

    queued = admin_client.list_docs(
        "Email Queue", fields=["name", "message"], filters=[["Email Queue Recipient", "recipient", "=", address]]
    )
    assert len(queued) == 1
    cleanup.track_doc("Email Queue", str(queued[0]["name"]))
    message = email.message_from_string(str(queued[0]["message"]), policy=email.policy.default)
    body = message.get_body(preferencelist=("html",))
    assert body is not None
    html = str(body.get_content())
    text = re.sub(r"\s+", " ", re.sub(r"<style.*?</style>|<[^>]+>", " ", html, flags=re.DOTALL))

    company = str(admin_client.get_doc("Global Defaults", "Global Defaults")["default_company"])
    host = re.search(r'href="https?://([^/"]+)/update-password\?key=\w+"[^>]*>Choose my password</a>', html)
    assert host is not None
    mail = f"{message['Subject']}\n\n{text.strip()}"
    for actual, stable in ((address, "<login>"), (company, "<company>"), (host[1], "<site>")):
        mail = mail.replace(actual, stable)
    assert mail == snapshot
    settings = admin_client.get_doc("System Settings", "System Settings")
    assert int(str(settings["reset_password_link_expiry_duration"])) == 24 * 60 * 60
