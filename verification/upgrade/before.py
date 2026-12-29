"""What a company has on the previous release when its upgrade begins.

`driver.py` finds these records again. The synthetic credentials they need for
that travel in a Note on the site, so a restored site brings its own.
"""

import base64
import hashlib
import json
import os
import secrets
from datetime import date
from urllib.parse import parse_qs, urlsplit

import requests

ALPHA = os.environ["VERIFY_ALPHA_URL"]
PASSWORD = os.environ["VERIFY_PASSWORD"]
WORKER = "kim@sandbox.test"
CALLBACK = "http://127.0.0.1:33418/callback"
OAUTH = f"{ALPHA}/api/method/frappe.integrations.oauth2"
TODAY = date.today().isoformat()


def sign_in(user: str) -> requests.Session:
    session = requests.Session()
    session.post(f"{ALPHA}/api/method/login", data={"usr": user, "pwd": PASSWORD}, timeout=60).raise_for_status()
    return session


def create(session: requests.Session, doctype: str, **fields: object) -> str:
    answer = session.post(f"{ALPHA}/api/resource/{doctype}", json=fields, timeout=120)
    assert answer.status_code == 200, answer.text
    return str(answer.json()["data"]["name"])


def update(session: requests.Session, doctype: str, name: str, **fields: object) -> None:
    answer = session.put(f"{ALPHA}/api/resource/{doctype}/{name}", json=fields, timeout=120)
    assert answer.status_code == 200, answer.text


def connect_client(admin: requests.Session, person: requests.Session) -> dict[str, str]:
    """Register an MCP client the way clients did on the previous release, and sign a person in with it."""
    registered = requests.post(
        f"{OAUTH}.register_client",
        json={
            "client_name": "Desk assistant",
            "redirect_uris": [CALLBACK],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": "all openid",
        },
        timeout=60,
    )
    assert registered.status_code == 201, registered.text
    client = registered.json()["client_id"]
    update(admin, "OAuth Client", client, skip_authorization=1)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    allowed = person.get(
        f"{OAUTH}.authorize",
        params={
            "client_id": client,
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "all openid",
            "state": "before",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
        timeout=60,
    )
    assert allowed.is_redirect, allowed.text
    code = parse_qs(urlsplit(allowed.headers["Location"]).query)["code"][0]
    issued = requests.post(
        f"{OAUTH}.get_token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "client_id": client,
            "code_verifier": verifier,
        },
        timeout=60,
    )
    assert issued.status_code == 200, issued.text
    return {"client": client, **{name: issued.json()[name] for name in ("access_token", "refresh_token")}}


def test_a_company_is_at_work_on_the_previous_release() -> None:
    admin = sign_in("Administrator")
    update(admin, "OAuth Settings", "OAuth Settings", enable_dynamic_client_registration=1)

    employee = create(
        admin,
        "Employee",
        first_name="Kim",
        last_name="Upgrade",
        gender="Other",
        date_of_birth="1990-03-02",
        date_of_joining="2026-01-05",
        company="Sandbox Co",
        status="Active",
    )
    invited = admin.post(
        f"{ALPHA}/api/method/erpnext.setup.doctype.employee.employee.create_user",
        json={"employee": employee, "email": WORKER, "create_user_permission": 0},
        timeout=60,
    )
    assert invited.status_code == 200, invited.text
    update(admin, "User", WORKER, new_password=PASSWORD)
    worker = sign_in(WORKER)

    customer = create(admin, "Customer", customer_name="Upgrade Customer", customer_type="Company")
    service = create(
        admin, "Item", item_code="UPGRADE-SERVICE", item_group="Services", stock_uom="Nos", is_stock_item=0
    )
    create(
        admin,
        "Sales Invoice",
        customer=customer,
        company="Sandbox Co",
        # The site is in another time zone, so its own date can be a day ahead of this one.
        set_posting_time=1,
        posting_date=TODAY,
        due_date=TODAY,
        items=[{"item_code": service, "qty": 1, "rate": 250}],
        docstatus=1,
    )
    update(admin, "Stock Settings", "Stock Settings", enable_serial_and_batch_no_for_item=1)
    material = create(
        admin,
        "Item",
        item_code="UPGRADE-MATERIAL",
        item_group="Raw Material",
        stock_uom="Nos",
        is_stock_item=1,
        has_batch_no=1,
        create_new_batch=1,
        batch_number_series="UPG-.####",
    )
    create(
        admin,
        "Stock Entry",
        stock_entry_type="Material Receipt",
        company="Sandbox Co",
        items=[{"item_code": material, "qty": 5, "t_warehouse": "Stores - SC", "basic_rate": 10}],
        docstatus=1,
    )
    activity = create(admin, "Activity Type", activity_type="Upgrade work")
    create(
        worker,
        "Timesheet",
        employee=employee,
        company="Sandbox Co",
        time_logs=[{"activity_type": activity, "from_time": f"{TODAY} 09:00:00", "hours": 3}],
    )

    # On a level that a Worker does not read, so it adds nothing to the reach the suite compares.
    create(admin, "Custom Field", dt="Task", label="Gate Code", fieldtype="Data", insert_after="subject", permlevel=3)
    create(
        admin,
        "Task",
        subject="Upgrade planned work",
        company="Sandbox Co",
        exp_start_date="2027-03-02 08:00:00",
        exp_end_date="2027-03-02 17:00:00",
        custom_gate_code="4711",
    )

    for private in (0, 1):
        attached = admin.post(
            f"{ALPHA}/api/method/upload_file",
            files={"file": (f"upgrade-{private}.txt", f"kept {private}".encode())},
            data={"is_private": private},
            timeout=60,
        )
        assert attached.status_code == 200, attached.text

    keys = admin.post(
        f"{ALPHA}/api/method/frappe.core.doctype.user.user.generate_keys", json={"user": WORKER}, timeout=60
    )
    assert keys.status_code == 200, keys.text
    key = admin.get(f"{ALPHA}/api/resource/User/{WORKER}", timeout=60).json()["data"]["api_key"]
    logins = {
        "api_token": f"{key}:{keys.json()['message']['api_secret']}",
        **connect_client(admin, worker),
    }
    create(admin, "Note", title="Upgrade logins", content=json.dumps(logins))
