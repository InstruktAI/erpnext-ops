"""Acceptance test for the mail that lets a new person choose their password."""

import email
import email.policy
import re
import uuid

import pytest
from syrupy.assertion import SnapshotAssertion

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

pytestmark = pytest.mark.integration


SETTINGS = "Welcome Mail Settings"
OWN_DOMAIN = "home.invalid"
COMPANY_DOMAIN = "sandbox.invalid"
JOIN_ADDRESS = "https://sandbox-co.chat.invalid"


def set_up_welcome_mail(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    team_chat: str,
    assistant: str,
    mail_domain: str = "",
    join_address: str = "",
) -> None:
    values: JsonObject = {
        "team_chat": team_chat,
        "assistant": assistant,
        "mail_domain": mail_domain,
        "join_address": join_address,
    }
    before = admin_client.get_doc(SETTINGS, SETTINGS)
    found = {field: before.get(field) for field in values}
    cleanup.track_restore(lambda: admin_client.update_doc(SETTINGS, SETTINGS, found))
    admin_client.update_doc(SETTINGS, SETTINGS, values)


def welcome_kim(admin_client: FrappeSandboxClient, cleanup: CleanupTracker, *, mail_domain: str = OWN_DOMAIN) -> str:
    """Create a login for Kim and return the mail it queues, without what differs between runs.

    A link is followed by the address it opens, except where that address carries a query.
    """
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
    address = f"kim-{uuid.uuid4().hex[:8]}@{mail_domain}"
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
    opened = re.sub(r'<a href="([^"?]+)"[^>]*>(.*?)</a>', r"\2 (opens \1)", html, flags=re.DOTALL)
    text = re.sub(r"\s+", " ", re.sub(r"<style.*?</style>|<[^>]+>", " ", opened, flags=re.DOTALL))

    company = str(admin_client.get_doc("Global Defaults", "Global Defaults")["default_company"])
    host = re.search(r'href="https?://([^/"]+)/update-password\?key=\w+"[^>]*>Choose my password</a>', html)
    assert host is not None
    mail = f"{message['Subject']}\n\n{text.strip()}"
    for actual, stable in ((address, "<login>"), (company, "<company>"), (host[1], "<site>")):
        mail = mail.replace(actual, stable)
    return mail


def test_a_new_person_is_welcomed_by_their_company_with_a_link_to_choose_a_password(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """The company's welcome replaces ERPNext's own mail; without an assistant it promises none."""
    set_up_welcome_mail(admin_client, cleanup, team_chat="Slack", assistant="")
    assert welcome_kim(admin_client, cleanup) == snapshot
    settings = admin_client.get_doc("System Settings", "System Settings")
    assert int(str(settings["reset_password_link_expiry_duration"])) == 24 * 60 * 60


def test_a_new_person_reads_how_they_reach_the_team_chat_and_the_assistant(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """The steps after the password name the company's own team chat and assistant."""
    set_up_welcome_mail(admin_client, cleanup, team_chat="Slack", assistant="@office")
    assert welcome_kim(admin_client, cleanup) == snapshot


def test_a_person_on_a_company_address_is_told_to_join_the_team_chat_themselves(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """Nobody invites a person whose address the team chat admits, so the mail must not have them wait."""
    set_up_welcome_mail(
        admin_client,
        cleanup,
        team_chat="Slack",
        assistant="@office",
        mail_domain="Sandbox.invalid",
        join_address=JOIN_ADDRESS,
    )
    assert welcome_kim(admin_client, cleanup, mail_domain=COMPANY_DOMAIN) == snapshot


def test_a_person_on_their_own_address_still_waits_for_an_invitation(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """The team chat turns their address away, so sending them to join would leave them outside."""
    set_up_welcome_mail(
        admin_client,
        cleanup,
        team_chat="Slack",
        assistant="@office",
        mail_domain=COMPANY_DOMAIN,
        join_address=JOIN_ADDRESS,
    )
    assert welcome_kim(admin_client, cleanup, mail_domain=OWN_DOMAIN) == snapshot


def test_whoever_takes_people_on_can_read_what_the_mail_tells_them_but_not_change_it(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker
) -> None:
    """The company's agent works under this login and has to know whom to tell where to join."""
    set_up_welcome_mail(
        admin_client,
        cleanup,
        team_chat="Slack",
        assistant="@office",
        mail_domain=COMPANY_DOMAIN,
        join_address=JOIN_ADDRESS,
    )
    address = f"company-admin-{uuid.uuid4().hex[:8]}@sandbox.invalid"
    password = f"Welcome!{uuid.uuid4().hex}"
    admin_client.create_doc(
        "User",
        {
            "email": address,
            "first_name": "Robin",
            "send_welcome_email": 0,
            "new_password": password,
            "role_profiles": [{"role_profile": "Company Admin"}],
        },
    )
    cleanup.track_doc("User", address)
    company_admin = cleanup.track_client(admin_client.new_session_for(address, password))
    read = company_admin.get_doc(SETTINGS, SETTINGS)
    assert (read["mail_domain"], read["join_address"]) == (COMPANY_DOMAIN, JOIN_ADDRESS)
    assert company_admin.update_doc_response(SETTINGS, SETTINGS, {"mail_domain": OWN_DOMAIN}).status_code == 403
