"""What `before.py` left on the previous release is still there and still works.

Runs on the previous release after its backup was restored, and on the candidate
after the upgrade.
"""

import json
import os

import requests

ALPHA = os.environ["VERIFY_ALPHA_URL"]
PASSWORD = os.environ["VERIFY_PASSWORD"]
WORKER = "kim@sandbox.test"


def sign_in(user: str) -> requests.Session:
    session = requests.Session()
    session.post(f"{ALPHA}/api/method/login", data={"usr": user, "pwd": PASSWORD}, timeout=60).raise_for_status()
    return session


def rows(session: requests.Session, doctype: str, filters: dict[str, object], *fields: str) -> list[list[object]]:
    query = {"filters": json.dumps(filters), "fields": json.dumps(list(fields)), "limit_page_length": "0"}
    answer = session.get(f"{ALPHA}/api/resource/{doctype}", params=query, timeout=60)
    assert answer.status_code == 200, answer.text
    return [[row[field] for field in fields] for row in answer.json()["data"]]


def mcp_status(access_token: str) -> int:
    return requests.post(
        f"{ALPHA}/api/v2/mcp",
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        timeout=60,
    ).status_code


def test_the_books_stock_hours_and_files_are_kept() -> None:
    admin = sign_in("Administrator")
    invoices = rows(admin, "Sales Invoice", {"customer": "Upgrade Customer"}, "docstatus", "grand_total")
    assert invoices == [[1, 250.0]]
    posted = rows(admin, "GL Entry", {"voucher_type": "Sales Invoice", "is_cancelled": 0}, "debit", "credit")
    assert sorted(posted) == [[0.0, 250.0], [250.0, 0.0]]
    assert rows(admin, "Bin", {"item_code": "UPGRADE-MATERIAL"}, "actual_qty", "stock_value") == [[5.0, 50.0]]
    assert rows(admin, "Batch", {"item": "UPGRADE-MATERIAL"}, "batch_qty") == [[5.0]]
    for path, content in {"/files/upgrade-0.txt": "kept 0", "/private/files/upgrade-1.txt": "kept 1"}.items():
        assert admin.get(f"{ALPHA}{path}", timeout=60).text == content


def test_planned_work_and_the_company_s_own_field_on_it_are_kept() -> None:
    planned = rows(
        sign_in("Administrator"),
        "Task",
        {"subject": "Upgrade planned work"},
        "status",
        "exp_start_date",
        "exp_end_date",
        "custom_gate_code",
    )
    assert planned == [["Open", "2027-03-02 08:00:00", "2027-03-02 17:00:00", "4711"]]


def test_a_worker_keeps_their_hours_and_their_limits() -> None:
    worker = sign_in(WORKER)
    assert rows(worker, "Timesheet", {}, "total_hours", "docstatus") == [[3.0, 0]]
    assert worker.get(f"{ALPHA}/api/resource/GL Entry", timeout=60).status_code == 403


def test_a_person_stays_connected() -> None:
    admin = sign_in("Administrator")
    [[note, content]] = rows(admin, "Note", {"title": "Upgrade logins"}, "name", "content")
    logins = json.loads(str(content))

    token = {"Authorization": f"token {logins['api_token']}"}
    known_as = requests.get(f"{ALPHA}/api/method/frappe.auth.get_logged_user", headers=token, timeout=60)
    assert known_as.json()["message"] == WORKER

    assert mcp_status(logins["access_token"]) == 200
    renewed = requests.post(
        f"{ALPHA}/api/method/frappe.integrations.oauth2.get_token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": logins["refresh_token"],
            "client_id": logins["client"],
        },
        timeout=60,
    )
    assert renewed.status_code == 200, renewed.text
    logins |= {name: renewed.json()[name] for name in ("access_token", "refresh_token")}
    assert mcp_status(logins["access_token"]) == 200
    kept = admin.put(f"{ALPHA}/api/resource/Note/{note}", json={"content": json.dumps(logins)}, timeout=60)
    assert kept.status_code == 200, kept.text
