"""Acceptance test for the frame around the mails a company's site sends, read in the mailbox."""

import os
import re
import time
import uuid
from functools import partial
from urllib.parse import urlsplit

import pytest
import requests
from syrupy.assertion import SnapshotAssertion

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

pytestmark = pytest.mark.integration

MAIL_DEADLINE_SECONDS = 60


def send_through_the_mailbox(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, settings: JsonObject | None = None
) -> None:
    """Give the site an outgoing account of its own that delivers to the mailbox."""
    account = admin_client.create_doc(
        "Email Account",
        {
            "email_account_name": f"Office {uuid.uuid4().hex[:8]}",
            "email_id": f"office-{uuid.uuid4().hex[:8]}@sandbox.test",
            "enable_outgoing": 1,
            "default_outgoing": 1,
            "smtp_server": urlsplit(os.environ["VERIFY_MAIL_URL"]).hostname,
            "smtp_port": "1025",
            "no_smtp_authentication": 1,
            **(settings or {}),
        },
    )
    cleanup.track_doc("Email Account", str(account["name"]))


def received_by(address: str, admin_client: FrappeSandboxClient, cleanup: CleanupTracker) -> JsonObject:
    """Return the one mail this address gets, sending it on where the site only queued it."""
    mailbox = f"{os.environ['VERIFY_MAIL_URL']}/api/v1"
    recipient: list[object] = ["Email Queue Recipient", "recipient", "=", address]
    deadline = time.monotonic() + MAIL_DEADLINE_SECONDS
    while time.monotonic() < deadline:
        for queued in admin_client.list_docs("Email Queue", fields=["name", "status"], filters=[recipient]):
            cleanup.track_doc("Email Queue", str(queued["name"]))
            if queued["status"] == "Not Sent":
                send = "frappe.email.doctype.email_queue.email_queue.send_now"
                admin_client.call_method(send, json_body={"name": queued["name"]}).raise_for_status()
        found = requests.get(f"{mailbox}/search", params={"query": f"to:{address}"}, timeout=10).json()["messages"]
        if found:
            assert len(found) == 1
            mail = requests.get(f"{mailbox}/message/{found[0]['ID']}", timeout=10).json()
            assert isinstance(mail, dict)
            return mail
        time.sleep(0.5)
    raise AssertionError(f"no mail reached {address} in {MAIL_DEADLINE_SECONDS} seconds")


def visible_body(mail: JsonObject) -> str:
    return str(mail["HTML"]).partition("<body")[2]


def frame_above_the_name(mail: JsonObject, company: str) -> str:
    """The markup and styles the mail puts around its content, up to the company's name."""
    above, name, _ = visible_body(mail).partition(company)
    assert name, "the mail does not name the company"
    # Inlining orders the same declarations differently from mail to mail.
    ordered = re.sub(r'style="([^"]*)"', lambda style: "; ".join(sorted(re.split(r";\s*", style[1]))), above)
    return re.sub(r'class="body-table[^"]*"', "", ordered)


def text(mail: JsonObject, stable: dict[str, str]) -> str:
    """What a reader sees, line by line, without what differs between runs."""
    lines = re.sub(r"<[^>]+>", "\n", f"<body{visible_body(mail)}").splitlines()
    words = "\n".join(line.strip() for line in lines if line.strip())
    for actual, name in stable.items():
        words = words.replace(actual, name)
    return words


def new_customer(admin_client: FrappeSandboxClient, cleanup: CleanupTracker) -> str:
    name = str(admin_client.create_doc("Customer", {"customer_name": f"Harbour {uuid.uuid4().hex[:8]}"})["name"])
    cleanup.track_doc("Customer", name)
    return name


def new_login(admin_client: FrappeSandboxClient, cleanup: CleanupTracker) -> str:
    address = f"kim-{uuid.uuid4().hex[:8]}@sandbox.test"
    admin_client.create_doc(
        "User",
        {"email": address, "first_name": "Kim", "send_welcome_email": 0, "roles": [{"role": "System Manager"}]},
    )
    cleanup.track_doc("User", address)
    return address


def mail_a_customer(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, content: str, attachments: list[JsonObject]
) -> JsonObject:
    """Mail a customer from their record, as a person does in ERPNext, and return what they get."""
    address = f"buyer-{uuid.uuid4().hex[:8]}@sandbox.test"
    sent = admin_client.call_method(
        "frappe.core.doctype.communication.email.make",
        json_body={
            "doctype": "Customer",
            "name": new_customer(admin_client, cleanup),
            "recipients": address,
            "subject": "Our offer",
            "content": content,
            "attachments": attachments,
            "send_email": 1,
        },
    )
    assert sent.status_code == 200, sent.text
    return received_by(address, admin_client, cleanup)


@pytest.mark.spec("project/erpnext-ops/spec/feature/site-provisioning/company-mail", "UC-CM1")
def test_a_customer_gets_a_document_by_mail_from_the_company(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """A mailed document has the frame of a login mail, the whole message and the attachment."""
    company = admin_client.config.company
    send_through_the_mailbox(admin_client, cleanup)
    head = "".join(f"<th>Week {week}</th>" for week in range(1, 13))
    hours = "".join(f"<td>{40 + week} hours</td>" for week in range(1, 13))
    offer = mail_a_customer(
        admin_client,
        cleanup,
        "<p>Hi Robin, here is our offer with the planning.</p>"
        f'<table class="table table-bordered"><tbody><tr>{head}</tr><tr>{hours}</tr></tbody></table>',
        [{"fname": "offer.txt", "fcontent": "Quay repair: 2 days"}],
    )

    person = new_login(admin_client, cleanup)
    reset = admin_client.call_method("frappe.core.doctype.user.user.reset_password", json_body={"user": person})
    assert reset.status_code == 200, reset.text
    login_mail = received_by(person, admin_client, cleanup)
    assert frame_above_the_name(offer, company) == frame_above_the_name(login_mail, company)

    assert text(offer, {company: "<company>"}) == snapshot(name="message")
    attachments = offer["Attachments"]
    assert isinstance(attachments, list)
    assert [(part["FileName"], part["ContentType"], part["Size"]) for part in attachments] == snapshot(
        name="attachments"
    )


def test_a_notice_keeps_its_heading_logo_and_footer(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """What ERPNext hands the frame with a notice still arrives, under the company's name."""
    logo = "https://alpha.sandbox.test/assets/erpnext/images/erpnext-logo.png"
    send_through_the_mailbox(admin_client, cleanup, {"brand_logo": logo, "footer": "<p>Harbour Street 1</p>"})
    person = new_login(admin_client, cleanup)
    party = new_customer(admin_client, cleanup)
    assigned = admin_client.call_method(
        "frappe.desk.form.assign_to.add",
        json_body={
            "doctype": "Customer",
            "name": party,
            "assign_to": f'["{person}"]',
            "description": "Call them back",
        },
    )
    assert assigned.status_code == 200, assigned.text

    notice = received_by(person, admin_client, cleanup)
    assert re.findall(r'<img[^>]+src="([^"]+)"', visible_body(notice)) == [logo]
    assert text(notice, {admin_client.config.company: "<company>", party: "<customer>"}) == snapshot


def test_a_mail_from_a_site_with_several_companies_names_none_of_them(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, snapshot: SnapshotAssertion
) -> None:
    """The site cannot tell which company mails the customer, so it does not guess."""
    send_through_the_mailbox(admin_client, cleanup)
    # The site enters a new company in every expense claim type, and then refuses to delete it.
    for claim_type in admin_client.list_docs("Expense Claim Type"):
        name = str(claim_type["name"])
        accounts = admin_client.get_doc("Expense Claim Type", name)["accounts"]
        cleanup.track_restore(partial(admin_client.update_doc, "Expense Claim Type", name, {"accounts": accounts}))
    token = uuid.uuid4().hex[:8]
    second = str(
        admin_client.create_doc(
            "Company",
            {
                "company_name": f"Second {token}",
                "abbr": f"S2{token[:4].upper()}",
                "default_currency": "EUR",
                "country": "Netherlands",
            },
        )["name"]
    )
    cleanup.track_doc("Company", second)

    visit = mail_a_customer(admin_client, cleanup, "<p>Hi Robin, see you on Monday.</p>", [])
    assert text(visit, {admin_client.config.company: "<company>", second: "<second company>"}) == snapshot
