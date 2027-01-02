"""Scenario-bound sandbox acceptance tests for field-service sites, equipment, jobs, and migration (UC-FSH1..UC-FSH3)."""

import json
import uuid
from datetime import date, datetime, timedelta

import pytest

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

SPEC_ID = "project/erpnext-ops/spec/feature/site-provisioning/field-service-history"


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, (float, str)) and str(value):
        return int(float(value))
    return 0


def _as_float(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        return float(value)
    return 0.0


def _as_dict(value: object) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items()}


def _as_dict_list(value: object) -> list[JsonObject]:
    if not isinstance(value, list):
        return []
    return [_as_dict(item) for item in value if isinstance(item, dict)]


def _first_doc_name(admin: FrappeSandboxClient, doctype: str, *, filters: object = None) -> str:
    rows = admin.list_docs(doctype, fields=["name"], filters=filters, limit=1)
    if not rows:
        raise RuntimeError(f"sandbox site is missing required master record for {doctype}")
    return _as_str(rows[0]["name"])


def _ensure_sandbox_company(admin: FrappeSandboxClient) -> tuple[str, str]:
    companies = admin.list_docs("Company", fields=["name", "abbr"])
    for company in companies:
        if _as_str(company.get("name")) == admin.config.company:
            return _as_str(company["name"]), _as_str(company["abbr"])
    if companies:
        return _as_str(companies[0]["name"]), _as_str(companies[0]["abbr"])
    raise RuntimeError("sandbox site has no Company configured")


def _active_fiscal_year_date(admin: FrappeSandboxClient, company: str) -> str:
    fiscal_years = admin.list_docs("Fiscal Year", fields=["name", "year_start_date"], filters={"disabled": 0})
    for row in fiscal_years:
        fy_name = _as_str(row.get("name"))
        if not fy_name:
            continue
        fy_doc = admin.get_doc("Fiscal Year", fy_name)
        fy_companies = {_as_str(entry.get("company")) for entry in _as_dict_list(fy_doc.get("companies"))}
        fy_companies.discard("")
        if not fy_companies or company in fy_companies:
            start_date = _as_str(fy_doc.get("year_start_date"))
            if start_date:
                return start_date
    return date.today().isoformat()


def _create_company_admin(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    prefix: str,
    password: str,
) -> tuple[str, FrappeSandboxClient]:
    email = f"{prefix}-{_uid()}@sandbox.test"
    admin.create_doc(
        "User",
        {
            "email": email,
            "first_name": prefix.title(),
            "send_welcome_email": 0,
            "enabled": 1,
            "user_type": "System User",
            "new_password": password,
            "role_profiles": [{"role_profile": "Company Admin"}],
        },
    )
    cleanup.track_doc("User", email)
    client = cleanup.track_client(admin.new_session_for(email, password))
    return email, client


def _create_worker(
    admin: FrappeSandboxClient,
    company_admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    prefix: str,
    password: str,
) -> tuple[str, str, FrappeSandboxClient]:
    token = _uid()
    email = f"{prefix}-{token}@sandbox.test"
    emp = company_admin.create_doc(
        "Employee",
        {
            "first_name": f"{prefix.title()}{token}",
            "gender": _first_doc_name(admin, "Gender"),
            "date_of_birth": "1991-04-12",
            "date_of_joining": "2026-01-10",
            "company": company,
            "status": "Active",
        },
    )
    emp_name = _as_str(emp["name"])
    cleanup.track_doc("Employee", emp_name)
    resp = company_admin.call_method(
        "erpnext.setup.doctype.employee.employee.create_user",
        json_body={"employee": emp_name, "email": email, "create_user_permission": 0},
    )
    assert resp.status_code == 200, f"create_user failed ({resp.status_code}): {resp.text[:400]}"
    cleanup.track_doc("User", email)
    admin.update_doc("User", email, {"new_password": password, "send_welcome_email": 0})
    worker_client = cleanup.track_client(admin.new_session_for(email, password))
    return emp_name, email, worker_client


def _create_customer(
    admin: FrappeSandboxClient,
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    label: str,
    extra: JsonObject | None = None,
) -> str:
    payload: JsonObject = {
        "customer_name": label,
        "customer_type": "Company",
        "customer_group": _first_doc_name(admin, "Customer Group", filters={"is_group": 0}),
        "territory": _first_doc_name(admin, "Territory", filters={"is_group": 0}),
    }
    if extra:
        payload.update(extra)
    doc = client.create_doc("Customer", payload)
    name = _as_str(doc["name"])
    cleanup.track_doc("Customer", name)
    return name


def _create_address(
    admin: FrappeSandboxClient,
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    title: str,
    address_type: str,
    line1: str,
    city: str,
    link_doctype: str,
    link_name: str,
    extra: JsonObject | None = None,
) -> str:
    payload: JsonObject = {
        "address_title": title,
        "address_type": address_type,
        "address_line1": line1,
        "city": city,
        "country": _first_doc_name(admin, "Country"),
        "links": [{"link_doctype": link_doctype, "link_name": link_name}],
    }
    if extra:
        payload.update(extra)
    doc = client.create_doc("Address", payload)
    name = _as_str(doc["name"])
    cleanup.track_doc("Address", name)
    return name


def _create_item(
    admin: FrappeSandboxClient,
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    code: str,
    is_stock_item: int,
    has_serial_no: int = 0,
    valuation_rate: float = 0.0,
) -> str:
    payload: JsonObject = {
        "item_code": code,
        "item_name": code,
        "item_group": _first_doc_name(admin, "Item Group", filters={"is_group": 0}),
        "stock_uom": _first_doc_name(admin, "UOM"),
        "is_stock_item": is_stock_item,
        "has_serial_no": has_serial_no,
    }
    if valuation_rate:
        payload["valuation_rate"] = valuation_rate
    doc = client.create_doc("Item", payload)
    name = _as_str(doc["name"])
    cleanup.track_doc("Item", name)
    return name


def _create_submitted_sales_order(
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    customer: str,
    transaction_date: str,
    delivery_date: str,
    items: list[JsonObject],
) -> str:
    so = client.create_doc(
        "Sales Order",
        {
            "company": company,
            "customer": customer,
            "transaction_date": transaction_date,
            "delivery_date": delivery_date,
            "items": items,
        },
    )
    so_name = _as_str(so["name"])
    cleanup.track_doc("Sales Order", so_name)
    submit_resp = client.submit_doc_response("Sales Order", so_name)
    assert submit_resp.status_code == 200, f"Sales Order submit failed: {submit_resp.text[:400]}"
    return so_name


def _create_activity_type(
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    name: str,
    billing_rate: float,
    costing_rate: float,
) -> str:
    doc = client.create_doc(
        "Activity Type",
        {"activity_type": name, "billing_rate": billing_rate, "costing_rate": costing_rate},
    )
    activity_name = _as_str(doc["name"])
    cleanup.track_doc("Activity Type", activity_name)
    return activity_name


def _submit_timesheet(
    client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    employee: str,
    project: str,
    task: str | None,
    activity_type: str,
    from_time: str,
    hours: float,
    is_billable: int = 1,
) -> str:
    row: JsonObject = {
        "activity_type": activity_type,
        "from_time": from_time,
        "hours": hours,
        "project": project,
        "is_billable": is_billable,
    }
    if task is not None:
        row["task"] = task
    ts = client.create_doc(
        "Timesheet",
        {"company": company, "employee": employee, "parent_project": project, "time_logs": [row]},
    )
    ts_name = _as_str(ts["name"])
    cleanup.track_doc("Timesheet", ts_name)
    submit_resp = client.submit_doc_response("Timesheet", ts_name)
    assert submit_resp.status_code == 200, f"Timesheet submit failed: {submit_resp.text[:400]}"
    return ts_name


def _purge_sandbox_stock_entries(
    admin: FrappeSandboxClient,
    *,
    vouchers: list[str],
    item_code: str,
) -> None:
    """Remove submitted sandbox Stock Entry vouchers and their ledger/bin rows so the zero-SLE/GL session check stays clean."""
    script = (
        "import json, sys, frappe\n"
        "vouchers = json.loads(sys.argv[2])\n"
        "item_code = sys.argv[3]\n"
        "if vouchers:\n"
        "    for dt in ('GL Entry', 'Stock Ledger Entry'):\n"
        "        frappe.db.delete(dt, {'voucher_no': ('in', vouchers)})\n"
        "    frappe.db.delete('Stock Entry Detail', {'parent': ('in', vouchers)})\n"
        "    frappe.db.delete('Stock Entry', {'name': ('in', vouchers)})\n"
        "frappe.db.delete('Bin', {'item_code': item_code})\n"
        "frappe.db.commit()\n"
    )
    admin.run_site_python(script, json.dumps(vouchers), item_code)


def _submit_stock_entry(
    client: FrappeSandboxClient,
    *,
    payload: JsonObject,
) -> str:
    se = client.create_doc("Stock Entry", payload)
    se_name = _as_str(se["name"])
    submit_resp = client.submit_doc_response("Stock Entry", se_name)
    assert submit_resp.status_code == 200, f"Stock Entry submit failed: {submit_resp.text[:400]}"
    return se_name


def _get_project_costing(client: FrappeSandboxClient, project: str) -> JsonObject:
    resp = client.call_method(
        "erpnext.projects.doctype.project.costing.project_costing.get_project_costing",
        params={"project": project},
        http_method="GET",
    )
    assert resp.status_code == 200, f"get_project_costing failed: {resp.text[:400]}"
    payload = _as_dict(resp.json())
    return _as_dict(payload.get("message"))


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-FSH1")
def test_worker_reads_site_equipment_and_technical_docs_without_commercial_details(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-FSH1: Crew reads visit, job, site, third-party equipment, and technical docs; writes own hours/drafts; commercial details stay hidden."""
    token = _uid()
    company, _ = _ensure_sandbox_company(admin_client)
    work_date = _active_fiscal_year_date(admin_client, company)
    next_date = (date.fromisoformat(work_date) + timedelta(days=1)).isoformat()
    warehouse = _first_doc_name(admin_client, "Warehouse", filters={"company": company, "is_group": 0})
    cost_center = _first_doc_name(admin_client, "Cost Center", filters={"company": company, "is_group": 0})

    _, ca_client = _create_company_admin(admin_client, cleanup, prefix="fsh1-ca", password=f"Fsh1Ca!{token}")
    worker_emp, worker_email, worker_client = _create_worker(
        admin_client, ca_client, cleanup, company=company, prefix="fsh1-w", password=f"Fsh1Wk!{token}"
    )

    tax_category = _as_str(ca_client.create_doc("Tax Category", {"title": f"FSH1 Tax {token}"})["name"])
    cleanup.track_doc("Tax Category", tax_category)
    tc_doc = ca_client.create_doc(
        "Terms and Conditions",
        {"title": f"FSH1 Terms {token}", "terms": "Commercial terms hidden from crew"},
    )
    tc_name = _as_str(tc_doc["name"])
    cleanup.track_doc("Terms and Conditions", tc_name)
    payment_term = _as_str(
        ca_client.create_doc(
            "Payment Term",
            {"payment_term_name": f"FSH1 Net 30 {token}", "invoice_portion": 100, "credit_days": 30},
        )["name"]
    )
    cleanup.track_doc("Payment Term", payment_term)
    payment_terms_tpl = _as_str(
        ca_client.create_doc(
            "Payment Terms Template",
            {
                "template_name": f"FSH1 TPL {token}",
                "terms": [{"payment_term": payment_term, "invoice_portion": 100, "credit_days": 30}],
            },
        )["name"]
    )
    cleanup.track_doc("Payment Terms Template", payment_terms_tpl)
    buying_price_list = _first_doc_name(admin_client, "Price List", filters={"buying": 1, "enabled": 1})
    company_doc = admin_client.get_doc("Company", company)
    company_currency = _as_str(company_doc.get("default_currency"))
    receivable_account = _as_str(company_doc.get("default_receivable_account"))
    payable_account = _as_str(company_doc.get("default_payable_account"))
    loyalty_program = _as_str(
        admin_client.create_doc(
            "Loyalty Program",
            {
                "loyalty_program_name": f"FSH1 Loyalty {token}",
                "loyalty_program_type": "Single Tier Program",
                "from_date": work_date,
                "to_date": (max(date.fromisoformat(work_date), date.today()) + timedelta(days=365)).isoformat(),
                "company": company,
                "conversion_factor": 1.0,
                "collection_rules": [{"tier_name": "Standard", "min_spent": 0, "collection_factor": 10}],
            },
        )["name"]
    )
    cleanup.track_doc("Loyalty Program", loyalty_program)

    customer = _create_customer(
        admin_client,
        ca_client,
        cleanup,
        label=f"Harbour Client {token}",
        extra={
            "tax_id": f"VAT-{token}",
            "customer_details": "Private commercial agreement notes",
            "tax_category": tax_category,
            "payment_terms": payment_terms_tpl,
            "loyalty_program": loyalty_program,
            "so_required": 1,
            "accounts": [{"company": company, "account": receivable_account}],
        },
    )
    supplier = _as_str(
        ca_client.create_doc(
            "Supplier",
            {
                "supplier_name": f"Harbour Supplier {token}",
                "supplier_group": _first_doc_name(admin_client, "Supplier Group", filters={"is_group": 0}),
                "supplier_type": "Company",
                "tax_category": tax_category,
                "payment_terms": payment_terms_tpl,
                "default_price_list": buying_price_list,
                "default_currency": company_currency,
                "accounts": [{"company": company, "account": payable_account}],
            },
        )["name"]
    )
    cleanup.track_doc("Supplier", supplier)

    site = ca_client.create_doc(
        "Service Site",
        {"site_name": f"North Quay Pump House {token}", "technical_notes": "Isolator switch on north wall"},
    )
    site_name = _as_str(site["name"])
    cleanup.track_doc("Service Site", site_name)

    site_address = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"North Quay Site Addr {token}",
        address_type="Shipping",
        line1="Quay Road 14",
        city="Harbourtown",
        link_doctype="Service Site",
        link_name=site_name,
        extra={"tax_category": tax_category},
    )

    # Third-party equipment requires no Item, no Serial No, and zero Stock Ledger Entries.
    sle_before = admin_client.count_docs("Stock Ledger Entry")
    third_party_eq = ca_client.create_doc(
        "Site Equipment",
        {
            "equipment_name": f"Existing Booster Pump {token}",
            "service_site": site_name,
            "status": "Active",
            "manufacturer": "ThirdParty Pump Co",
            "model": "TP-400",
            "serial_number": f"TP-SN-{token}",
            "technical_notes": "Pre-existing third-party unit",
        },
    )
    third_party_eq_name = _as_str(third_party_eq["name"])
    cleanup.track_doc("Site Equipment", third_party_eq_name)
    assert admin_client.count_docs("Stock Ledger Entry") == sle_before

    # Serialized stock unit keeps warehouse Serial No link at permlevel 3.
    # On a fresh site Stock Settings starts with serial/batch tracking disabled; enable and restore cleanly.
    prev_serial_setting = _as_int(
        admin_client.get_doc("Stock Settings", "Stock Settings").get("enable_serial_and_batch_no_for_item")
    )
    serial_cleanup_refs: dict[str, str] = {}

    def _restore_serial_setting() -> None:
        job_id = serial_cleanup_refs.get("job")
        if job_id and admin_client.get_doc_response("Project", job_id).status_code == 200:
            admin_client.update_doc("Project", job_id, {"site_equipment": []})
        for dt, key in (("Site Equipment", "tracked_eq"), ("Serial No", "serial_no"), ("Item", "serial_item")):
            doc_id = serial_cleanup_refs.get(key)
            if doc_id:
                admin_client.delete_doc(dt, doc_id)
        if not prev_serial_setting:
            admin_client.update_doc(
                "Stock Settings", "Stock Settings", {"enable_serial_and_batch_no_for_item": prev_serial_setting}
            )

    if not prev_serial_setting:
        admin_client.update_doc("Stock Settings", "Stock Settings", {"enable_serial_and_batch_no_for_item": 1})
    cleanup.track_restore(_restore_serial_setting)

    serial_item = _create_item(
        admin_client,
        ca_client,
        cleanup,
        code=f"FSH1-SER-{token}",
        is_stock_item=1,
        has_serial_no=1,
        valuation_rate=40.0,
    )
    serial_cleanup_refs["serial_item"] = serial_item
    stock_item = _create_item(
        admin_client, ca_client, cleanup, code=f"FSH1-MAT-{token}", is_stock_item=1, valuation_rate=15.0
    )
    service_item = _create_item(admin_client, ca_client, cleanup, code=f"FSH1-SVC-{token}", is_stock_item=0)
    warehouse_serial = _as_str(
        ca_client.create_doc(
            "Serial No",
            {"serial_no": f"WH-SER-{token}", "item_code": serial_item, "company": company},
        )["name"]
    )
    cleanup.track_doc("Serial No", warehouse_serial)
    serial_cleanup_refs["serial_no"] = warehouse_serial
    tracked_eq = ca_client.create_doc(
        "Site Equipment",
        {
            "equipment_name": f"Supplied Controller {token}",
            "service_site": site_name,
            "status": "Active",
            "item_code": serial_item,
            "serial_number": f"CTRL-{token}",
            "serial_no": warehouse_serial,
        },
    )
    tracked_eq_name = _as_str(tracked_eq["name"])
    cleanup.track_doc("Site Equipment", tracked_eq_name)
    serial_cleanup_refs["tracked_eq"] = tracked_eq_name
    assert admin_client.count_docs("Stock Ledger Entry") == sle_before

    so_name = _create_submitted_sales_order(
        ca_client,
        cleanup,
        company=company,
        customer=customer,
        transaction_date=work_date,
        delivery_date=next_date,
        items=[
            {"item_code": service_item, "qty": 1, "rate": 1200.0, "delivery_date": next_date},
            {"item_code": stock_item, "qty": 2, "rate": 25.0, "warehouse": warehouse, "delivery_date": next_date},
        ],
    )
    so_doc = ca_client.get_doc("Sales Order", so_name)
    so_item_name = next(
        _as_str(row.get("name"))
        for row in _as_dict_list(so_doc.get("items"))
        if _as_str(row.get("item_code")) == stock_item
    )

    job = ca_client.create_doc(
        "Project",
        {
            "project_name": f"Quay Pump Service {token}",
            "company": company,
            "customer": customer,
            "sales_order": so_name,
            "cost_center": cost_center,
            "expected_start_date": work_date,
            "expected_end_date": next_date,
            "service_site": site_name,
            "site_equipment": [
                {"site_equipment": third_party_eq_name},
                {"site_equipment": tracked_eq_name},
            ],
        },
    )
    job_name = _as_str(job["name"])
    cleanup.track_doc("Project", job_name)
    serial_cleanup_refs["job"] = job_name
    # Break the Project <-> Sales Order header link cycle (and remove dependents) before LIFO deletion.
    so_cleanup_deps: list[tuple[str, str]] = []

    def _break_fsh1_sales_order_cycle() -> None:
        for dep_dt, dep_name in reversed(so_cleanup_deps):
            admin_client.delete_doc(dep_dt, dep_name)
        if admin_client.get_doc_response("Project", job_name).status_code == 200:
            admin_client.update_doc("Project", job_name, {"sales_order": ""})
        so_resp = admin_client.get_doc_response("Sales Order", so_name)
        if so_resp.status_code == 200:
            if _as_int(_as_dict(so_resp.json().get("data")).get("docstatus")) == 1:
                admin_client.cancel_doc_response("Sales Order", so_name)
            admin_client.delete_doc("Sales Order", so_name)

    cleanup.track_restore(_break_fsh1_sales_order_cycle)

    # Private external document references without binary duplication: technical vs commercial.
    tech_file = ca_client.create_doc(
        "File",
        {
            "file_name": f"site-diagram-{token}",
            "file_url": f"https://files.sandbox.test/sites/{token}/diagram",
            "attached_to_doctype": "Service Site",
            "attached_to_name": site_name,
            "is_private": 1,
        },
    )
    tech_file_name = _as_str(tech_file["name"])
    cleanup.track_doc("File", tech_file_name)

    comm_file = ca_client.create_doc(
        "File",
        {
            "file_name": f"issued-order-{token}",
            "file_url": f"https://files.sandbox.test/management/{token}/order-edition",
            "attached_to_doctype": "Sales Order",
            "attached_to_name": so_name,
            "is_private": 1,
        },
    )
    comm_file_name = _as_str(comm_file["name"])
    cleanup.track_doc("File", comm_file_name)
    so_cleanup_deps.append(("File", comm_file_name))

    # Two independently scheduled dated visits assigned via native ToDo.
    visit_1 = ca_client.create_doc(
        "Task",
        {
            "subject": f"Inspect booster pump {token}",
            "project": job_name,
            "exp_start_date": work_date,
            "exp_end_date": work_date,
        },
    )
    visit_1_name = _as_str(visit_1["name"])
    cleanup.track_doc("Task", visit_1_name)
    visit_2 = ca_client.create_doc(
        "Task",
        {
            "subject": f"Commission controller {token}",
            "project": job_name,
            "exp_start_date": next_date,
            "exp_end_date": next_date,
        },
    )
    visit_2_name = _as_str(visit_2["name"])
    cleanup.track_doc("Task", visit_2_name)

    for visit_name in (visit_1_name, visit_2_name):
        todo = ca_client.create_doc(
            "ToDo",
            {
                "allocated_to": worker_email,
                "reference_type": "Task",
                "reference_name": visit_name,
                "description": f"Assigned visit {visit_name}",
            },
        )
        cleanup.track_doc("ToDo", _as_str(todo["name"]))

    # Worker opens visits -> follows Job -> Site -> Site Equipment -> private technical File.
    w_visit_1 = worker_client.get_doc("Task", visit_1_name)
    w_visit_2 = worker_client.get_doc("Task", visit_2_name)
    assert _as_str(w_visit_1.get("project")) == job_name
    assert _as_str(w_visit_2.get("project")) == job_name

    w_job = worker_client.get_doc("Project", job_name)
    assert _as_str(w_job.get("service_site")) == site_name
    job_eq_ids = {_as_str(row.get("site_equipment")) for row in _as_dict_list(w_job.get("site_equipment"))}
    assert job_eq_ids == {third_party_eq_name, tracked_eq_name}

    w_site = worker_client.get_doc("Service Site", site_name)
    assert _as_str(w_site.get("site_name")) == f"North Quay Pump House {token}"
    w_tp_eq = worker_client.get_doc("Site Equipment", third_party_eq_name)
    assert _as_str(w_tp_eq.get("serial_number")) == f"TP-SN-{token}"
    w_tracked_eq = worker_client.get_doc("Site Equipment", tracked_eq_name)
    assert _as_str(w_tracked_eq.get("serial_number")) == f"CTRL-{token}"
    assert not _as_str(w_tracked_eq.get("serial_no"))
    assert _as_str(ca_client.get_doc("Site Equipment", tracked_eq_name).get("serial_no")) == warehouse_serial

    w_tech_file = worker_client.get_doc("File", tech_file_name)
    assert _as_str(w_tech_file.get("file_url")) == f"https://files.sandbox.test/sites/{token}/diagram"

    # Worker submits hours against the Job and Visit 1 (triggers Project.save(ignore_permissions=True)).
    activity = _create_activity_type(
        ca_client, cleanup, name=f"FSH1 Field Service {token}", billing_rate=90.0, costing_rate=45.0
    )
    ts_name = _submit_timesheet(
        worker_client,
        cleanup,
        company=company,
        employee=worker_emp,
        project=job_name,
        task=visit_1_name,
        activity_type=activity,
        from_time=f"{work_date} 08:00:00",
        hours=2.0,
    )
    w_ts = worker_client.get_doc("Timesheet", ts_name)
    assert _as_int(w_ts.get("docstatus")) == 1
    assert not _as_str(w_ts.get("sales_invoice"))

    # Worker drafts and edits own Stock Entry and Material Request for the Job despite permlevel-3 accounting fields.
    se_draft = worker_client.create_doc(
        "Stock Entry",
        {
            "stock_entry_type": "Material Issue",
            "company": company,
            "project": job_name,
            "items": [{"item_code": stock_item, "qty": 2, "s_warehouse": warehouse, "project": job_name}],
        },
    )
    se_name = _as_str(se_draft["name"])
    cleanup.track_doc("Stock Entry", se_name)
    worker_client.update_doc("Stock Entry", se_name, {"remarks": "Issued on first visit"})

    mr_draft = worker_client.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": work_date,
            "schedule_date": next_date,
            "items": [
                {
                    "item_code": stock_item,
                    "qty": 3,
                    "warehouse": warehouse,
                    "project": job_name,
                    "schedule_date": next_date,
                }
            ],
        },
    )
    mr_name = _as_str(mr_draft["name"])
    cleanup.track_doc("Material Request", mr_name)
    # Company Admin adds commercial metadata to a Material Request; Worker cannot read those fields.
    ca_mr = ca_client.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": work_date,
            "schedule_date": next_date,
            "tc_name": tc_name,
            "items": [
                {
                    "item_code": stock_item,
                    "qty": 1,
                    "warehouse": warehouse,
                    "project": job_name,
                    "schedule_date": next_date,
                    "sales_order": so_name,
                    "sales_order_item": so_item_name,
                    "cost_center": cost_center,
                }
            ],
        },
    )
    ca_mr_name = _as_str(ca_mr["name"])
    cleanup.track_doc("Material Request", ca_mr_name)
    so_cleanup_deps.append(("Material Request", ca_mr_name))

    # Commercial links, commercial metadata, and commercial attachments stay hidden from Worker and visible to Company Admin.
    assert not _as_str(w_job.get("sales_order"))
    assert not _as_str(w_job.get("cost_center"))
    ca_job = ca_client.get_doc("Project", job_name)
    assert _as_str(ca_job.get("sales_order")) == so_name
    assert _as_str(ca_job.get("cost_center")) == cost_center

    w_cust = worker_client.get_doc("Customer", customer)
    assert not _as_str(w_cust.get("tax_id"))
    assert not _as_str(w_cust.get("customer_details"))
    assert not _as_str(w_cust.get("tax_category"))
    assert not _as_str(w_cust.get("payment_terms"))
    assert not _as_dict_list(w_cust.get("accounts"))
    assert _as_int(w_cust.get("so_required")) == 0
    ca_cust = ca_client.get_doc("Customer", customer)
    assert _as_str(ca_cust.get("tax_id")) == f"VAT-{token}"
    assert _as_str(ca_cust.get("customer_details")) == "Private commercial agreement notes"
    assert _as_str(ca_cust.get("tax_category")) == tax_category
    assert _as_str(ca_cust.get("payment_terms")) == payment_terms_tpl
    assert _as_dict_list(ca_cust.get("accounts"))
    assert _as_int(ca_cust.get("so_required")) == 1

    w_sup = worker_client.get_doc("Supplier", supplier)
    assert not _as_str(w_sup.get("tax_category"))
    assert not _as_str(w_sup.get("payment_terms"))
    assert not _as_str(w_sup.get("default_price_list"))
    assert not _as_dict_list(w_sup.get("accounts"))
    ca_sup = ca_client.get_doc("Supplier", supplier)
    assert _as_str(ca_sup.get("payment_terms")) == payment_terms_tpl
    assert _as_dict_list(ca_sup.get("accounts"))

    # Callable lookups withhold restricted Supplier commercial fields, payment terms, and Project cost center from Worker.
    w_sup_details_resp = worker_client.call_method(
        "erpnext.accounts.party.get_party_details",
        json_body={"party": supplier, "party_type": "Supplier", "company": company},
    )
    assert w_sup_details_resp.status_code == 200, w_sup_details_resp.text[:300]
    w_sup_details = _as_dict(_as_dict(w_sup_details_resp.json()).get("message"))
    assert _as_str(w_sup_details.get("supplier")) == supplier
    for hidden_key in (
        "buying_price_list",
        "currency",
        "payment_terms_template",
        "tax_category",
        "tax_withholding_category",
        "tax_withholding_group",
        "taxes_and_charges",
    ):
        assert hidden_key not in w_sup_details, f"Worker Supplier lookup leaked {hidden_key}"
    ca_sup_details = _as_dict(
        _as_dict(
            ca_client.call_method(
                "erpnext.accounts.party.get_party_details",
                json_body={"party": supplier, "party_type": "Supplier", "company": company},
            ).json()
        ).get("message")
    )
    assert _as_str(ca_sup_details.get("payment_terms_template")) == payment_terms_tpl
    assert _as_str(ca_sup_details.get("buying_price_list")) == buying_price_list

    assert (
        worker_client.call_method(
            "erpnext.accounts.party.get_payment_terms_template",
            json_body={"party_name": customer, "party_type": "Customer", "company": company},
        ).status_code
        == 403
    )
    assert (
        worker_client.call_method(
            "erpnext.accounts.party.get_payment_terms_template",
            json_body={"party_name": supplier, "party_type": "Supplier", "company": company},
        ).status_code
        == 403
    )
    ca_pt_resp = ca_client.call_method(
        "erpnext.accounts.party.get_payment_terms_template",
        json_body={"party_name": customer, "party_type": "Customer", "company": company},
    )
    assert ca_pt_resp.status_code == 200
    assert _as_str(_as_dict(ca_pt_resp.json()).get("message")) == payment_terms_tpl

    assert (
        worker_client.call_method(
            "erpnext.projects.doctype.project.project.get_cost_center_name",
            json_body={"project": job_name},
        ).status_code
        == 403
    )
    ca_cc_resp = ca_client.call_method(
        "erpnext.projects.doctype.project.project.get_cost_center_name",
        json_body={"project": job_name},
    )
    assert ca_cc_resp.status_code == 200
    assert _as_str(_as_dict(ca_cc_resp.json()).get("message")) == cost_center

    # Material Request get_item_details keeps item defaults working while stripping Project.cost_center and expense_account for Worker.
    mr_item_ctx: JsonObject = {
        "item_code": stock_item,
        "company": company,
        "doctype": "Material Request",
        "material_request_type": "Purchase",
        "transaction_date": work_date,
        "warehouse": warehouse,
        "project": job_name,
        "qty": 1,
    }
    w_item_details_resp = worker_client.call_method(
        "erpnext.stock.get_item_details.get_item_details",
        json_body={"ctx": mr_item_ctx},
    )
    assert w_item_details_resp.status_code == 200, w_item_details_resp.text[:300]
    w_item_details = _as_dict(_as_dict(w_item_details_resp.json()).get("message"))
    assert _as_str(w_item_details.get("item_code")) == stock_item
    assert not _as_str(w_item_details.get("cost_center"))
    assert not _as_str(w_item_details.get("expense_account"))
    ca_item_details = _as_dict(
        _as_dict(
            ca_client.call_method(
                "erpnext.stock.get_item_details.get_item_details",
                json_body={"ctx": mr_item_ctx},
            ).json()
        ).get("message")
    )
    assert _as_str(ca_item_details.get("cost_center")) == cost_center

    # Tax category and loyalty program lookups refuse Worker across canonical and alias paths while returning real values to Company Admin.
    for tax_cat_method in (
        "erpnext.accounts.party.get_address_tax_category",
        "erpnext.accounts.test_party.get_address_tax_category",
    ):
        assert (
            worker_client.call_method(
                tax_cat_method,
                json_body={"party_type": "Customer", "party": customer, "billing_address": site_address},
            ).status_code
            == 403
        )
    ca_tc_resp = ca_client.call_method(
        "erpnext.accounts.party.get_address_tax_category",
        json_body={"party_type": "Customer", "party": customer, "billing_address": site_address},
    )
    assert ca_tc_resp.status_code == 200
    assert _as_str(_as_dict(ca_tc_resp.json()).get("message")) == tax_category

    assert (
        worker_client.call_method(
            "erpnext.accounts.doctype.loyalty_program.loyalty_program.get_loyalty_program_details",
            json_body={"customer": customer, "company": company},
        ).status_code
        == 403
    )
    for lp_points_method in (
        "erpnext.accounts.doctype.loyalty_program.loyalty_program.get_loyalty_program_details_with_points",
        "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_loyalty_program_details_with_points",
        "erpnext.accounts.doctype.loyalty_program.test_loyalty_program.get_loyalty_program_details_with_points",
    ):
        assert (
            worker_client.call_method(
                lp_points_method,
                json_body={"customer": customer, "loyalty_program": loyalty_program, "company": company},
            ).status_code
            == 403
        )
    assert (
        worker_client.call_method(
            "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_loyalty_programs",
            json_body={"customer": customer},
        ).status_code
        == 403
    )
    ca_lp_resp = ca_client.call_method(
        "erpnext.accounts.doctype.loyalty_program.loyalty_program.get_loyalty_program_details",
        json_body={"customer": customer, "company": company},
    )
    assert ca_lp_resp.status_code == 200
    assert _as_str(_as_dict(_as_dict(ca_lp_resp.json()).get("message")).get("loyalty_program")) == loyalty_program
    ca_lps_resp = ca_client.call_method(
        "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_loyalty_programs",
        json_body={"customer": customer},
    )
    assert ca_lps_resp.status_code == 200
    assert ca_lps_resp.json().get("message") == [loyalty_program]

    assert not _as_str(worker_client.get_doc("Address", site_address).get("tax_category"))
    assert _as_str(ca_client.get_doc("Address", site_address).get("tax_category")) == tax_category

    w_se = worker_client.get_doc("Stock Entry", se_name)
    assert not _as_str(w_se.get("cost_center"))
    w_se_row = _as_dict_list(w_se.get("items"))[0]
    assert not _as_str(w_se_row.get("expense_account"))
    assert not _as_str(w_se_row.get("cost_center"))
    ca_se_row = _as_dict_list(ca_client.get_doc("Stock Entry", se_name).get("items"))[0]
    assert _as_str(ca_se_row.get("expense_account"))

    w_ca_mr = worker_client.get_doc("Material Request", ca_mr_name)
    assert not _as_str(w_ca_mr.get("tc_name"))
    w_ca_mr_row = _as_dict_list(w_ca_mr.get("items"))[0]
    assert not _as_str(w_ca_mr_row.get("sales_order"))
    assert not _as_str(w_ca_mr_row.get("sales_order_item"))
    assert not _as_str(w_ca_mr_row.get("cost_center"))
    ca_mr_read = ca_client.get_doc("Material Request", ca_mr_name)
    assert _as_str(ca_mr_read.get("tc_name")) == tc_name
    assert _as_str(_as_dict_list(ca_mr_read.get("items"))[0].get("sales_order")) == so_name

    assert worker_client.get_doc_response("File", comm_file_name).status_code == 403
    assert _as_str(ca_client.get_doc("File", comm_file_name).get("file_url")) == (
        f"https://files.sandbox.test/management/{token}/order-edition"
    )

    # Worker is refused creating or modifying Service Sites and Site Equipment.
    assert worker_client.create_doc_response("Service Site", {"site_name": f"Denied {token}"}).status_code == 403
    assert (
        worker_client.update_doc_response("Service Site", site_name, {"technical_notes": "tampered"}).status_code == 403
    )
    assert (
        worker_client.create_doc_response(
            "Site Equipment", {"equipment_name": f"Denied Eq {token}", "service_site": site_name}
        ).status_code
        == 403
    )
    assert (
        worker_client.update_doc_response(
            "Site Equipment", third_party_eq_name, {"technical_notes": "tampered"}
        ).status_code
        == 403
    )


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-FSH2")
def test_multi_job_order_costing_warranty_job_and_customer_change(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-FSH2: Independent Job costing under one Sales Order, duplicate-header guard, warranty Job, and customer change."""
    token = _uid()
    company, _ = _ensure_sandbox_company(admin_client)
    work_date = _active_fiscal_year_date(admin_client, company)
    next_date = (date.fromisoformat(work_date) + timedelta(days=1)).isoformat()
    warehouse = _first_doc_name(admin_client, "Warehouse", filters={"company": company, "is_group": 0})

    _, ca_client = _create_company_admin(admin_client, cleanup, prefix="fsh2-ca", password=f"Fsh2Ca!{token}")
    worker_emp, _, _ = _create_worker(
        admin_client, ca_client, cleanup, company=company, prefix="fsh2-w", password=f"Fsh2Wk!{token}"
    )

    cust_1 = _create_customer(admin_client, ca_client, cleanup, label=f"First Owner {token}")
    cust_2 = _create_customer(admin_client, ca_client, cleanup, label=f"Second Owner {token}")

    cust_1_billing = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"First Owner Billing {token}",
        address_type="Billing",
        line1="Finance Plaza 1",
        city="Billington",
        link_doctype="Customer",
        link_name=cust_1,
    )
    cust_2_billing = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"Second Owner Billing {token}",
        address_type="Billing",
        line1="New Owner Square 9",
        city="Commerceville",
        link_doctype="Customer",
        link_name=cust_2,
    )

    site_a = _as_str(ca_client.create_doc("Service Site", {"site_name": f"West Plant {token}"})["name"])
    cleanup.track_doc("Service Site", site_a)
    site_b = _as_str(ca_client.create_doc("Service Site", {"site_name": f"East Plant {token}"})["name"])
    cleanup.track_doc("Service Site", site_b)

    site_a_shipping = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"West Plant Shipping {token}",
        address_type="Shipping",
        line1="Industrial Lane 7",
        city="Plantville",
        link_doctype="Service Site",
        link_name=site_a,
    )

    eq_a = _as_str(
        ca_client.create_doc(
            "Site Equipment",
            {"equipment_name": f"Heat Exchanger {token}", "service_site": site_a, "serial_number": f"HX-{token}"},
        )["name"]
    )
    cleanup.track_doc("Site Equipment", eq_a)
    eq_b = _as_str(
        ca_client.create_doc(
            "Site Equipment",
            {"equipment_name": f"Chiller Unit {token}", "service_site": site_b, "serial_number": f"CH-{token}"},
        )["name"]
    )
    cleanup.track_doc("Site Equipment", eq_b)

    svc_item = _create_item(admin_client, ca_client, cleanup, code=f"FSH2-SVC-{token}", is_stock_item=0)
    mat_item = _create_item(
        admin_client, ca_client, cleanup, code=f"FSH2-MAT-{token}", is_stock_item=1, valuation_rate=20.0
    )
    activity = _create_activity_type(
        ca_client, cleanup, name=f"FSH2 Install {token}", billing_rate=100.0, costing_rate=50.0
    )

    # Create two independent Jobs at Site A and Site B with empty Project.sales_order.
    job_a = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"West Plant Install {token}",
                "company": company,
                "customer": cust_1,
                "expected_start_date": work_date,
                "expected_end_date": next_date,
                "service_site": site_a,
                "site_equipment": [{"site_equipment": eq_a}],
            },
        )["name"]
    )
    cleanup.track_doc("Project", job_a)
    job_b = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"East Plant Install {token}",
                "company": company,
                "customer": cust_1,
                "expected_start_date": work_date,
                "expected_end_date": next_date,
                "service_site": site_b,
                "site_equipment": [{"site_equipment": eq_b}],
            },
        )["name"]
    )
    cleanup.track_doc("Project", job_b)

    # One submitted Sales Order with empty header project and two unallocated rows allocated post-submit per row.
    multi_so = _create_submitted_sales_order(
        ca_client,
        cleanup,
        company=company,
        customer=cust_1,
        transaction_date=work_date,
        delivery_date=next_date,
        items=[
            {"item_code": svc_item, "qty": 1, "rate": 1000.0, "delivery_date": next_date},
            {"item_code": svc_item, "qty": 1, "rate": 2500.0, "delivery_date": next_date},
        ],
    )
    so_rows = _as_dict_list(ca_client.get_doc("Sales Order", multi_so).get("items"))
    assert len(so_rows) == 2
    ca_client.update_doc(
        "Sales Order",
        multi_so,
        {
            "items": [
                {**so_rows[0], "project": job_a},
                {**so_rows[1], "project": job_b},
            ]
        },
    )
    so_after = ca_client.get_doc("Sales Order", multi_so)
    assert not _as_str(so_after.get("project"))
    saved_projects = [_as_str(row.get("project")) for row in _as_dict_list(so_after.get("items"))]
    assert saved_projects == [job_a, job_b]

    # Guard refuses claiming an already row-allocated Sales Order via Project.sales_order.
    dup_row_resp = ca_client.create_doc_response(
        "Project",
        {
            "project_name": f"Duplicate Row Claim {token}",
            "company": company,
            "customer": cust_1,
            "sales_order": multi_so,
            "service_site": site_a,
        },
    )
    assert dup_row_resp.status_code >= 400

    # Guard also refuses claiming a single-Job Sales Order header from a second Project.
    single_so = _create_submitted_sales_order(
        ca_client,
        cleanup,
        company=company,
        customer=cust_1,
        transaction_date=work_date,
        delivery_date=next_date,
        items=[{"item_code": svc_item, "qty": 1, "rate": 500.0, "delivery_date": next_date}],
    )
    single_job = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"Single Header Job {token}",
                "company": company,
                "customer": cust_1,
                "sales_order": single_so,
                "service_site": site_a,
            },
        )["name"]
    )
    cleanup.track_doc("Project", single_job)

    def _break_fsh2_single_so_cycle() -> None:
        if admin_client.get_doc_response("Project", single_job).status_code == 200:
            admin_client.update_doc("Project", single_job, {"sales_order": ""})
        so_resp = admin_client.get_doc_response("Sales Order", single_so)
        if so_resp.status_code == 200:
            if _as_int(_as_dict(so_resp.json().get("data")).get("docstatus")) == 1:
                admin_client.cancel_doc_response("Sales Order", single_so)
            admin_client.delete_doc("Sales Order", single_so)

    cleanup.track_restore(_break_fsh2_single_so_cycle)
    dup_header_resp = ca_client.create_doc_response(
        "Project",
        {
            "project_name": f"Second Header Claim {token}",
            "company": company,
            "customer": cust_1,
            "sales_order": single_so,
            "service_site": site_b,
        },
    )
    assert dup_header_resp.status_code >= 400
    assert _as_str(ca_client.get_doc("Sales Order", single_so).get("project")) == single_job

    # Record independent hours and draft material issue entries per Job.
    _submit_timesheet(
        ca_client,
        cleanup,
        company=company,
        employee=worker_emp,
        project=job_a,
        task=None,
        activity_type=activity,
        from_time=f"{work_date} 08:00:00",
        hours=2.0,
    )
    _submit_timesheet(
        ca_client,
        cleanup,
        company=company,
        employee=worker_emp,
        project=job_b,
        task=None,
        activity_type=activity,
        from_time=f"{work_date} 11:00:00",
        hours=5.0,
    )
    # Receive stock and submit per-Job Material Issues so ProjectCostQueries proves independent material cost per Job.
    se_vouchers: list[str] = []
    cleanup.track_restore(lambda: _purge_sandbox_stock_entries(admin_client, vouchers=se_vouchers, item_code=mat_item))
    se_receipt = _submit_stock_entry(
        ca_client,
        payload={
            "stock_entry_type": "Material Receipt",
            "company": company,
            "posting_date": work_date,
            "posting_time": "09:00:00",
            "set_posting_time": 1,
            "items": [{"item_code": mat_item, "qty": 5, "t_warehouse": warehouse, "basic_rate": 20.0}],
        },
    )
    se_vouchers.append(se_receipt)
    se_a = _submit_stock_entry(
        ca_client,
        payload={
            "stock_entry_type": "Material Issue",
            "company": company,
            "project": job_a,
            "posting_date": work_date,
            "posting_time": "10:00:00",
            "set_posting_time": 1,
            "items": [{"item_code": mat_item, "qty": 1, "s_warehouse": warehouse, "project": job_a}],
        },
    )
    se_vouchers.append(se_a)
    se_b = _submit_stock_entry(
        ca_client,
        payload={
            "stock_entry_type": "Material Issue",
            "company": company,
            "project": job_b,
            "posting_date": work_date,
            "posting_time": "10:05:00",
            "set_posting_time": 1,
            "items": [{"item_code": mat_item, "qty": 4, "s_warehouse": warehouse, "project": job_b}],
        },
    )
    se_vouchers.append(se_b)

    cost_a = _as_dict(_get_project_costing(ca_client, job_a).get("summary"))
    cost_b = _as_dict(_get_project_costing(ca_client, job_b).get("summary"))
    sources_a = _as_dict(cost_a.get("sources"))
    sources_b = _as_dict(cost_b.get("sources"))
    assert _as_float(cost_a.get("contract")) == pytest.approx(1000.0)
    assert _as_float(sources_a.get("labour")) == pytest.approx(100.0)
    assert _as_float(sources_a.get("materials")) == pytest.approx(20.0)
    assert _as_float(cost_a.get("cost")) == pytest.approx(120.0)
    assert _as_float(cost_b.get("contract")) == pytest.approx(2500.0)
    assert _as_float(sources_b.get("labour")) == pytest.approx(250.0)
    assert _as_float(sources_b.get("materials")) == pytest.approx(80.0)
    assert _as_float(cost_b.get("cost")) == pytest.approx(330.0)

    # Close Job A, then create a separate unbilled Warranty Job on Site A and its equipment.
    ca_client.update_doc("Project", job_a, {"status": "Completed"})
    warranty_job = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"West Plant Warranty {token}",
                "company": company,
                "customer": cust_1,
                "expected_start_date": next_date,
                "expected_end_date": next_date,
                "service_site": site_a,
                "site_equipment": [{"site_equipment": eq_a}],
            },
        )["name"]
    )
    cleanup.track_doc("Project", warranty_job)
    _submit_timesheet(
        ca_client,
        cleanup,
        company=company,
        employee=worker_emp,
        project=warranty_job,
        task=None,
        activity_type=activity,
        from_time=f"{next_date} 09:00:00",
        hours=1.5,
        is_billable=0,
    )
    cost_w = _as_dict(_get_project_costing(ca_client, warranty_job).get("summary"))
    sources_w = _as_dict(cost_w.get("sources"))
    assert cost_w.get("contract") is None
    assert _as_float(sources_w.get("labour")) == pytest.approx(75.0)
    assert _as_float(sources_w.get("materials")) == pytest.approx(0.0)
    assert _as_float(cost_w.get("cost")) == pytest.approx(75.0)
    assert _as_str(ca_client.get_doc("Project", job_a).get("status")) == "Completed"
    assert _as_float(_as_dict(_get_project_costing(ca_client, job_a).get("summary")).get("cost")) == pytest.approx(
        120.0
    )

    # Change of customer at Site A requires zero edits to Site A and keeps billing addresses and commercial history separate.
    site_a_before = ca_client.get_doc("Service Site", site_a)
    new_owner_job = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"West Plant Service New Owner {token}",
                "company": company,
                "customer": cust_2,
                "expected_start_date": next_date,
                "expected_end_date": next_date,
                "service_site": site_a,
                "site_equipment": [{"site_equipment": eq_a}],
            },
        )["name"]
    )
    cleanup.track_doc("Project", new_owner_job)
    assert _as_str(ca_client.get_doc("Service Site", site_a).get("modified")) == _as_str(site_a_before.get("modified"))

    site_a_jobs = {
        _as_str(row.get("name"))
        for row in ca_client.list_docs("Project", fields=["name"], filters={"service_site": site_a})
    }
    assert {job_a, warranty_job, new_owner_job}.issubset(site_a_jobs)
    site_a_eq_rows = ca_client.list_docs("Site Equipment", fields=["name"], filters={"service_site": site_a})
    assert {_as_str(r.get("name")) for r in site_a_eq_rows} == {eq_a}

    # Customer billing addresses stay distinct from the Site shipping address.
    site_addr_links = _as_dict_list(ca_client.get_doc("Address", site_a_shipping).get("links"))
    assert {(row.get("link_doctype"), row.get("link_name")) for row in site_addr_links} == {("Service Site", site_a)}
    c1_links = _as_dict_list(ca_client.get_doc("Address", cust_1_billing).get("links"))
    c2_links = _as_dict_list(ca_client.get_doc("Address", cust_2_billing).get("links"))
    assert {(row.get("link_doctype"), row.get("link_name")) for row in c1_links} == {("Customer", cust_1)}
    assert {(row.get("link_doctype"), row.get("link_name")) for row in c2_links} == {("Customer", cust_2)}


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-FSH3")
def test_reversible_migration_preserves_identities_date_shapes_and_permissions(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-FSH3: Per-site cut-over preserves native Task IDs, undated steps, identical-range dated tasks, billing addresses, and reverses cleanly."""
    token = _uid()
    company, _ = _ensure_sandbox_company(admin_client)
    work_date = _active_fiscal_year_date(admin_client, company)
    next_date = (date.fromisoformat(work_date) + timedelta(days=1)).isoformat()

    _, ca_client = _create_company_admin(admin_client, cleanup, prefix="fsh3-ca", password=f"Fsh3Ca!{token}")
    worker_emp, worker_email, worker_client = _create_worker(
        admin_client, ca_client, cleanup, company=company, prefix="fsh3-w", password=f"Fsh3Wk!{token}"
    )

    customer = _create_customer(admin_client, ca_client, cleanup, label=f"Legacy Account {token}")
    billing_addr = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"Legacy Billing {token}",
        address_type="Billing",
        line1="Office Street 4",
        city="Capital",
        link_doctype="Customer",
        link_name=customer,
    )
    legacy_project = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"Overarching Customer Project {token}",
                "company": company,
                "customer": customer,
                "expected_start_date": work_date,
                "expected_end_date": next_date,
            },
        )["name"]
    )
    cleanup.track_doc("Project", legacy_project)

    project_shipping_addr = _create_address(
        admin_client,
        ca_client,
        cleanup,
        title=f"Legacy Site Shipping {token}",
        address_type="Shipping",
        line1="Depot Road 22",
        city="Fieldtown",
        link_doctype="Project",
        link_name=legacy_project,
    )

    # Historical completed task with submitted hours stays untouched on legacy_project.
    completed_task = _as_str(
        ca_client.create_doc(
            "Task",
            {
                "subject": f"Historical completed visit {token}",
                "project": legacy_project,
                "status": "Completed",
                "exp_start_date": work_date,
                "exp_end_date": work_date,
            },
        )["name"]
    )
    cleanup.track_doc("Task", completed_task)
    activity = _create_activity_type(
        ca_client, cleanup, name=f"FSH3 Legacy Work {token}", billing_rate=80.0, costing_rate=40.0
    )
    historical_ts = _submit_timesheet(
        ca_client,
        cleanup,
        company=company,
        employee=worker_emp,
        project=legacy_project,
        task=completed_task,
        activity_type=activity,
        from_time=f"{work_date} 08:00:00",
        hours=3.0,
    )

    # Migration evidence case 1: undated individual work steps alongside one dated completion task.
    undated_step_1 = _as_str(
        ca_client.create_doc("Task", {"subject": f"Prep panel step {token}", "project": legacy_project})["name"]
    )
    cleanup.track_doc("Task", undated_step_1)
    undated_step_2 = _as_str(
        ca_client.create_doc("Task", {"subject": f"Label circuits step {token}", "project": legacy_project})["name"]
    )
    cleanup.track_doc("Task", undated_step_2)
    dated_completion = _as_str(
        ca_client.create_doc(
            "Task",
            {
                "subject": f"Completion check {token}",
                "project": legacy_project,
                "exp_start_date": f"{next_date} 08:30:00",
                "exp_end_date": f"{next_date} 12:00:00",
            },
        )["name"]
    )
    cleanup.track_doc("Task", dated_completion)

    # Migration evidence case 2: two distinct open dated tasks sharing identical date ranges.
    same_range_a = _as_str(
        ca_client.create_doc(
            "Task",
            {
                "subject": f"Roof array visit {token}",
                "project": legacy_project,
                "exp_start_date": f"{next_date} 09:00:00",
                "exp_end_date": f"{next_date} 11:30:00",
            },
        )["name"]
    )
    cleanup.track_doc("Task", same_range_a)
    same_range_b = _as_str(
        ca_client.create_doc(
            "Task",
            {
                "subject": f"Inverter commissioning {token}",
                "project": legacy_project,
                "exp_start_date": f"{next_date} 09:00:00",
                "exp_end_date": f"{next_date} 11:30:00",
            },
        )["name"]
    )
    cleanup.track_doc("Task", same_range_b)

    all_migrated_tasks = (undated_step_1, undated_step_2, dated_completion, same_range_a, same_range_b)
    pre_migration_dates: dict[str, tuple[str, str]] = {}
    for tid in all_migrated_tasks:
        tdoc = ca_client.get_doc("Task", tid)
        pre_migration_dates[tid] = (_as_str(tdoc.get("exp_start_date")), _as_str(tdoc.get("exp_end_date")))

    for task_id in (same_range_a, same_range_b):
        todo = ca_client.create_doc(
            "ToDo",
            {
                "allocated_to": worker_email,
                "reference_type": "Task",
                "reference_name": task_id,
                "description": f"Assigned {task_id}",
            },
        )
        cleanup.track_doc("ToDo", _as_str(todo["name"]))

    # Cut-over: create Service Site, link existing Shipping Address without altering Customer Billing Address.
    site = _as_str(ca_client.create_doc("Service Site", {"site_name": f"Depot Site {token}"})["name"])
    cleanup.track_doc("Service Site", site)
    addr_doc = ca_client.get_doc("Address", project_shipping_addr)
    existing_links = _as_dict_list(addr_doc.get("links"))
    ca_client.update_doc(
        "Address",
        project_shipping_addr,
        {"links": [*existing_links, {"link_doctype": "Service Site", "link_name": site}]},
    )
    cleanup.track_restore(
        lambda: (
            admin_client.update_doc(
                "Address",
                project_shipping_addr,
                {"links": [{"link_doctype": "Project", "link_name": legacy_project}]},
            )
            if admin_client.get_doc_response("Address", project_shipping_addr).status_code == 200
            else None
        )
    )

    migrated_job_1 = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"Migrated Panel Job {token}",
                "company": company,
                "customer": customer,
                "expected_start_date": work_date,
                "expected_end_date": next_date,
                "service_site": site,
            },
        )["name"]
    )
    cleanup.track_doc("Project", migrated_job_1)
    migrated_job_2 = _as_str(
        ca_client.create_doc(
            "Project",
            {
                "project_name": f"Migrated Array Job {token}",
                "company": company,
                "customer": customer,
                "expected_start_date": work_date,
                "expected_end_date": next_date,
                "service_site": site,
            },
        )["name"]
    )
    cleanup.track_doc("Project", migrated_job_2)

    rollback_task_projects: dict[str, str] = {}
    for task_id, target_job in (
        (undated_step_1, migrated_job_1),
        (undated_step_2, migrated_job_1),
        (dated_completion, migrated_job_1),
        (same_range_a, migrated_job_2),
        (same_range_b, migrated_job_2),
    ):
        old_project = _as_str(ca_client.get_doc("Task", task_id).get("project"))
        rollback_task_projects[task_id] = old_project
        ca_client.update_doc("Task", task_id, {"project": target_job})

    # Ensure ALL moved tasks return to legacy_project before Projects/Site/Customer delete, even on early exit.
    def _restore_migrated_tasks() -> None:
        for tid in all_migrated_tasks:
            if admin_client.get_doc_response("Task", tid).status_code == 200:
                admin_client.update_doc("Task", tid, {"project": legacy_project})

    cleanup.track_restore(_restore_migrated_tasks)

    # Verify preserved identities, undated steps stay undated, identical-range dated tasks stay distinct, history untouched.
    job1_tasks = ca_client.list_docs(
        "Task", fields=["name", "exp_start_date", "exp_end_date"], filters={"project": migrated_job_1}
    )
    assert {_as_str(t["name"]) for t in job1_tasks} == {undated_step_1, undated_step_2, dated_completion}
    for row in job1_tasks:
        tid = _as_str(row["name"])
        if tid in (undated_step_1, undated_step_2):
            assert not row.get("exp_start_date")
            assert not row.get("exp_end_date")
        else:
            start_str, end_str = _as_str(row.get("exp_start_date")), _as_str(row.get("exp_end_date"))
            assert (start_str, end_str) == pre_migration_dates[tid]
            assert datetime.fromisoformat(start_str) == datetime.fromisoformat(f"{next_date} 08:30:00")
            assert datetime.fromisoformat(end_str) == datetime.fromisoformat(f"{next_date} 12:00:00")

    job2_tasks = worker_client.list_docs(
        "Task", fields=["name", "project", "exp_start_date", "exp_end_date"], filters={"project": migrated_job_2}
    )
    assert {_as_str(t["name"]) for t in job2_tasks} == {same_range_a, same_range_b}
    for row in job2_tasks:
        tid = _as_str(row["name"])
        start_str, end_str = _as_str(row.get("exp_start_date")), _as_str(row.get("exp_end_date"))
        assert (start_str, end_str) == pre_migration_dates[tid]
        assert datetime.fromisoformat(start_str) == datetime.fromisoformat(f"{next_date} 09:00:00")
        assert datetime.fromisoformat(end_str) == datetime.fromisoformat(f"{next_date} 11:30:00")
    for task_id in (same_range_a, same_range_b):
        assigned = worker_client.list_docs(
            "ToDo",
            fields=["name", "allocated_to"],
            filters={"reference_type": "Task", "reference_name": task_id, "status": "Open"},
        )
        assert len(assigned) == 1
        assert _as_str(assigned[0].get("allocated_to")) == worker_email

    assert _as_str(worker_client.get_doc("Project", migrated_job_2).get("service_site")) == site
    assert _as_str(worker_client.get_doc("Service Site", site).get("site_name")) == f"Depot Site {token}"
    assert worker_client.update_doc_response("Service Site", site, {"site_name": "Denied"}).status_code == 403

    # Historical completed task, submitted timesheet, and customer billing address remain untouched.
    assert _as_str(ca_client.get_doc("Task", completed_task).get("project")) == legacy_project
    ts_doc = ca_client.get_doc("Timesheet", historical_ts)
    assert _as_int(ts_doc.get("docstatus")) == 1
    assert _as_str(ts_doc.get("parent_project")) == legacy_project
    billing_links = _as_dict_list(ca_client.get_doc("Address", billing_addr).get("links"))
    assert {(row.get("link_doctype"), row.get("link_name")) for row in billing_links} == {("Customer", customer)}
    shipping_links = _as_dict_list(ca_client.get_doc("Address", project_shipping_addr).get("links"))
    assert {("Project", legacy_project), ("Service Site", site)} == {
        (row.get("link_doctype"), row.get("link_name")) for row in shipping_links
    }

    # Reverse unbooked migration for migrated_job_2 cleanly using the recorded mapping.
    assert ca_client.count_docs("Timesheet", filters={"parent_project": migrated_job_2, "docstatus": 1}) == 0
    assert ca_client.count_docs("Stock Entry", filters={"project": migrated_job_2, "docstatus": 1}) == 0
    for task_id in (same_range_a, same_range_b):
        ca_client.update_doc("Task", task_id, {"project": rollback_task_projects[task_id]})
    ca_client.delete_doc("Project", migrated_job_2)

    assert ca_client.get_doc_response("Project", migrated_job_2).status_code == 404
    assert _as_str(ca_client.get_doc("Task", same_range_a).get("project")) == legacy_project
    assert _as_str(ca_client.get_doc("Task", same_range_b).get("project")) == legacy_project
