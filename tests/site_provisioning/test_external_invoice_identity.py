"""Scenario-bound sandbox acceptance tests for external invoice identity (UC-EII1 through UC-EII6)."""

import json
import subprocess
import threading
import time
import uuid
from datetime import date, timedelta

import pytest
import requests

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

SPEC_ID = "project/erpnext-ops/spec/feature/site-provisioning/external-invoice-identity"


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _as_str(value: object) -> str:
    return "" if value is None else str(value)


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)):
        return int(float(value))
    return 0


def _as_float(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value)
    return 0.0


def _as_dict_list(value: object) -> list[JsonObject]:
    if not isinstance(value, list):
        return []
    return [{str(k): v for k, v in item.items()} for item in value if isinstance(item, dict)]


def _ledger_cleanup(admin_client: FrappeSandboxClient, cleanup: CleanupTracker) -> CleanupTracker:
    """Return a child CleanupTracker that enables linked-ledger deletion during teardown."""
    records = CleanupTracker(admin_client)

    def _delete_records() -> None:
        settings = admin_client.get_doc("Accounts Settings", "Accounts Settings")
        prior = _as_int(settings.get("delete_linked_ledger_entries"))
        admin_client.update_doc("Accounts Settings", "Accounts Settings", {"delete_linked_ledger_entries": 1})
        try:
            records.cleanup()
        finally:
            admin_client.update_doc("Accounts Settings", "Accounts Settings", {"delete_linked_ledger_entries": prior})

    cleanup.track_restore(_delete_records)
    return records


def _create_company_admin(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, *, prefix: str
) -> tuple[str, FrappeSandboxClient]:
    email = f"{prefix}-{_uid()}@sandbox.test"
    password = f"CaPw!{_uid()}"
    admin_client.create_doc(
        "User",
        {
            "email": email,
            "first_name": f"Admin{prefix}",
            "send_welcome_email": 0,
            "new_password": password,
            "role_profiles": [{"role_profile": "Company Admin"}],
        },
    )
    cleanup.track_doc("User", email)
    client = cleanup.track_client(admin_client.new_session_for(email, password))
    return email, client


def _create_worker(
    admin_client: FrappeSandboxClient,
    ca_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    prefix: str,
) -> tuple[str, FrappeSandboxClient]:
    token = _uid()
    email = f"{prefix}-{token}@sandbox.test"
    password = f"WkPw!{token}"
    emp = ca_client.create_doc(
        "Employee",
        {
            "first_name": f"Worker{token}",
            "gender": "Other",
            "date_of_birth": "1993-04-12",
            "date_of_joining": "2026-01-10",
            "company": company,
            "status": "Active",
            "create_user_permission": 0,
        },
    )
    emp_name = _as_str(emp["name"])
    cleanup.track_doc("Employee", emp_name)
    invited = ca_client.call_method(
        "erpnext.setup.doctype.employee.employee.create_user",
        json_body={"employee": emp_name, "email": email, "create_user_permission": 0},
    )
    assert invited.status_code == 200, invited.text[:400]
    cleanup.track_doc("User", email)
    admin_client.update_doc("User", email, {"new_password": password})
    client = cleanup.track_client(admin_client.new_session_for(email, password))
    return email, client


def _create_second_company(
    admin_client: FrappeSandboxClient, cleanup: CleanupTracker, *, first_company: str, name: str, abbr: str
) -> str:
    first = admin_client.get_doc("Company", first_company)
    admin_client.create_doc(
        "Company",
        {
            "company_name": name,
            "abbr": abbr,
            "default_currency": _as_str(first.get("default_currency")) or "EUR",
            "country": _as_str(first.get("country")) or "Netherlands",
        },
    )
    cleanup.track_doc("Company", name)

    def _cleanup_claim_accounts() -> None:
        for row in admin_client.list_docs("Expense Claim Type", fields=["name"]):
            ect_name = _as_str(row.get("name"))
            if not ect_name:
                continue
            accounts = _as_dict_list(admin_client.get_doc("Expense Claim Type", ect_name).get("accounts"))
            filtered = [acct for acct in accounts if _as_str(acct.get("company")) != name]
            if len(filtered) != len(accounts):
                admin_client.update_doc("Expense Claim Type", ect_name, {"accounts": filtered})

    cleanup.track_restore(_cleanup_claim_accounts)
    return name


def _create_party_and_item(
    client: FrappeSandboxClient,
    records: CleanupTracker,
    *,
    token: str,
    is_stock_item: int = 0,
    item_cleanup: CleanupTracker | None = None,
) -> tuple[str, str, str]:
    supplier = _as_str(
        client.create_doc("Supplier", {"supplier_name": f"ExtInv Supplier {token}", "supplier_type": "Company"})["name"]
    )
    records.track_doc("Supplier", supplier)
    customer = _as_str(
        client.create_doc("Customer", {"customer_name": f"ExtInv Customer {token}", "customer_type": "Company"})["name"]
    )
    records.track_doc("Customer", customer)
    item = _as_str(
        client.create_doc(
            "Item",
            {
                "item_code": f"EXTINV-ITEM-{token}",
                "item_group": "Services" if not is_stock_item else "Raw Material",
                "stock_uom": "Nos",
                "is_stock_item": is_stock_item,
            },
        )["name"]
    )
    (item_cleanup or records).track_doc("Item", item)
    return supplier, customer, item


def _ensure_fiscal_years(admin_client: FrappeSandboxClient, company: str, years: tuple[int, ...]) -> None:
    """Ensure fiscal years exist for cross-year invoice identity tests."""
    for year in years:
        year_name = str(year)
        existing = admin_client.list_docs("Fiscal Year", filters={"year": year_name}, fields=["name"])
        if existing:
            continue
        admin_client.create_doc(
            "Fiscal Year",
            {
                "year": year_name,
                "year_start_date": f"{year}-01-01",
                "year_end_date": f"{year}-12-31",
                "companies": [{"company": company}],
            },
        )


def _today_str(offset_days: int = 0) -> str:
    return (date.today() + timedelta(days=offset_days)).isoformat()


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII1")
def test_repeated_supplier_invoice_arrival_is_refused_against_existing_booking(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII1: Repeated supplier invoice arrival collides across spacing, case, and posting-year rollover."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii1")
    supplier, _, item = _create_party_and_item(ca, records, token=token)
    _ensure_fiscal_years(admin_client, company, (2026, 2027))

    # Missing bill_date when bill_no is set must be refused so dated/undated arrivals cannot split keys.
    undated = ca.create_doc_response(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": "2026-12-28",
            "due_date": "2027-01-27",
            "bill_no": f"SUP-{token}  01",
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 100}],
        },
    )
    assert undated.status_code == 417, undated.text[:400]

    first = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": "2026-12-28",
            "due_date": "2027-01-27",
            "bill_no": f"SUP-{token}  01",
            "bill_date": "2026-12-28",
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 100}],
        },
    )
    first_name = _as_str(first["name"])
    records.track_doc("Purchase Invoice", first_name)
    submitted = ca.submit_doc_response("Purchase Invoice", first_name)
    assert submitted.status_code == 200, submitted.text[:400]

    replay = ca.create_doc_response(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": "2027-01-05",
            "due_date": "2027-02-04",
            "bill_no": f"  sup-{token.lower()} 01 ",
            "bill_date": "2026-12-28",
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 100}],
        },
    )
    assert replay.status_code == 409, replay.text[:400]
    assert first_name in replay.text
    active = ca.list_docs(
        "Purchase Invoice",
        filters={"supplier": supplier, "docstatus": ["<", 2]},
        fields=["name"],
    )
    assert [_as_str(row["name"]) for row in active] == [first_name]


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII2")
def test_repeated_external_customer_invoice_collides_across_channels_and_customers(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII2: Repeated external Sales Invoice identity collides even under a second customer, keeping po_no intact."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii2")
    _, customer_a, item = _create_party_and_item(ca, records, token=token)
    customer_b = _as_str(
        ca.create_doc("Customer", {"customer_name": f"ExtInv Customer B {token}", "customer_type": "Company"})["name"]
    )
    records.track_doc("Customer", customer_b)
    today = _today_str()

    # Missing external_invoice_date when external_invoice_no is set is refused.
    undated = ca.create_doc_response(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer_a,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"FT 2026/{token}",
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 150}],
        },
    )
    assert undated.status_code == 417, undated.text[:400]

    first = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer_a,
            "po_no": f"CUST-PO-{token}",
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"FT  2026/{token}",
            "external_invoice_date": "2026-06-15",
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 150}],
        },
    )
    first_name = _as_str(first["name"])
    records.track_doc("Sales Invoice", first_name)

    conflict = ca.create_doc_response(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer_b,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f" ft 2026/{token.lower()} ",
            "external_invoice_date": "2026-06-20",
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 150}],
        },
    )
    assert conflict.status_code == 409, conflict.text[:400]
    assert first_name in conflict.text

    stored = ca.get_doc("Sales Invoice", first_name)
    assert _as_str(stored.get("customer")) == customer_a
    assert _as_str(stored.get("po_no")) == f"CUST-PO-{token}"
    active = ca.list_docs(
        "Sales Invoice",
        filters={"company": company, "external_invoice_no": f"FT  2026/{token}", "docstatus": ["<", 2]},
        fields=["name"],
    )
    assert [_as_str(row["name"]) for row in active] == [first_name]


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII3")
def test_cancel_and_discard_release_identity_while_credits_stay_independent(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII3: Cancel/discard release external_invoice_key for amendment; returns stay independent."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii3")
    supplier, customer, item = _create_party_and_item(ca, records, token=token)
    today = _today_str()

    pi = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": f"PI-{token}",
            "bill_date": today,
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 4, "rate": 50}],
        },
    )
    pi_name = _as_str(pi["name"])
    records.track_doc("Purchase Invoice", pi_name)
    assert ca.submit_doc_response("Purchase Invoice", pi_name).status_code == 200

    # Mapped debit note must not inherit bill_no (no_copy=1) and must allow multiple partial credits,
    # including one reusing the original bill_no under is_return=1.
    mapped_resp = ca.call_method(
        "erpnext.accounts.doctype.purchase_invoice.purchase_invoice.make_debit_note",
        json_body={"source_name": pi_name},
    )
    assert mapped_resp.status_code == 200, mapped_resp.text[:400]
    mapped_dn = mapped_resp.json()["message"]
    assert not mapped_dn.get("bill_no"), f"expected bill_no cleared by no_copy, got {mapped_dn.get('bill_no')!r}"

    dn_payload_1 = dict(mapped_dn)
    dn_payload_1["bill_no"] = f"DN-{token}-1"
    dn_payload_1["bill_date"] = today
    dn_payload_1["items"][0]["qty"] = -1
    dn_1 = ca.create_doc("Purchase Invoice", dn_payload_1)
    dn_1_name = _as_str(dn_1["name"])
    records.track_doc("Purchase Invoice", dn_1_name)

    dn_payload_2 = dict(mapped_dn)
    dn_payload_2["bill_no"] = f"PI-{token}"
    dn_payload_2["bill_date"] = today
    dn_payload_2["items"][0]["qty"] = -1
    dn_2 = ca.create_doc("Purchase Invoice", dn_payload_2)
    dn_2_name = _as_str(dn_2["name"])
    records.track_doc("Purchase Invoice", dn_2_name)

    # Remove draft debit notes so original invoice can cancel cleanly and be amended.
    ca.delete_doc("Purchase Invoice", dn_1_name)
    ca.delete_doc("Purchase Invoice", dn_2_name)

    cancelled = ca.cancel_doc_response("Purchase Invoice", pi_name)
    assert cancelled.status_code == 200, cancelled.text[:400]
    cancelled_doc = ca.get_doc("Purchase Invoice", pi_name)
    assert _as_int(cancelled_doc.get("docstatus")) == 2
    assert _as_str(cancelled_doc.get("bill_no")) == f"PI-{token}"
    assert not cancelled_doc.get("external_invoice_key")

    amended = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "amended_from": pi_name,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": f"PI-{token}",
            "bill_date": today,
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 4, "rate": 50}],
        },
    )
    amended_name = _as_str(amended["name"])
    records.track_doc("Purchase Invoice", amended_name)
    assert _as_str(amended.get("external_invoice_key"))

    # Draft discard on Sales Invoice must also clear external_invoice_key so a replacement can claim it.
    si_draft = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"SI-DISC-{token}",
            "external_invoice_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 80}],
        },
    )
    si_draft_name = _as_str(si_draft["name"])
    records.track_doc("Sales Invoice", si_draft_name)
    discarded = ca.call_method(
        "run_doc_method",
        json_body={"dt": "Sales Invoice", "dn": si_draft_name, "method": "discard"},
    )
    assert discarded.status_code == 200, discarded.text[:400]
    discarded_doc = ca.get_doc("Sales Invoice", si_draft_name)
    assert _as_int(discarded_doc.get("docstatus")) == 2
    assert _as_str(discarded_doc.get("external_invoice_no")) == f"SI-DISC-{token}"
    assert not discarded_doc.get("external_invoice_key")

    si_replacement = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"SI-DISC-{token}",
            "external_invoice_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 80}],
        },
    )
    records.track_doc("Sales Invoice", _as_str(si_replacement["name"]))
    assert _as_str(si_replacement.get("external_invoice_key"))


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII4")
def test_submitted_sales_invoice_accepts_external_identity_once_and_locks_it(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII4: Submitted Sales Invoice allows one-time external identity fill, then locks it."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii4")
    _, customer, item = _create_party_and_item(ca, records, token=token)
    today = _today_str()

    si = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 200}],
        },
    )
    si_name = _as_str(si["name"])
    records.track_doc("Sales Invoice", si_name)
    assert ca.submit_doc_response("Sales Invoice", si_name).status_code == 200

    # Setting external_invoice_no without external_invoice_date after submit is refused.
    missing_date = ca.update_doc_response("Sales Invoice", si_name, {"external_invoice_no": f"POST-SI-{token}"})
    assert missing_date.status_code == 417, missing_date.text[:400]

    # First assignment with number and date succeeds and sets the key.
    filled = ca.update_doc(
        "Sales Invoice",
        si_name,
        {"external_invoice_no": f"POST-SI-{token}", "external_invoice_date": today},
    )
    assert _as_str(filled.get("external_invoice_no")) == f"POST-SI-{token}"
    assert _as_str(filled.get("external_invoice_key"))

    # A second invoice carrying the same identity is now refused.
    dup = ca.create_doc_response(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"post-si-{token}",
            "external_invoice_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 200}],
        },
    )
    assert dup.status_code == 409, dup.text[:400]
    assert si_name in dup.text

    # Modifying or clearing the external number or date after assignment is refused.
    changed_no = ca.update_doc_response("Sales Invoice", si_name, {"external_invoice_no": f"POST-SI-{token}-ALT"})
    assert changed_no.status_code == 417, changed_no.text[:400]

    cleared_no = ca.update_doc_response("Sales Invoice", si_name, {"external_invoice_no": ""})
    assert cleared_no.status_code == 417, cleared_no.text[:400]

    changed_date = ca.update_doc_response("Sales Invoice", si_name, {"external_invoice_date": _today_str(1)})
    assert changed_date.status_code == 417, changed_date.text[:400]


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII5")
def test_ordinary_unnumbered_and_distinct_external_invoices_remain_unrestricted(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII5: Ordinary unnumbered invoices and distinct scopes save without false collisions."""
    company_a = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    company_b = _create_second_company(
        admin_client, cleanup, first_company=company_a, name=f"ExtInv Co {token}", abbr=f"E{token[:4].upper()}"
    )
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii5")
    supplier_a, customer, item = _create_party_and_item(ca, records, token=token)
    supplier_b = _as_str(
        ca.create_doc("Supplier", {"supplier_name": f"ExtInv Supplier B {token}", "supplier_type": "Company"})["name"]
    )
    records.track_doc("Supplier", supplier_b)
    _ensure_fiscal_years(admin_client, company_a, (2026, 2027))
    _ensure_fiscal_years(admin_client, company_b, (2026, 2027))

    # Two unnumbered Purchase Invoices and two unnumbered Sales Invoices succeed.
    for _ in range(2):
        pi = ca.create_doc(
            "Purchase Invoice",
            {
                "company": company_a,
                "supplier": supplier_a,
                "set_posting_time": 1,
                "posting_date": "2026-05-01",
                "due_date": "2026-05-31",
                "items": [{"item_code": item, "qty": 1, "rate": 25}],
            },
        )
        records.track_doc("Purchase Invoice", _as_str(pi["name"]))
        assert not pi.get("external_invoice_key")

        si = ca.create_doc(
            "Sales Invoice",
            {
                "company": company_a,
                "customer": customer,
                "set_posting_time": 1,
                "posting_date": "2026-05-01",
                "due_date": "2026-05-31",
                "items": [{"item_code": item, "qty": 1, "rate": 40}],
            },
        )
        records.track_doc("Sales Invoice", _as_str(si["name"]))
        assert not si.get("external_invoice_key")

    # Purchase scope: same number under another supplier or another issue year succeeds,
    # while same supplier + year under a second company collides.
    shared_pi_no = f"SEQ-{token}"
    pi_a_2026 = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company_a,
            "supplier": supplier_a,
            "set_posting_time": 1,
            "posting_date": "2026-05-01",
            "due_date": "2026-05-31",
            "bill_no": shared_pi_no,
            "bill_date": "2026-05-01",
            "items": [{"item_code": item, "qty": 1, "rate": 25}],
        },
    )
    records.track_doc("Purchase Invoice", _as_str(pi_a_2026["name"]))

    pi_b_2026 = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company_a,
            "supplier": supplier_b,
            "set_posting_time": 1,
            "posting_date": "2026-05-01",
            "due_date": "2026-05-31",
            "bill_no": shared_pi_no,
            "bill_date": "2026-05-01",
            "items": [{"item_code": item, "qty": 1, "rate": 25}],
        },
    )
    records.track_doc("Purchase Invoice", _as_str(pi_b_2026["name"]))

    pi_a_2027 = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company_a,
            "supplier": supplier_a,
            "set_posting_time": 1,
            "posting_date": "2027-01-10",
            "due_date": "2027-02-09",
            "bill_no": shared_pi_no,
            "bill_date": "2027-01-10",
            "items": [{"item_code": item, "qty": 1, "rate": 25}],
        },
    )
    records.track_doc("Purchase Invoice", _as_str(pi_a_2027["name"]))

    cross_company_pi = ca.create_doc_response(
        "Purchase Invoice",
        {
            "company": company_b,
            "supplier": supplier_a,
            "set_posting_time": 1,
            "posting_date": "2026-05-01",
            "due_date": "2026-05-31",
            "bill_no": shared_pi_no,
            "bill_date": "2026-05-01",
            "items": [{"item_code": item, "qty": 1, "rate": 25}],
        },
    )
    assert cross_company_pi.status_code == 409, cross_company_pi.text[:400]

    # Sales scope: same number under a second company or another issue year succeeds.
    shared_si_no = f"INV-{token}"
    for owner_company, issue_date in ((company_a, "2026-05-01"), (company_b, "2026-05-01"), (company_a, "2027-01-10")):
        si = ca.create_doc(
            "Sales Invoice",
            {
                "company": owner_company,
                "customer": customer,
                "set_posting_time": 1,
                "posting_date": issue_date,
                "due_date": issue_date,
                "external_invoice_no": shared_si_no,
                "external_invoice_date": issue_date,
                "items": [{"item_code": item, "qty": 1, "rate": 40}],
            },
        )
        records.track_doc("Sales Invoice", _as_str(si["name"]))


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-EII6")
def test_worker_logins_remain_barred_from_external_invoice_identity(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-EII6: Worker logins receive 403 on Purchase Invoice and Sales Invoice reads and writes."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="eii6ca")
    _, worker = _create_worker(admin_client, ca, cleanup, company=company, prefix="eii6wk")
    supplier, customer, item = _create_party_and_item(ca, records, token=token)
    today = _today_str()

    pi = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": f"WK-PI-{token}",
            "bill_date": today,
            "items": [{"item_code": item, "qty": 1, "rate": 30}],
        },
    )
    pi_name = _as_str(pi["name"])
    records.track_doc("Purchase Invoice", pi_name)

    si = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"WK-SI-{token}",
            "external_invoice_date": today,
            "items": [{"item_code": item, "qty": 1, "rate": 60}],
        },
    )
    si_name = _as_str(si["name"])
    records.track_doc("Sales Invoice", si_name)

    for doctype, name in (("Purchase Invoice", pi_name), ("Sales Invoice", si_name)):
        assert worker.list_docs_response(doctype).status_code == 403
        assert worker.get_doc_response(doctype, name).status_code == 403

    assert (
        worker.create_doc_response(
            "Purchase Invoice",
            {
                "company": company,
                "supplier": supplier,
                "bill_no": f"WK-TRY-{token}",
                "bill_date": today,
                "items": [{"item_code": item, "qty": 1, "rate": 10}],
            },
        ).status_code
        == 403
    )
    assert (
        worker.create_doc_response(
            "Sales Invoice",
            {
                "company": company,
                "customer": customer,
                "external_invoice_no": f"WK-TRY-{token}",
                "external_invoice_date": today,
                "items": [{"item_code": item, "qty": 1, "rate": 10}],
            },
        ).status_code
        == 403
    )


def _exercise_concurrent_race(
    admin_client: FrappeSandboxClient,
    ca_client: FrappeSandboxClient,
    records: CleanupTracker,
    *,
    doctype: str,
    payload: JsonObject,
    filter_field: str,
    filter_value: str,
) -> None:
    """Hold one uncommitted insert in MariaDB, fire a second REST insert, commit the first, assert one row."""
    # Insert the holder with an explicit unique `set_name` so `Document.set_new_name()` skips
    # `getseries()` (`tabSeries ... FOR UPDATE`) while still running `validate()` and `db_insert()`.
    # The second REST request then acquires its own naming series, passes `validate()` against the
    # uncommitted snapshot, and blocks directly on InnoDB's `external_invoice_key` UNIQUE index lock.
    holder_set_name = f"RACE-HOLD-{filter_value}"
    hold_script = (
        "import json, sys, frappe\n"
        "frappe.init(sys.argv[1], sites_path='/home/frappe/frappe-bench/sites')\n"
        "frappe.connect()\n"
        "payload = json.loads(sys.argv[2])\n"
        "doc = frappe.get_doc(payload)\n"
        "doc.insert(set_name=sys.argv[3])\n"
        "print(json.dumps({'status': 'HOLDING', 'name': doc.name}), flush=True)\n"
        "sys.stdin.readline()\n"
        "frappe.db.commit()\n"
        "print(json.dumps({'status': 'COMMITTED', 'name': doc.name}), flush=True)\n"
    )
    doc_payload: JsonObject = {"doctype": doctype, **payload}
    proc = subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            admin_client.config.bench_container,
            "/home/frappe/frappe-bench/env/bin/python",
            "-c",
            hold_script,
            admin_client.config.site,
            json.dumps(doc_payload),
            holder_set_name,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    rest_result: list[requests.Response] = []
    rest_errors: list[BaseException] = []
    holder_name = ""
    try:
        assert proc.stdout is not None and proc.stdin is not None
        line = proc.stdout.readline()
        assert line, f"holder exited early: {proc.stderr.read() if proc.stderr else ''}"
        event = json.loads(line)
        assert event["status"] == "HOLDING"
        holder_name = str(event["name"])
        records.track_doc(doctype, holder_name)

        def _fire_second() -> None:
            try:
                rest_result.append(ca_client.create_doc_response(doctype, payload))
            except BaseException as exc:  # noqa: BLE001 — capture thread failure for main test assertion
                rest_errors.append(exc)

        thread = threading.Thread(target=_fire_second, daemon=True)
        thread.start()

        # Poll MariaDB processlist case-insensitively until the second REST request reaches
        # `INSERT INTO `tab<doctype>`` and blocks on InnoDB's `external_invoice_key` UNIQUE index lock.
        table = f"tab{doctype}"
        wait_script = (
            "import json, sys, frappe\n"
            "prefix = 'insert into `' + sys.argv[2].lower() + '`'\n"
            "rows = frappe.db.sql('SHOW FULL PROCESSLIST', as_dict=True)\n"
            "waiting = [r for r in rows if (r.get('Info') or '').lstrip().lower().startswith(prefix)]\n"
            "print(json.dumps(len(waiting)))\n"
        )
        observed_insert_wait = False
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and thread.is_alive():
            count = int(admin_client.run_site_python(wait_script, table).strip() or "0")
            if count > 0:
                observed_insert_wait = True
                break
            time.sleep(0.05)

        assert observed_insert_wait, (
            f"second REST insert into `{table}` never blocked on InnoDB unique-index lock within 30s "
            f"(thread_alive={thread.is_alive()}, errors={rest_errors}, "
            f"statuses={[resp.status_code for resp in rest_result]})"
        )

        proc.stdin.write("commit\n")
        proc.stdin.flush()
        committed_line = proc.stdout.readline()
        assert committed_line, f"holder failed to commit: {proc.stderr.read() if proc.stderr else ''}"
        assert json.loads(committed_line)["status"] == "COMMITTED"
        thread.join(timeout=60)
        assert not thread.is_alive(), "concurrent REST insert did not complete after holder committed"
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=15)

    assert not rest_errors, f"concurrent REST thread raised: {rest_errors[0]}"
    assert len(rest_result) == 1
    second_resp = rest_result[0]
    assert second_resp.status_code >= 400, (
        f"expected DB unique index to reject concurrent {doctype} insert, got HTTP {second_resp.status_code}: "
        f"{second_resp.text[:400]}"
    )
    assert "already exists in" not in second_resp.text, (
        f"expected DB unique-index rejection rather than Python validate() refusal: {second_resp.text[:400]}"
    )

    active = ca_client.list_docs(
        doctype,
        filters={filter_field: filter_value, "docstatus": ["<", 2]},
        fields=["name"],
    )
    assert [_as_str(row["name"]) for row in active] == [holder_name]


@pytest.mark.integration
def test_concurrent_external_invoice_arrival_blocked_by_database_unique_index(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """Forced MariaDB transaction overlap proves the DB unique index prevents duplicate inserts in both directions."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="race")
    supplier, customer, item = _create_party_and_item(ca, records, token=token)
    today = _today_str()

    pi_no = f"RACE-PI-{token}"
    _exercise_concurrent_race(
        admin_client,
        ca,
        records,
        doctype="Purchase Invoice",
        payload={
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": pi_no,
            "bill_date": today,
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 75}],
        },
        filter_field="bill_no",
        filter_value=pi_no,
    )

    si_no = f"RACE-SI-{token}"
    _exercise_concurrent_race(
        admin_client,
        ca,
        records,
        doctype="Sales Invoice",
        payload={
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": si_no,
            "external_invoice_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": item, "qty": 1, "rate": 95}],
        },
        filter_field="external_invoice_no",
        filter_value=si_no,
    )


@pytest.mark.integration
def test_legacy_unkeyed_purchase_invoice_blocks_duplicate_and_forged_key_is_ignored(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """Pre-upgrade unkeyed Purchase Invoices (dated and undated) still block duplicates; forged keys are ignored."""
    company = admin_client.config.company
    token = _uid()
    records = _ledger_cleanup(admin_client, cleanup)
    _, ca = _create_company_admin(admin_client, cleanup, prefix="legacy")
    supplier, customer, item = _create_party_and_item(ca, records, token=token)
    today = _today_str()

    # Create two Purchase Invoices, then clear their keys (and one bill_date) directly in DB to simulate pre-upgrade rows.
    dated_legacy = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": f"LEG-D-{token}",
            "bill_date": today,
            "external_invoice_key": "forged-caller-key-pi",
            "items": [{"item_code": item, "qty": 1, "rate": 50}],
        },
    )
    dated_name = _as_str(dated_legacy["name"])
    records.track_doc("Purchase Invoice", dated_name)
    assert _as_str(dated_legacy.get("external_invoice_key")) != "forged-caller-key-pi"
    assert len(_as_str(dated_legacy.get("external_invoice_key"))) == 64

    undated_legacy = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "bill_no": f"LEG-U-{token}",
            "bill_date": today,
            "items": [{"item_code": item, "qty": 1, "rate": 50}],
        },
    )
    undated_name = _as_str(undated_legacy["name"])
    records.track_doc("Purchase Invoice", undated_name)

    admin_client.run_site_python(
        "frappe.db.set_value('Purchase Invoice', sys.argv[2], 'external_invoice_key', None, update_modified=False)\n"
        "frappe.db.set_value('Purchase Invoice', sys.argv[3], {'external_invoice_key': None, 'bill_date': None}, "
        "update_modified=False)\n"
        "frappe.db.commit()\n",
        dated_name,
        undated_name,
    )

    for expected_name, bill_no in ((dated_name, f"leg-d-{token}"), (undated_name, f"leg-u-{token}")):
        blocked = ca.create_doc_response(
            "Purchase Invoice",
            {
                "company": company,
                "supplier": supplier,
                "set_posting_time": 1,
                "posting_date": today,
                "due_date": today,
                "bill_no": bill_no,
                "bill_date": today,
                "items": [{"item_code": item, "qty": 1, "rate": 50}],
            },
        )
        assert blocked.status_code == 409, blocked.text[:400]
        assert expected_name in blocked.text

    # Forged key on Sales Invoice is also overwritten with the derived 64-char SHA-256 key.
    si = ca.create_doc(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": today,
            "external_invoice_no": f"FORGE-SI-{token}",
            "external_invoice_date": today,
            "external_invoice_key": "forged-caller-key-si",
            "items": [{"item_code": item, "qty": 1, "rate": 60}],
        },
    )
    records.track_doc("Sales Invoice", _as_str(si["name"]))
    assert _as_str(si.get("external_invoice_key")) != "forged-caller-key-si"
    assert len(_as_str(si.get("external_invoice_key"))) == 64


@pytest.mark.integration
def test_synthetic_external_purchase_and_sales_reconciliation_flows(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """Prove both directions end-to-end: invoice-before-receipt, pickup, multi-Project combined sales, conflicts, credits."""
    company = admin_client.config.company
    token = _uid()
    stock_item_ref: list[str] = []

    def _cleanup_item_reposts() -> None:
        # Cancelling a submitted Purchase Receipt creates a submitted item-based Repost Item Valuation
        # whose voucher_no is unset; mark it Skipped, cancel it, and delete it so Item deletion succeeds.
        if not stock_item_ref:
            return
        admin_client.run_site_python(
            "import sys, frappe\n"
            "for name in frappe.get_all('Repost Item Valuation', filters={'item_code': sys.argv[2]}, pluck='name'):\n"
            "    doc = frappe.get_doc('Repost Item Valuation', name)\n"
            "    if doc.docstatus == 1:\n"
            "        doc.db_set('status', 'Skipped', update_modified=False)\n"
            "        doc.reload()\n"
            "        doc.flags.ignore_permissions = True\n"
            "        doc.cancel()\n"
            "    frappe.delete_doc('Repost Item Valuation', name, force=True, ignore_permissions=True)\n"
            "frappe.db.commit()\n",
            stock_item_ref[0],
        )

    # Register before _ledger_cleanup so LIFO runs voucher cleanup first, then repost cleanup, then Item deletion.
    cleanup.track_restore(_cleanup_item_reposts)
    records = _ledger_cleanup(admin_client, cleanup)
    ca_email, ca = _create_company_admin(admin_client, cleanup, prefix="flow")
    supplier, customer, stock_item = _create_party_and_item(
        ca, records, token=token, is_stock_item=1, item_cleanup=cleanup
    )
    stock_item_ref.append(stock_item)
    service_item = _as_str(
        ca.create_doc(
            "Item",
            {
                "item_code": f"EXTINV-SVC-{token}",
                "item_group": "Services",
                "stock_uom": "Nos",
                "is_stock_item": 0,
            },
        )["name"]
    )
    records.track_doc("Item", service_item)
    warehouse = _as_str(
        ca.list_docs("Warehouse", filters={"company": company, "is_group": 0}, fields=["name"], limit=1)[0]["name"]
    )
    today = _today_str()

    project_a = _as_str(
        ca.create_doc(
            "Project",
            {
                "project_name": f"ExtInv Job A {token}",
                "company": company,
                "customer": customer,
                "expected_start_date": today,
                "expected_end_date": _today_str(14),
            },
        )["name"]
    )
    records.track_doc("Project", project_a)
    project_b = _as_str(
        ca.create_doc(
            "Project",
            {
                "project_name": f"ExtInv Job B {token}",
                "company": company,
                "customer": customer,
                "expected_start_date": today,
                "expected_end_date": _today_str(14),
            },
        )["name"]
    )
    records.track_doc("Project", project_b)

    # --- Direction 1: Purchases (invoice before receipt, pickup without order, conflict hold) ---
    po = ca.create_doc(
        "Purchase Order",
        {
            "company": company,
            "supplier": supplier,
            "transaction_date": today,
            "schedule_date": _today_str(7),
            "items": [
                {
                    "item_code": stock_item,
                    "qty": 5,
                    "rate": 40,
                    "warehouse": warehouse,
                    "schedule_date": _today_str(7),
                    "project": project_a,
                }
            ],
        },
    )
    po_name = _as_str(po["name"])
    records.track_doc("Purchase Order", po_name)
    assert ca.submit_doc_response("Purchase Order", po_name).status_code == 200

    pi_mapped_resp = ca.call_method(
        "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice",
        json_body={"source_name": po_name},
    )
    assert pi_mapped_resp.status_code == 200, pi_mapped_resp.text[:400]
    pi_payload = dict(pi_mapped_resp.json()["message"])
    pi_payload["set_posting_time"] = 1
    pi_payload["posting_date"] = today
    pi_payload["due_date"] = _today_str(30)
    pi_payload["bill_no"] = f"SUP-FLOW-{token}"
    pi_payload["bill_date"] = today
    pi_payload["update_stock"] = 0
    pi_payload["is_paid"] = 0
    pi = ca.create_doc("Purchase Invoice", pi_payload)
    pi_name = _as_str(pi["name"])
    records.track_doc("Purchase Invoice", pi_name)
    assert ca.submit_doc_response("Purchase Invoice", pi_name).status_code == 200

    # Invoice-before-receipt creates balanced GL entries and zero stock ledger entries.
    pi_gl = admin_client.list_docs(
        "GL Entry",
        filters={"voucher_type": "Purchase Invoice", "voucher_no": pi_name, "is_cancelled": 0},
        fields=["debit", "credit"],
    )
    assert pi_gl
    assert round(sum(_as_float(r["debit"]) for r in pi_gl), 2) == round(sum(_as_float(r["credit"]) for r in pi_gl), 2)
    assert admin_client.count_docs("Stock Ledger Entry", filters={"voucher_no": pi_name}) == 0

    # Receipt arrives later and maps directly from the submitted Purchase Invoice.
    pr_mapped_resp = ca.call_method(
        "erpnext.accounts.doctype.purchase_invoice.purchase_invoice.make_purchase_receipt",
        json_body={"source_name": pi_name},
    )
    assert pr_mapped_resp.status_code == 200, pr_mapped_resp.text[:400]
    pr_payload = dict(pr_mapped_resp.json()["message"])
    pr_payload["set_posting_time"] = 1
    pr_payload["posting_date"] = today
    pr = ca.create_doc("Purchase Receipt", pr_payload)
    pr_name = _as_str(pr["name"])
    records.track_doc("Purchase Receipt", pr_name)
    assert ca.submit_doc_response("Purchase Receipt", pr_name).status_code == 200
    assert admin_client.count_docs("Stock Ledger Entry", filters={"voucher_no": pr_name, "is_cancelled": 0}) == 1

    # Direct pickup without order stays separate from stock and payment.
    pickup_pi = ca.create_doc(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": _today_str(14),
            "bill_no": f"PICKUP-{token}",
            "bill_date": today,
            "update_stock": 0,
            "is_paid": 0,
            "items": [{"item_code": service_item, "qty": 1, "rate": 65, "project": project_a}],
        },
    )
    pickup_name = _as_str(pickup_pi["name"])
    records.track_doc("Purchase Invoice", pickup_name)
    assert ca.submit_doc_response("Purchase Invoice", pickup_name).status_code == 200
    assert admin_client.count_docs("Stock Ledger Entry", filters={"voucher_no": pickup_name}) == 0

    # Conflicting copy under same supplier invoice identity is blocked, logged, and placed on payment hold.
    conflict_pi = ca.create_doc_response(
        "Purchase Invoice",
        {
            "company": company,
            "supplier": supplier,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": _today_str(30),
            "bill_no": f"SUP-FLOW-{token}",
            "bill_date": today,
            "items": [{"item_code": stock_item, "qty": 5, "rate": 99}],
        },
    )
    assert conflict_pi.status_code == 409, conflict_pi.text[:400]
    comment_resp = ca.call_method(
        "frappe.desk.form.utils.add_comment",
        json_body={
            "reference_doctype": "Purchase Invoice",
            "reference_name": pi_name,
            "content": f"Conflicting external copy delivery wh-{token}: grand total differs.",
            "comment_email": ca_email,
            "comment_by": ca_email,
        },
    )
    assert comment_resp.status_code == 200, comment_resp.text[:400]
    conflict_todo = ca.create_doc(
        "ToDo",
        {
            "description": f"Resolve conflicting supplier invoice copy for SUP-FLOW-{token}",
            "allocated_to": ca_email,
            "reference_type": "Purchase Invoice",
            "reference_name": pi_name,
        },
    )
    records.track_doc("ToDo", _as_str(conflict_todo["name"]))
    blocked = ca.call_method(
        "run_doc_method",
        json_body={
            "dt": "Purchase Invoice",
            "dn": pi_name,
            "method": "block_invoice",
            "args": {"release_date": _today_str(10), "hold_comment": f"Conflicting copy {token}"},
        },
    )
    assert blocked.status_code == 200, blocked.text[:400]
    assert _as_int(ca.get_doc("Purchase Invoice", pi_name).get("on_hold")) == 1

    # --- Direction 2: Sales (Quotation -> Sales Orders -> partial & combined external Sales Invoice -> Credit Note) ---
    quotation = ca.create_doc(
        "Quotation",
        {
            "company": company,
            "quotation_to": "Customer",
            "party_name": customer,
            "transaction_date": today,
            "valid_till": _today_str(14),
            "items": [{"item_code": service_item, "qty": 4, "rate": 100}],
        },
    )
    qtn_name = _as_str(quotation["name"])
    records.track_doc("Quotation", qtn_name)
    assert ca.submit_doc_response("Quotation", qtn_name).status_code == 200

    so1_mapped = ca.call_method(
        "erpnext.selling.doctype.quotation.quotation.make_sales_order",
        json_body={"source_name": qtn_name},
    )
    assert so1_mapped.status_code == 200, so1_mapped.text[:400]
    so1_payload = dict(so1_mapped.json()["message"])
    so1_payload["delivery_date"] = _today_str(7)
    so1_payload["po_no"] = f"CPO-{token}-1"
    so1_payload["project"] = None
    so1_payload["items"][0]["project"] = project_a
    so1 = ca.create_doc("Sales Order", so1_payload)
    so1_name = _as_str(so1["name"])
    records.track_doc("Sales Order", so1_name)
    assert ca.submit_doc_response("Sales Order", so1_name).status_code == 200

    so2 = ca.create_doc(
        "Sales Order",
        {
            "company": company,
            "customer": customer,
            "transaction_date": today,
            "delivery_date": _today_str(7),
            "po_no": f"CPO-{token}-2",
            "items": [
                {
                    "item_code": service_item,
                    "qty": 2,
                    "rate": 100,
                    "delivery_date": _today_str(7),
                    "project": project_b,
                }
            ],
        },
    )
    so2_name = _as_str(so2["name"])
    records.track_doc("Sales Order", so2_name)
    assert ca.submit_doc_response("Sales Order", so2_name).status_code == 200

    # Combine two independently costed Projects into one externally issued Sales Invoice
    # with partial billing of SO1 (2 of 4), full billing of SO2 (2 of 2), and a blank header Project.
    si_combined_resp = ca.call_method(
        "frappe.model.mapper.map_docs",
        json_body={
            "method": "erpnext.selling.doctype.sales_order.sales_order.make_sales_invoice",
            "source_names": json.dumps([so1_name, so2_name]),
            "target_doc": json.dumps({"doctype": "Sales Invoice"}),
        },
    )
    assert si_combined_resp.status_code == 200, si_combined_resp.text[:400]
    si_payload = dict(si_combined_resp.json()["message"])
    assert len(si_payload["items"]) == 2
    assert not si_payload.get("project")
    assert [_as_str(row.get("project")) for row in _as_dict_list(si_payload.get("items"))] == [project_a, project_b]
    si_payload["items"][0]["qty"] = 2  # Partial billing of SO1 (2 of 4) on project_a; full SO2 (2 of 2) on project_b.
    si_payload["set_posting_time"] = 1
    si_payload["posting_date"] = today
    si_payload["due_date"] = _today_str(30)
    si_payload["external_invoice_no"] = f"EXT-SI-{token}"
    si_payload["external_invoice_date"] = today
    si_payload["update_stock"] = 0
    si_payload["is_pos"] = 0
    si = ca.create_doc("Sales Invoice", si_payload)
    si_name = _as_str(si["name"])
    records.track_doc("Sales Invoice", si_name)
    assert ca.submit_doc_response("Sales Invoice", si_name).status_code == 200

    stored_si = ca.get_doc("Sales Invoice", si_name)
    stored_items = _as_dict_list(stored_si.get("items"))
    assert not stored_si.get("project")
    assert {(_as_str(row.get("sales_order")), _as_str(row.get("project"))) for row in stored_items} == {
        (so1_name, project_a),
        (so2_name, project_b),
    }
    assert all(_as_str(row.get("so_detail")) for row in stored_items)
    assert f"CPO-{token}-1" in _as_str(stored_si.get("po_no"))
    assert _as_str(stored_si.get("external_invoice_no")) == f"EXT-SI-{token}"
    assert admin_client.count_docs("Stock Ledger Entry", filters={"voucher_no": si_name}) == 0
    assert (
        admin_client.count_docs(
            "Payment Entry Reference", filters={"reference_doctype": "Sales Invoice", "reference_name": si_name}
        )
        == 0
    )

    # Replay of the combined multi-Project external invoice identity is refused without creating a duplicate.
    replay_si = ca.create_doc_response(
        "Sales Invoice",
        {
            "company": company,
            "customer": customer,
            "set_posting_time": 1,
            "posting_date": today,
            "due_date": _today_str(30),
            "external_invoice_no": f"  ext-si-{token.lower()}  ",
            "external_invoice_date": today,
            "update_stock": 0,
            "is_pos": 0,
            "items": [{"item_code": service_item, "qty": 2, "rate": 100, "project": project_a}],
        },
    )
    assert replay_si.status_code == 409, replay_si.text[:400]
    assert si_name in replay_si.text
    assert [
        _as_str(row["name"])
        for row in ca.list_docs(
            "Sales Invoice",
            filters={"external_invoice_no": f"EXT-SI-{token}", "docstatus": ["<", 2]},
            fields=["name"],
        )
    ] == [si_name]

    # Verify per-Project income GL allocation on the combined invoice (200 each on project_a and project_b).
    si_project_gl = admin_client.list_docs(
        "GL Entry",
        filters={"voucher_type": "Sales Invoice", "voucher_no": si_name, "is_cancelled": 0, "project": ["is", "set"]},
        fields=["project", "debit", "credit"],
    )
    si_net_by_project: dict[str, float] = {}
    for row in si_project_gl:
        proj = _as_str(row.get("project"))
        si_net_by_project[proj] = si_net_by_project.get(proj, 0.0) + _as_float(row["credit"]) - _as_float(row["debit"])
    assert si_net_by_project.get(project_a) == pytest.approx(200.0)
    assert si_net_by_project.get(project_b) == pytest.approx(200.0)

    # Verify partial billing on SO1 (50%) and full billing on SO2 (100%) and Quotation chain intact.
    so1_after = ca.get_doc("Sales Order", so1_name)
    so2_after = ca.get_doc("Sales Order", so2_name)
    assert _as_float(so1_after.get("per_billed")) == pytest.approx(50.0)
    assert _as_float(so2_after.get("per_billed")) == pytest.approx(100.0)
    assert _as_str(_as_dict_list(so1_after.get("items"))[0].get("prevdoc_docname")) == qtn_name

    # Externally issued customer credit note maps cleanly without copying external_invoice_no,
    # crediting only project_a (-100) while leaving project_b (200) untouched.
    cn_mapped_resp = ca.call_method(
        "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return",
        json_body={"source_name": si_name},
    )
    assert cn_mapped_resp.status_code == 200, cn_mapped_resp.text[:400]
    cn_payload = dict(cn_mapped_resp.json()["message"])
    assert not cn_payload.get("external_invoice_no")
    cn_payload["project"] = None
    cn_project_a_rows = [
        row for row in _as_dict_list(cn_payload.get("items")) if _as_str(row.get("project")) == project_a
    ]
    assert len(cn_project_a_rows) == 1
    cn_row = dict(cn_project_a_rows[0])
    cn_row["qty"] = -1
    cn_payload["items"] = [cn_row]
    cn_payload["set_posting_time"] = 1
    cn_payload["posting_date"] = today
    cn_payload["external_invoice_no"] = f"EXT-CN-{token}"
    cn_payload["external_invoice_date"] = today
    cn_payload["update_stock"] = 0
    cn_payload["is_pos"] = 0
    cn = ca.create_doc("Sales Invoice", cn_payload)
    cn_name = _as_str(cn["name"])
    records.track_doc("Sales Invoice", cn_name)
    assert ca.submit_doc_response("Sales Invoice", cn_name).status_code == 200

    stored_cn = ca.get_doc("Sales Invoice", cn_name)
    assert not stored_cn.get("project")
    assert _as_str(stored_cn.get("return_against")) == si_name
    stored_cn_items = _as_dict_list(stored_cn.get("items"))
    assert len(stored_cn_items) == 1
    assert _as_str(stored_cn_items[0].get("project")) == project_a
    assert _as_str(stored_cn_items[0].get("sales_order")) == so1_name

    cn_gl = admin_client.list_docs(
        "GL Entry",
        filters={"voucher_type": "Sales Invoice", "voucher_no": cn_name, "is_cancelled": 0},
        fields=["project", "debit", "credit"],
    )
    assert cn_gl
    assert round(sum(_as_float(r["debit"]) for r in cn_gl), 2) == round(sum(_as_float(r["credit"]) for r in cn_gl), 2)
    cn_project_rows = [row for row in cn_gl if row.get("project")]
    assert {_as_str(row.get("project")) for row in cn_project_rows} == {project_a}
    cn_net_project_a = sum(_as_float(r["credit"]) - _as_float(r["debit"]) for r in cn_project_rows)
    assert cn_net_project_a == pytest.approx(-100.0)
    assert _as_float(ca.get_doc("Sales Order", so2_name).get("per_billed")) == pytest.approx(100.0)
