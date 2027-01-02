"""The checked-in smoke: one person's first day, seen only through https and the mailbox."""

import base64
import json
import os
import re
import secrets
import time

import requests

ALPHA = os.environ["VERIFY_ALPHA_URL"]
BETA = os.environ["VERIFY_BETA_URL"]
MAIL = os.environ["VERIFY_MAIL_URL"]
WORKER = "robin@sandbox.test"
MAIL_DEADLINE_SECONDS = 120


def sign_in(site: str, user: str, password: str) -> tuple[requests.Session, int]:
    session = requests.Session()
    answer = session.post(f"{site}/api/method/login", data={"usr": user, "pwd": password}, timeout=60)
    return session, answer.status_code


def welcome_link() -> str:
    """Wait for the worker's welcome mail and return the link its button carries."""
    deadline = time.monotonic() + MAIL_DEADLINE_SECONDS
    while time.monotonic() < deadline:
        found = requests.get(f"{MAIL}/api/v1/search", params={"query": f"to:{WORKER}"}, timeout=10).json()["messages"]
        if found:
            assert [message["Subject"] for message in found] == ["Welcome to Sandbox Co"]
            html = requests.get(f"{MAIL}/api/v1/message/{found[0]['ID']}", timeout=10).json()["HTML"]
            link = re.search(r'href="([^"]+/update-password\?key=[^"]+)"', html)
            assert link is not None
            return link[1]
        time.sleep(1)
    raise AssertionError(f"no welcome mail reached {WORKER} in {MAIL_DEADLINE_SECONDS} seconds")


def test_a_worker_is_taken_on_and_signs_in_to_their_own_company_only() -> None:
    admin, status = sign_in(ALPHA, "admin@alpha.sandbox.test", os.environ["VERIFY_PASSWORD"])
    assert status == 200

    employed = admin.post(
        f"{ALPHA}/api/resource/Employee",
        json={
            "first_name": "Robin",
            "last_name": "Baseline",
            "gender": "Other",
            "date_of_birth": "1992-05-15",
            "date_of_joining": "2026-01-10",
            "company": "Sandbox Co",
            "status": "Active",
        },
        timeout=60,
    )
    assert employed.status_code == 200, employed.text
    invited = admin.post(
        f"{ALPHA}/api/method/erpnext.setup.doctype.employee.employee.create_user",
        json={"employee": employed.json()["data"]["name"], "email": WORKER, "create_user_permission": 0},
        timeout=60,
    )
    assert invited.status_code == 200, invited.text

    link = welcome_link()
    assert link.startswith(f"{ALPHA}/")
    password = secrets.token_urlsafe(24)
    chosen = requests.post(
        f"{ALPHA}/api/method/frappe.core.doctype.user.user.update_password",
        json={"new_password": password, "key": link.split("key=", 1)[1]},
        timeout=60,
    )
    assert chosen.status_code == 200, chosen.text

    worker, status = sign_in(ALPHA, WORKER, password)
    assert status == 200
    known_as = worker.get(f"{ALPHA}/api/method/frappe.auth.get_logged_user", timeout=60)
    assert known_as.json()["message"] == WORKER
    assert worker.get(f"{ALPHA}/api/resource/GL Entry", timeout=60).status_code == 403

    _, status = sign_in(BETA, WORKER, password)
    assert status == 401


def test_a_client_without_a_login_is_shown_where_to_sign_in() -> None:
    challenged = requests.post(f"{ALPHA}/api/v2/mcp", json={}, timeout=60)
    assert challenged.status_code == 401
    metadata = re.search(r'resource_metadata="([^"]+)"', challenged.headers["WWW-Authenticate"])
    assert metadata is not None
    resource = requests.get(metadata[1], timeout=60).json()
    assert resource["resource"] == f"{ALPHA}/api/v2/mcp"
    assert resource["authorization_servers"] == [ALPHA]


def test_the_desk_gets_live_updates_only_on_its_own_origin() -> None:
    admin, status = sign_in(ALPHA, "admin@alpha.sandbox.test", os.environ["VERIFY_PASSWORD"])
    assert status == 200
    room = ALPHA.removeprefix("https://")
    live = f"{ALPHA}/socket.io/"
    admin.headers["Origin"] = ALPHA

    polling = {"EIO": "4", "transport": "polling"}
    opened = admin.get(live, params=polling, timeout=60)
    assert opened.status_code == 200, opened.text
    polling["sid"] = json.loads(opened.text[1:])["sid"]
    assert admin.post(live, params=polling, data=f"40/{room},", timeout=60).text == "ok"
    # The server confirms the site's room only after the bench has told it who is asking.
    assert admin.get(live, params=polling, timeout=60).text.startswith(f"40/{room},")

    upgrade = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
    }
    socket = {"EIO": "4", "transport": "websocket"}
    for origin, answer in ((ALPHA, 101), (BETA, 403)):
        asked = admin.get(live, params=socket, headers={**upgrade, "Origin": origin}, stream=True, timeout=60)
        assert asked.status_code == answer
        asked.close()


def test_a_site_prints_a_pdf_offline() -> None:
    admin, status = sign_in(ALPHA, "admin@alpha.sandbox.test", os.environ["VERIFY_PASSWORD"])
    assert status == 200
    printed = admin.get(
        f"{ALPHA}/api/method/frappe.utils.print_format.download_pdf",
        params={"doctype": "Company", "name": "Sandbox Co", "pdf_generator": "chrome"},
        timeout=60,
    )
    assert printed.status_code == 200, printed.text
    assert printed.content.startswith(b"%PDF")
