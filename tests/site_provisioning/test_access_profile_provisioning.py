"""Scenario-bound sandbox acceptance tests for site_blueprint (UC-APP1 through UC-APP15)."""

import json
import subprocess
import uuid
from collections import defaultdict
from datetime import date, timedelta

import pytest
import requests
from syrupy.assertion import SnapshotAssertion

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

SPEC_ID = "project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning"
PERM_ACTIONS = (
    "select",
    "read",
    "write",
    "create",
    "delete",
    "submit",
    "cancel",
    "amend",
    "report",
    "export",
    "import",
    "share",
    "print",
    "email",
)
SYSTEM_ASSIGNED_ROLES = frozenset({"Administrator", "All", "Desk User", "Guest"})
STAFF_ONLY_ROLES = frozenset({"Employee", "Employee Self Service"})
INTEGRATION_ONLY_ROLES = frozenset({"Calendar Publisher Read"})


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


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
    if isinstance(value, str) and value:
        return float(value)
    return 0.0


def _as_dict_list(value: object) -> list[JsonObject]:
    if not isinstance(value, list):
        return []
    return [{str(k): v for k, v in item.items()} for item in value if isinstance(item, dict)]


def _extract_role_profiles(user_doc: JsonObject) -> set[str]:
    profiles = {_as_str(row.get("role_profile")) for row in _as_dict_list(user_doc.get("role_profiles"))}
    profiles.discard("")
    return profiles


def _extract_roles(doc: JsonObject) -> set[str]:
    roles = {_as_str(row.get("role")) for row in _as_dict_list(doc.get("roles"))}
    roles.discard("")
    return roles


def _ensure_sandbox_company(admin: FrappeSandboxClient) -> tuple[str, str]:
    """Return (company_name, company_abbr) from the sandbox site, failing if none exists."""
    companies = admin.list_docs("Company", fields=["name", "abbr"])
    for company in companies:
        if _as_str(company.get("name")) == admin.config.company:
            return _as_str(company["name"]), _as_str(company["abbr"])
    if companies:
        return _as_str(companies[0]["name"]), _as_str(companies[0]["abbr"])
    raise RuntimeError("sandbox site has no Company configured; run setup wizard before running acceptance tests")


def _create_sandbox_user(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    prefix: str,
    password: str,
    role_profile: str | None = None,
    roles: list[str] | None = None,
) -> tuple[str, FrappeSandboxClient]:
    email = f"{prefix}-{_uid()}@sandbox.test"
    payload: JsonObject = {
        "email": email,
        "first_name": prefix.title(),
        "send_welcome_email": 0,
        "enabled": 1,
        "user_type": "System User",
        "new_password": password,
    }
    if role_profile is not None:
        payload["role_profiles"] = [{"role_profile": role_profile}]
    if roles is not None:
        payload["roles"] = [{"role": role} for role in roles]
    admin.create_doc("User", payload)
    cleanup.track_doc("User", email)
    client = cleanup.track_client(admin.new_session_for(email, password))
    return email, client


def _create_worker_via_company_admin(
    admin: FrappeSandboxClient,
    company_admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    prefix: str,
    password: str,
    mixed_case_email: bool = False,
    with_hr_fields: bool = False,
) -> tuple[str, str, FrappeSandboxClient]:
    token = _uid()
    raw_email = f"{prefix.title()}.{token}@Sandbox.Test" if mixed_case_email else f"{prefix}-{token}@sandbox.test"
    canonical_email = raw_email.lower()

    emp_payload: JsonObject = {
        "first_name": f"{prefix.title()}{token}",
        "gender": _first_doc_name(admin, "Gender"),
        "date_of_birth": "1992-05-15",
        "date_of_joining": "2026-01-10",
        "company": company,
        "status": "Active",
    }
    if with_hr_fields:
        emp_payload.update(
            {
                "person_to_be_contacted": "Alex Emergency",
                "emergency_phone_number": "+31600000001",
                "relation": "Partner",
                "health_details": "No known allergies",
                "bank_name": "Test Bank",
                "bank_ac_no": "NL91ABNA0417164300",
                "iban": "NL91ABNA0417164300",
                "ctc": 54000,
                "personal_email": f"private-{token}@sandbox.test",
            }
        )

    emp = company_admin.create_doc("Employee", emp_payload)
    emp_name = _as_str(emp["name"])
    cleanup.track_doc("Employee", emp_name)

    assert _as_int(emp.get("create_user_permission")) == 0

    resp = company_admin.call_method(
        "erpnext.setup.doctype.employee.employee.create_user",
        json_body={"employee": emp_name, "email": raw_email, "create_user_permission": 0},
    )
    assert resp.status_code == 200, f"create_user failed ({resp.status_code}): {resp.text[:400]}"
    cleanup.track_doc("User", canonical_email)

    # Set password as Administrator without touching roles or role_profiles.
    admin.update_doc("User", canonical_email, {"new_password": password, "send_welcome_email": 0})
    worker_client = cleanup.track_client(admin.new_session_for(canonical_email, password))
    return emp_name, canonical_email, worker_client


def _first_doc_name(admin: FrappeSandboxClient, doctype: str, *, filters: object = None) -> str:
    rows = admin.list_docs(doctype, fields=["name"], filters=filters, limit=1)
    if not rows:
        raise RuntimeError(f"sandbox site is missing required master record for {doctype}")
    return _as_str(rows[0]["name"])


def _active_fiscal_year_date(admin: FrappeSandboxClient, company: str) -> str:
    """Return a valid date inside an enabled Fiscal Year covering `company`."""
    fiscal_years = admin.list_docs(
        "Fiscal Year",
        fields=["name", "year_start_date"],
        filters={"disabled": 0},
    )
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
    raise RuntimeError(f"sandbox site has no enabled Fiscal Year covering company '{company}'")


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP1")
def test_provision_uniform_access_profiles(admin_client: FrappeSandboxClient) -> None:
    """UC-APP1: Installing site_blueprint provisions both profiles, rules, and User.allow_rename=0."""
    companies_before = {c["name"] for c in admin_client.list_docs("Company", fields=["name"])}
    users_before = {u["name"] for u in admin_client.list_docs("User", fields=["name"])}

    installed_apps = admin_client.run_bench("list-apps")
    if "site_blueprint" not in installed_apps.split():
        admin_client.run_bench("install-app", "site_blueprint")

    company_admin_rp = admin_client.get_doc("Role Profile", "Company Admin")
    worker_rp = admin_client.get_doc("Role Profile", "Worker")
    ca_roles = _extract_roles(company_admin_rp)
    worker_roles = _extract_roles(worker_rp)

    assert "HR Manager" in ca_roles
    assert "Accounts Manager" in ca_roles
    assert "Stock Manager" in ca_roles
    assert "System Manager" not in ca_roles
    assert worker_roles == {"Employee"}
    assert "System Manager" not in worker_roles

    user_cdp = admin_client.list_docs(
        "Custom DocPerm",
        fields=["role", "permlevel", "read", "create", "write"],
        filters={"parent": "User", "role": "HR Manager", "permlevel": 0},
    )
    assert len(user_cdp) == 1
    assert _as_int(user_cdp[0]["read"]) == 1
    assert _as_int(user_cdp[0]["create"]) == 1
    assert _as_int(user_cdp[0]["write"]) == 0

    allow_rename_ps = admin_client.get_doc("Property Setter", "User-main-allow_rename")
    assert _as_str(allow_rename_ps.get("value")) == "0"

    cup_default_ps = admin_client.get_doc("Property Setter", "Employee-create_user_permission-default")
    assert _as_str(cup_default_ps.get("value")) == "0"

    bank_ps = admin_client.get_doc("Property Setter", "Employee-bank_ac_no-permlevel")
    assert _as_str(bank_ps.get("value")) == "3"

    val_ps = admin_client.get_doc("Property Setter", "Item-valuation_rate-permlevel")
    assert _as_str(val_ps.get("value")) == "3"

    assert admin_client.count_docs("User Permission") == 0
    companies_after = {c["name"] for c in admin_client.list_docs("Company", fields=["name"])}
    users_after = {u["name"] for u in admin_client.list_docs("User", fields=["name"])}
    assert companies_after == companies_before
    assert users_after == users_before


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP2")
def test_reapply_blueprint_idempotently_on_migration(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP2: Repeated bench migrate converges blueprint rules without duplicates or disturbing site data."""
    token = _uid()
    customer_group = _first_doc_name(admin_client, "Customer Group", filters={"is_group": 0})
    territory = _first_doc_name(admin_client, "Territory", filters={"is_group": 0})

    customer = admin_client.create_doc(
        "Customer",
        {
            "customer_name": f"Idempotency Customer {token}",
            "customer_type": "Company",
            "customer_group": customer_group,
            "territory": territory,
        },
    )
    customer_name = _as_str(customer["name"])
    cleanup.track_doc("Customer", customer_name)

    existing_email, _ = _create_sandbox_user(
        admin_client,
        cleanup,
        prefix="migrate-check",
        role_profile="Company Admin",
        password=f"MigratePw!{token}",
    )

    custom_field = admin_client.create_doc(
        "Custom Field",
        {
            "dt": "Customer",
            "fieldname": f"sandbox_note_{token}",
            "label": f"Sandbox Note {token}",
            "fieldtype": "Data",
            "insert_after": "customer_name",
        },
    )
    cf_name = _as_str(custom_field["name"])
    cleanup.track_doc("Custom Field", cf_name)

    unrelated_ps = admin_client.create_doc(
        "Property Setter",
        {
            "doctype_or_field": "DocField",
            "doc_type": "Customer",
            "field_name": "customer_name",
            "property": "bold",
            "property_type": "Check",
            "value": "1",
        },
    )
    unrelated_ps_name = _as_str(unrelated_ps["name"])
    cleanup.track_doc("Property Setter", unrelated_ps_name)

    governed_sample = (
        "User",
        "Employee",
        "Item",
        "Timesheet",
        "Stock Entry",
        "Material Request",
        "Leave Application",
    )
    cdp_counts_before = {
        dt: admin_client.count_docs("Custom DocPerm", filters={"parent": dt}) for dt in governed_sample
    }
    blueprint_ps_before = admin_client.count_docs("Property Setter", filters={"module": "Site Blueprint"})

    # Perturb blueprint-owned rules before migration to prove convergence (not mere retention):
    # 1. Flip Employee read=0 on Employee Custom DocPerm and add a stray Custom DocPerm row.
    emp_perm_rows = admin_client.list_docs(
        "Custom DocPerm",
        fields=["name", "read"],
        filters={"parent": "Employee", "role": "Employee", "permlevel": 0},
    )
    assert len(emp_perm_rows) == 1
    assert _as_int(emp_perm_rows[0]["read"]) == 1
    emp_perm_name = _as_str(emp_perm_rows[0]["name"])
    admin_client.update_doc("Custom DocPerm", emp_perm_name, {"read": 0})
    stray_perm = admin_client.create_doc(
        "Custom DocPerm",
        {
            "parent": "Employee",
            "parentfield": "permissions",
            "parenttype": "DocType",
            "role": "Guest",
            "permlevel": 0,
            "select": 1,
        },
    )
    cleanup.track_doc("Custom DocPerm", _as_str(stray_perm["name"]))

    # 2. Perturb a blueprint-owned field permlevel Property Setter on Employee.
    admin_client.update_doc("Property Setter", "Employee-bank_ac_no-permlevel", {"value": "0"})
    cleanup.track_restore(
        lambda: admin_client.update_doc("Property Setter", "Employee-bank_ac_no-permlevel", {"value": "3"})
    )

    # 3. Toggle allow_rename to 1 so migration proves convergence back to 0.
    admin_client.update_doc("Property Setter", "User-main-allow_rename", {"value": "1"})
    cleanup.track_restore(lambda: admin_client.update_doc("Property Setter", "User-main-allow_rename", {"value": "0"}))

    admin_client.run_bench("migrate")
    admin_client.run_bench("migrate")

    cdp_counts_after = {dt: admin_client.count_docs("Custom DocPerm", filters={"parent": dt}) for dt in governed_sample}
    assert cdp_counts_after == cdp_counts_before
    assert admin_client.count_docs("Property Setter", filters={"module": "Site Blueprint"}) == blueprint_ps_before
    assert admin_client.count_docs("Custom DocPerm", filters={"parent": "Employee", "role": "Guest"}) == 0

    emp_perm_after = admin_client.list_docs(
        "Custom DocPerm",
        fields=["read"],
        filters={"parent": "Employee", "role": "Employee", "permlevel": 0},
    )
    assert len(emp_perm_after) == 1
    assert _as_int(emp_perm_after[0]["read"]) == 1
    assert _as_int(admin_client.get_doc("Property Setter", "Employee-bank_ac_no-permlevel").get("value")) == 3
    assert _as_int(admin_client.get_doc("Property Setter", "User-main-allow_rename").get("value")) == 0
    assert admin_client.get_doc("Customer", customer_name).get("customer_name") == customer.get("customer_name")
    assert _extract_role_profiles(admin_client.get_doc("User", existing_email)) == {"Company Admin"}
    assert admin_client.get_doc_response("Custom Field", cf_name).status_code == 200
    assert _as_int(admin_client.get_doc("Property Setter", unrelated_ps_name).get("value")) == 1


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP3")
def test_company_admin_business_operations_and_worker_onboarding(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP3: Company Admin runs business ops, configures business settings, and onboards/offboards staff."""
    company, abbr = _ensure_sandbox_company(admin_client)
    token = _uid()
    _, ca_client = _create_sandbox_user(
        admin_client,
        cleanup,
        prefix="ca-ops",
        role_profile="Company Admin",
        password=f"CaOpsPw!{token}",
    )

    customer_group = _first_doc_name(admin_client, "Customer Group", filters={"is_group": 0})
    territory = _first_doc_name(admin_client, "Territory", filters={"is_group": 0})
    item_group = _first_doc_name(admin_client, "Item Group", filters={"is_group": 0})
    uom = _first_doc_name(admin_client, "UOM")

    customer = ca_client.create_doc(
        "Customer",
        {
            "customer_name": f"Ops Customer {token}",
            "customer_type": "Company",
            "customer_group": customer_group,
            "territory": territory,
        },
    )
    cleanup.track_doc("Customer", _as_str(customer["name"]))

    item = ca_client.create_doc(
        "Item",
        {
            "item_code": f"OPS-ITEM-{token}",
            "item_name": f"Ops Item {token}",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 1,
            "valuation_rate": 42.5,
            "standard_rate": 85.0,
        },
    )
    item_code = _as_str(item["name"])
    cleanup.track_doc("Item", item_code)

    # Non-Material Request pricing/item-details operations stay unmodified for Company Admin (dict and JSON string payloads).
    company_currency = _as_str(admin_client.get_doc("Company", company).get("default_currency")) or "EUR"
    tx_date = _active_fiscal_year_date(admin_client, company)
    selling_price = ca_client.create_doc(
        "Item Price",
        {
            "item_code": item_code,
            "price_list": "Standard Selling",
            "price_list_rate": 85.0,
            "selling": 1,
            "currency": company_currency,
            "valid_from": tx_date,
        },
    )
    cleanup.track_doc("Item Price", _as_str(selling_price["name"]))

    si_item_details_ctx: JsonObject = {
        "doctype": "Sales Invoice",
        "item_code": item_code,
        "company": company,
        "customer": _as_str(customer["name"]),
        "selling_price_list": "Standard Selling",
        "price_list_currency": company_currency,
        "currency": company_currency,
        "conversion_rate": 1,
        "plc_conversion_rate": 1,
        "transaction_date": tx_date,
        "qty": 1,
        "uom": uom,
    }
    si_details_resp = ca_client.call_method(
        "erpnext.stock.get_item_details.get_item_details",
        json_body={
            "ctx": si_item_details_ctx,
            "doc": json.dumps({"doctype": "Sales Invoice", "company": company, "customer": _as_str(customer["name"])}),
        },
    )
    assert si_details_resp.status_code == 200
    si_details_msg = si_details_resp.json().get("message")
    assert isinstance(si_details_msg, dict)
    assert _as_str(si_details_msg.get("item_code")) == item_code
    assert _as_float(si_details_msg.get("price_list_rate")) == 85.0

    po_details_resp = ca_client.call_method(
        "erpnext.stock.get_item_details.get_item_details",
        json_body={
            "ctx": json.dumps(
                {
                    "doctype": "Purchase Order",
                    "item_code": item_code,
                    "company": company,
                    "buying_price_list": "Standard Buying",
                    "currency": company_currency,
                    "conversion_rate": 1,
                    "plc_conversion_rate": 1,
                    "qty": 1,
                }
            ),
            "doc": {"doctype": "Purchase Order", "company": company},
        },
    )
    assert po_details_resp.status_code == 200
    po_details_msg = po_details_resp.json().get("message")
    assert isinstance(po_details_msg, dict)
    assert _as_str(po_details_msg.get("item_code")) == item_code

    si_apl_resp = ca_client.call_method(
        "erpnext.stock.get_item_details.apply_price_list",
        json_body={
            "ctx": {
                "doctype": "Sales Invoice",
                "company": company,
                "customer": _as_str(customer["name"]),
                "price_list": "Standard Selling",
                "price_list_currency": company_currency,
                "currency": company_currency,
                "conversion_rate": 1,
                "plc_conversion_rate": 1,
                "transaction_date": tx_date,
                "items": [
                    {
                        "doctype": "Sales Invoice Item",
                        "item_code": item_code,
                        "qty": 1,
                        "uom": uom,
                        "stock_uom": uom,
                        "conversion_factor": 1,
                    }
                ],
            }
        },
    )
    assert si_apl_resp.status_code == 200
    si_apl_msg = si_apl_resp.json().get("message")
    assert isinstance(si_apl_msg, dict)
    si_apl_children = _as_dict_list(si_apl_msg.get("children"))
    assert len(si_apl_children) == 1
    assert _as_float(si_apl_children[0].get("price_list_rate")) == 85.0

    si_non_mr_helpers: tuple[tuple[str, JsonObject], ...] = (
        (
            "erpnext.stock.get_item_details.get_batch_based_item_price",
            {
                "pctx": {
                    "doctype": "Sales Invoice",
                    "company": company,
                    "price_list": "Standard Selling",
                    "item_code": item_code,
                    "uom": uom,
                },
                "item_code": item_code,
            },
        ),
        (
            "erpnext.stock.get_item_details.get_blanket_order_details",
            {
                "ctx": {
                    "doctype": "Sales Invoice",
                    "company": company,
                    "customer": _as_str(customer["name"]),
                    "item_code": item_code,
                }
            },
        ),
        (
            "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule",
            {
                "args": json.dumps(
                    {
                        "doctype": "Sales Invoice",
                        "company": company,
                        "customer": _as_str(customer["name"]),
                        "price_list": "Standard Selling",
                        "currency": company_currency,
                        "conversion_rate": 1,
                        "plc_conversion_rate": 1,
                        "transaction_date": tx_date,
                        "items": [{"doctype": "Sales Invoice Item", "item_code": item_code, "qty": 1, "uom": uom}],
                    }
                )
            },
        ),
        (
            "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rule_for_item",
            {
                "pricing_rules": "[]",
                "item_details": {
                    "doctype": "Sales Invoice Item",
                    "parenttype": "Sales Invoice",
                    "item_code": item_code,
                },
                "item_code": item_code,
            },
        ),
        (
            "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rules",
            {
                "item_list": json.dumps(
                    [
                        {
                            "doctype": "Sales Invoice Item",
                            "parenttype": "Sales Invoice",
                            "item_code": item_code,
                            "pricing_rules": "",
                        }
                    ]
                )
            },
        ),
    )
    for helper_method, helper_body in si_non_mr_helpers:
        helper_resp = ca_client.call_method(helper_method, json_body=helper_body)
        assert helper_resp.status_code == 200, (
            f"{helper_method} failed ({helper_resp.status_code}): {helper_resp.text[:300]}"
        )

    warehouse = ca_client.create_doc(
        "Warehouse",
        {
            "warehouse_name": f"Ops Store {token}",
            "company": company,
            "parent_warehouse": f"All Warehouses - {abbr}",
        },
    )
    cleanup.track_doc("Warehouse", _as_str(warehouse["name"]))

    project = ca_client.create_doc(
        "Project",
        {
            "project_name": f"Ops Project {token}",
            "company": company,
            "customer": _as_str(customer["name"]),
        },
    )
    cleanup.track_doc("Project", _as_str(project["name"]))

    selling_before = _as_int(ca_client.get_doc("Selling Settings", "Selling Settings").get("allow_multiple_items"))
    toggled = 0 if selling_before else 1
    ca_client.update_doc("Selling Settings", "Selling Settings", {"allow_multiple_items": toggled})
    cleanup.track_restore(
        lambda: admin_client.update_doc(
            "Selling Settings", "Selling Settings", {"allow_multiple_items": selling_before}
        )
    )
    assert _as_int(ca_client.get_doc("Selling Settings", "Selling Settings").get("allow_multiple_items")) == toggled

    tax_cat = ca_client.create_doc("Tax Category", {"title": f"Ops Tax Cat {token}"})
    cleanup.track_doc("Tax Category", _as_str(tax_cat["name"]))

    # Staff onboarding with mixed-case email input proves case-insensitive Employee lookup + Worker assignment.
    _, worker_email, _ = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="onboarded",
        password=f"WorkerPw!{token}",
        mixed_case_email=True,
    )
    worker_user = admin_client.get_doc("User", worker_email)
    assert _extract_role_profiles(worker_user) == {"Worker"}
    assert "Employee" in _extract_roles(worker_user)
    assert admin_client.count_docs("User Permission", filters={"user": worker_email}) == 0

    # Departing staff: marking Employee Left disables the linked User login.
    departing_emp, departing_email, _ = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="departing",
        password=f"DepartPw!{token}",
    )
    ca_client.update_doc(
        "Employee",
        departing_emp,
        {"status": "Left", "relieving_date": "2026-12-01"},
    )
    assert _as_int(admin_client.get_doc("User", departing_email).get("enabled")) == 0


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP4")
def test_company_admin_refused_system_and_access_changes(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP4: Company Admin is refused system settings, access/user mutations, code/layout, integrations, imports."""
    company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()
    _, ca_client = _create_sandbox_user(
        admin_client,
        cleanup,
        prefix="ca-deny",
        role_profile="Company Admin",
        password=f"CaDenyPw!{token}",
    )
    _, worker_email, _ = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="target-worker",
        password=f"TargetPw!{token}",
    )

    # 1. Change company statement / system settings
    sys_settings_before = admin_client.get_doc("System Settings", "System Settings")
    resp_sys = ca_client.update_doc_response(
        "System Settings",
        "System Settings",
        {"system_name": f"Unauthorized-{token}"},
    )
    assert resp_sys.status_code == 403
    assert admin_client.get_doc("System Settings", "System Settings").get("system_name") == sys_settings_before.get(
        "system_name"
    )

    # 2. Assign/change roles or role profiles or create User Permission
    resp_rp = ca_client.update_doc_response(
        "User",
        worker_email,
        {"role_profiles": [{"role_profile": "Company Admin"}]},
    )
    assert resp_rp.status_code == 403
    assert _extract_role_profiles(admin_client.get_doc("User", worker_email)) == {"Worker"}

    resp_up = ca_client.create_doc_response(
        "User Permission",
        {"user": worker_email, "allow": "Company", "for_value": company},
    )
    assert resp_up.status_code == 403
    assert admin_client.count_docs("User Permission", filters={"user": worker_email}) == 0

    # 3. Modify another person's login or rename a login
    before_first_name = admin_client.get_doc("User", worker_email).get("first_name")
    resp_mod_user = ca_client.update_doc_response("User", worker_email, {"first_name": "Tampered"})
    assert resp_mod_user.status_code == 403
    assert admin_client.get_doc("User", worker_email).get("first_name") == before_first_name

    renamed_email = f"renamed-{token}@sandbox.test"
    resp_rename = ca_client.call_method(
        "frappe.client.rename_doc",
        json_body={"doctype": "User", "old_name": worker_email, "new_name": renamed_email},
    )
    assert resp_rename.status_code >= 400
    assert admin_client.get_doc_response("User", worker_email).status_code == 200
    assert admin_client.get_doc_response("User", renamed_email).status_code == 404

    # 4. Add a custom field, script, workflow, or print layout
    assert (
        ca_client.create_doc_response(
            "Custom Field",
            {"dt": "Customer", "fieldname": f"denied_{token}", "label": "Denied", "fieldtype": "Data"},
        ).status_code
        == 403
    )
    assert (
        ca_client.create_doc_response(
            "Client Script",
            {"name": f"denied-script-{token}", "dt": "Customer", "script": "console.log(1);"},
        ).status_code
        == 403
    )
    assert (
        ca_client.create_doc_response(
            "Workflow",
            {"workflow_name": f"denied-wf-{token}", "document_type": "Customer"},
        ).status_code
        == 403
    )
    assert (
        ca_client.create_doc_response(
            "Print Format",
            {"name": f"denied-pf-{token}", "doc_type": "Customer", "custom_format": 1},
        ).status_code
        == 403
    )

    # 5. Configure an integration or start a bulk import
    assert (
        ca_client.create_doc_response(
            "Webhook",
            {
                "webhook_doctype": "Customer",
                "webhook_docevent": "after_insert",
                "request_url": "https://example.invalid/hook",
            },
        ).status_code
        == 403
    )
    assert (
        ca_client.create_doc_response(
            "Data Import",
            {"reference_doctype": "Customer", "import_type": "Insert New Records"},
        ).status_code
        == 403
    )


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP5")
def test_worker_site_work_visibility_and_own_entry_writes(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP5: Worker reads shared site context with private/financial fields hidden and writes own entries."""
    company, abbr = _ensure_sandbox_company(admin_client)
    token = _uid()
    _, ca_client = _create_sandbox_user(
        admin_client,
        cleanup,
        prefix="ca-w5",
        role_profile="Company Admin",
        password=f"CaW5Pw!{token}",
    )

    worker_a_emp, worker_a_email, worker_a = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="worker-a",
        password=f"WorkerAPw!{token}",
    )
    colleague_emp, _, colleague = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="worker-b",
        password=f"WorkerBPw!{token}",
        with_hr_fields=True,
    )

    customer_group = _first_doc_name(admin_client, "Customer Group", filters={"is_group": 0})
    territory = _first_doc_name(admin_client, "Territory", filters={"is_group": 0})
    item_group = _first_doc_name(admin_client, "Item Group", filters={"is_group": 0})
    uom = _first_doc_name(admin_client, "UOM")
    activity_type = _first_doc_name(admin_client, "Activity Type")

    customer = ca_client.create_doc(
        "Customer",
        {
            "customer_name": f"Site Customer {token}",
            "customer_type": "Company",
            "customer_group": customer_group,
            "territory": territory,
        },
    )
    customer_name = _as_str(customer["name"])
    cleanup.track_doc("Customer", customer_name)

    address = ca_client.create_doc(
        "Address",
        {
            "address_title": f"Site Address {token}",
            "address_type": "Office",
            "address_line1": "100 Main Street",
            "city": "Utrecht",
            "country": _first_doc_name(admin_client, "Country"),
            "links": [{"link_doctype": "Customer", "link_name": customer_name}],
        },
    )
    address_name = _as_str(address["name"])
    cleanup.track_doc("Address", address_name)

    item = ca_client.create_doc(
        "Item",
        {
            "item_code": f"SITE-MAT-{token}",
            "item_name": f"Site Material {token}",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 1,
            "valuation_rate": 37.5,
            "standard_rate": 75.0,
        },
    )
    item_code = _as_str(item["name"])
    cleanup.track_doc("Item", item_code)

    src_wh = ca_client.create_doc(
        "Warehouse",
        {
            "warehouse_name": f"Source Store {token}",
            "company": company,
            "parent_warehouse": f"All Warehouses - {abbr}",
        },
    )
    src_wh_name = _as_str(src_wh["name"])
    cleanup.track_doc("Warehouse", src_wh_name)

    dst_wh = ca_client.create_doc(
        "Warehouse",
        {
            "warehouse_name": f"Van Store {token}",
            "company": company,
            "parent_warehouse": f"All Warehouses - {abbr}",
        },
    )
    dst_wh_name = _as_str(dst_wh["name"])
    cleanup.track_doc("Warehouse", dst_wh_name)

    project = ca_client.create_doc(
        "Project",
        {
            "project_name": f"Site Job {token}",
            "company": company,
            "customer": customer_name,
            "estimated_costing": 12500.0,
        },
    )
    project_name = _as_str(project["name"])
    cleanup.track_doc("Project", project_name)

    mr_date = _active_fiscal_year_date(admin_client, company)
    colleague_mr = colleague.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 3,
                    "warehouse": src_wh_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    colleague_mr_name = _as_str(colleague_mr["name"])
    cleanup.track_doc("Material Request", colleague_mr_name)
    colleague_mr_for_ca = ca_client.get_doc("Material Request", colleague_mr_name)
    colleague_mr_items = _as_dict_list(colleague_mr_for_ca.get("items"))
    assert len(colleague_mr_items) == 1
    colleague_mr_items[0]["rate"] = 37.5
    colleague_mr_items[0]["price_list_rate"] = 40.0
    colleague_mr_items[0]["amount"] = 112.5
    ca_client.update_doc("Material Request", colleague_mr_name, {"items": colleague_mr_items})

    colleague_leave = colleague.create_doc(
        "Leave Application",
        {
            "employee": colleague_emp,
            "leave_type": "Leave Without Pay",
            "from_date": "2026-12-18",
            "to_date": "2026-12-18",
            "description": "Family appointment",
            "company": company,
        },
    )
    colleague_leave_name = _as_str(colleague_leave["name"])
    cleanup.track_doc("Leave Application", colleague_leave_name)

    public_event = colleague.create_doc(
        "Event",
        {
            "subject": f"Site Briefing {token}",
            "starts_on": "2026-12-19 09:00:00",
            "event_type": "Public",
        },
    )
    public_event_name = _as_str(public_event["name"])
    cleanup.track_doc("Event", public_event_name)

    # Shared site-work reads + field hiding comparison (Worker vs Company Admin)
    worker_colleague_view = worker_a.get_doc("Employee", colleague_emp)
    ca_colleague_view = ca_client.get_doc("Employee", colleague_emp)
    assert _as_str(worker_colleague_view.get("date_of_birth"))
    assert _as_str(worker_colleague_view.get("person_to_be_contacted"))
    assert _as_str(worker_colleague_view.get("health_details"))
    assert not _as_str(worker_colleague_view.get("bank_ac_no"))
    assert not _as_str(worker_colleague_view.get("bank_name"))
    assert not _as_str(worker_colleague_view.get("iban"))
    assert not _as_str(worker_colleague_view.get("personal_email"))
    assert _as_float(worker_colleague_view.get("ctc")) == 0.0
    assert _as_str(ca_colleague_view.get("bank_ac_no"))
    assert _as_str(ca_colleague_view.get("bank_name"))
    assert _as_str(ca_colleague_view.get("iban"))
    assert _as_str(ca_colleague_view.get("personal_email"))
    assert _as_float(ca_colleague_view.get("ctc")) > 0.0

    worker_item_view = worker_a.get_doc("Item", item_code)
    ca_item_view = ca_client.get_doc("Item", item_code)
    assert _as_float(worker_item_view.get("valuation_rate")) == 0.0
    assert _as_float(worker_item_view.get("standard_rate")) == 0.0
    assert _as_float(ca_item_view.get("valuation_rate")) == 37.5
    assert _as_float(ca_item_view.get("standard_rate")) == 75.0

    assert (
        worker_a.list_docs_response("Bin", fields=["name", "item_code", "warehouse", "actual_qty"]).status_code == 200
    )
    assert _as_str(worker_a.get_doc("Customer", customer_name).get("name")) == customer_name
    assert _as_str(worker_a.get_doc("Address", address_name).get("name")) == address_name

    worker_project_view = worker_a.get_doc("Project", project_name)
    assert _as_str(worker_project_view.get("name")) == project_name
    assert _as_float(worker_project_view.get("estimated_costing")) == 0.0

    worker_colleague_mr = worker_a.get_doc("Material Request", colleague_mr_name)
    assert _as_str(worker_colleague_mr.get("name")) == colleague_mr_name
    worker_listed_mr_names = {
        _as_str(row.get("name")) for row in worker_a.list_docs("Material Request", fields=["name"])
    }
    assert colleague_mr_name in worker_listed_mr_names
    worker_mr_items = _as_dict_list(worker_colleague_mr.get("items"))
    assert len(worker_mr_items) == 1
    assert _as_float(worker_mr_items[0].get("rate")) == 0.0
    assert _as_float(worker_mr_items[0].get("price_list_rate")) == 0.0
    assert _as_float(worker_mr_items[0].get("amount")) == 0.0

    ca_colleague_mr = ca_client.get_doc("Material Request", colleague_mr_name)
    ca_mr_items = _as_dict_list(ca_colleague_mr.get("items"))
    assert len(ca_mr_items) == 1
    assert _as_float(ca_mr_items[0].get("rate")) == 37.5
    assert _as_float(ca_mr_items[0].get("price_list_rate")) == 40.0
    assert _as_float(ca_mr_items[0].get("amount")) == 112.5

    # Hidden Material Request Item price fields stay inaccessible across list/aggregate/filter/group/order/client.get routes
    blocked_mr_queries: tuple[JsonObject, ...] = (
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["parent", {"SUM": "amount"}],
            "group_by": "parent",
        },
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["parent", {"SUM": "rate"}],
            "group_by": "parent",
        },
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["parent", {"MAX": "price_list_rate"}],
            "group_by": "parent",
        },
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["name", "parent"],
            "filters": [["rate", "=", 37.5]],
        },
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["parent"],
            "group_by": "rate",
        },
        {
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["name", "parent"],
            "order_by": "rate desc",
        },
    )
    for mr_query_body in blocked_mr_queries:
        assert worker_a.call_method("frappe.client.get_list", json_body=mr_query_body).status_code == 403

    assert (
        worker_a.request(
            "GET",
            "/api/resource/Material%20Request%20Item",
            params={
                "parent": "Material Request",
                "fields": json.dumps(["parent", {"SUM": "amount"}]),
                "group_by": "parent",
            },
        ).status_code
        == 403
    )
    assert (
        worker_a.request(
            "GET",
            "/api/resource/Material%20Request%20Item",
            params={
                "parent": "Material Request",
                "fields": json.dumps(["name", "parent"]),
                "filters": json.dumps([["rate", "=", 37.5]]),
            },
        ).status_code
        == 403
    )

    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={
                "doctype": "Material Request Item",
                "parent": "Material Request",
                "filters": {"rate": 37.5},
            },
        ).status_code
        == 403
    )
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={"doctype": "Material Request Item", "filters": {"rate": 37.5}},
        ).status_code
        == 403
    )

    # Non-hidden parent-less client.get filter lookup still succeeds with prices zeroed
    worker_mr_item_get = worker_a.call_method(
        "frappe.client.get",
        json_body={"doctype": "Material Request Item", "filters": {"item_code": item_code}},
    )
    assert worker_mr_item_get.status_code == 200
    worker_mr_item_msg = worker_mr_item_get.json().get("message")
    assert isinstance(worker_mr_item_msg, dict)
    assert _as_float(worker_mr_item_msg.get("rate")) == 0.0
    assert _as_float(worker_mr_item_msg.get("price_list_rate")) == 0.0
    assert _as_float(worker_mr_item_msg.get("amount")) == 0.0

    # Company Admin reads real values through the same aggregate and equality-filter queries
    ca_mr_agg_resp = ca_client.call_method(
        "frappe.client.get_list",
        json_body={
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["parent", {"SUM": "amount"}],
            "filters": [["parent", "=", colleague_mr_name]],
            "group_by": "parent",
        },
    )
    assert ca_mr_agg_resp.status_code == 200
    ca_mr_agg_rows = _as_dict_list(ca_mr_agg_resp.json().get("message"))
    assert len(ca_mr_agg_rows) == 1
    ca_mr_agg_vals = [_as_float(val) for key, val in ca_mr_agg_rows[0].items() if key != "parent"]
    assert ca_mr_agg_vals == [112.5]

    ca_mr_filter_resp = ca_client.call_method(
        "frappe.client.get_list",
        json_body={
            "doctype": "Material Request Item",
            "parent": "Material Request",
            "fields": ["name", "parent"],
            "filters": [["parent", "=", colleague_mr_name], ["rate", "=", 37.5]],
        },
    )
    assert ca_mr_filter_resp.status_code == 200
    ca_mr_filter_rows = _as_dict_list(ca_mr_filter_resp.json().get("message"))
    assert len(ca_mr_filter_rows) == 1
    assert _as_str(ca_mr_filter_rows[0].get("parent")) == colleague_mr_name

    # Material Request pricing helpers: get_item_details strips prices for Worker; pure pricing helpers return 403
    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    company_currency = _as_str(admin_client.get_doc("Company", company).get("default_currency")) or "EUR"
    item_price = ca_client.create_doc(
        "Item Price",
        {
            "item_code": item_code,
            "price_list": "Standard Buying",
            "price_list_rate": 8.4,
            "buying": 1,
            "currency": company_currency,
            "valid_from": mr_date,
        },
    )
    cleanup.track_doc("Item Price", _as_str(item_price["name"]))

    mr_item_details_ctx: JsonObject = {
        "item_code": item_code,
        "company": company,
        "doctype": "Material Request",
        "buying_price_list": "Standard Buying",
        "currency": company_currency,
        "qty": 1,
        "conversion_rate": 1,
        "plc_conversion_rate": 1,
    }
    worker_details_resp = worker_a.call_method(
        "erpnext.stock.get_item_details.get_item_details",
        json_body={"ctx": mr_item_details_ctx},
    )
    assert worker_details_resp.status_code == 200
    _assert_mr_item_details_prices_stripped(
        worker_details_resp.json().get("message"),
        item_code=item_code,
        context="Worker REST v1 erpnext.stock.get_item_details.get_item_details",
    )

    # Production alias (REST v1, REST v2 direct + doctype-expanded, MCP) and test-module aliases for get_item_details.
    for surface, value in _call_method_all_surfaces(
        worker_a,
        "erpnext.stock.doctype.packed_item.packed_item.get_item_details",
        {"ctx": mr_item_details_ctx},
        label="Worker",
        req_id=31,
    ):
        _assert_mr_item_details_prices_stripped(
            value,
            item_code=item_code,
            context=f"Worker {surface} packed_item.get_item_details",
        )
    v2_packed_resp = _call_method_v2(worker_a, "Packed%20Item/get_item_details", json_body={"ctx": mr_item_details_ctx})
    assert v2_packed_resp.status_code == 200, (
        f"Worker REST v2 Packed Item/get_item_details returned {v2_packed_resp.status_code}: {v2_packed_resp.text[:300]}"
    )
    _assert_mr_item_details_prices_stripped(
        v2_packed_resp.json().get("data"),
        item_code=item_code,
        context="Worker REST v2 Packed Item/get_item_details",
    )
    for alias_method in (
        "erpnext.accounts.doctype.pricing_rule.test_pricing_rule.get_item_details",
        "erpnext.stock.doctype.batch.test_batch.get_item_details",
        "erpnext.stock.doctype.item.test_item.get_item_details",
        "erpnext.stock.tests.test_get_item_details.get_item_details",
    ):
        alias_resp = worker_a.call_method(alias_method, json_body={"ctx": mr_item_details_ctx})
        assert alias_resp.status_code == 200, (
            f"Worker REST v1 {alias_method} returned {alias_resp.status_code}: {alias_resp.text[:300]}"
        )
        _assert_mr_item_details_prices_stripped(
            alias_resp.json().get("message"),
            item_code=item_code,
            context=f"Worker REST v1 {alias_method}",
        )

    ca_details_resp = ca_client.call_method(
        "erpnext.stock.get_item_details.get_item_details",
        json_body={"ctx": mr_item_details_ctx},
    )
    assert ca_details_resp.status_code == 200
    ca_details_msg = ca_details_resp.json().get("message")
    assert isinstance(ca_details_msg, dict)
    assert _as_float(ca_details_msg.get("price_list_rate")) == 8.4
    assert _as_float(ca_details_msg.get("rate")) == 8.4

    apply_price_list_ctx: JsonObject = {
        "doctype": "Material Request",
        "company": company,
        "price_list": "Standard Buying",
        "price_list_currency": company_currency,
        "currency": company_currency,
        "conversion_rate": 1,
        "plc_conversion_rate": 1,
        "transaction_date": mr_date,
        "items": [
            {
                "doctype": "Material Request Item",
                "item_code": item_code,
                "qty": 1,
                "uom": uom,
                "stock_uom": uom,
                "conversion_factor": 1,
            }
        ],
    }
    batch_price_body: JsonObject = {
        "pctx": {
            "doctype": "Material Request",
            "company": company,
            "price_list": "Standard Buying",
            "item_code": item_code,
        },
        "item_code": item_code,
    }
    blanket_order_body: JsonObject = {
        "ctx": {
            "doctype": "Material Request",
            "company": company,
            "item_code": item_code,
        }
    }
    pricing_rule_body: JsonObject = {
        "args": {
            "doctype": "Material Request",
            "company": company,
            "currency": company_currency,
            "items": [{"doctype": "Material Request Item", "item_code": item_code, "qty": 1}],
        }
    }
    assert (
        worker_a.call_method(
            "erpnext.stock.get_item_details.apply_price_list",
            json_body={"ctx": apply_price_list_ctx},
        ).status_code
        == 403
    )
    _assert_v1_denied(
        worker_a,
        "erpnext.accounts.doctype.pricing_rule.test_pricing_rule.apply_price_list",
        {"ctx": apply_price_list_ctx},
    )
    assert (
        worker_a.call_method(
            "erpnext.stock.get_item_details.get_batch_based_item_price",
            json_body=batch_price_body,
        ).status_code
        == 403
    )
    assert (
        worker_a.call_method(
            "erpnext.stock.get_item_details.get_blanket_order_details",
            json_body=blanket_order_body,
        ).status_code
        == 403
    )
    _assert_v1_denied(
        worker_a,
        "erpnext.manufacturing.doctype.blanket_order.test_blanket_order.get_blanket_order_details",
        blanket_order_body,
    )
    assert (
        worker_a.call_method(
            "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule",
            json_body=pricing_rule_body,
        ).status_code
        == 403
    )
    _assert_v1_denied(
        worker_a,
        "erpnext.accounts.doctype.coupon_code.test_coupon_code.apply_pricing_rule",
        pricing_rule_body,
    )

    ca_apl_resp = ca_client.call_method(
        "erpnext.stock.get_item_details.apply_price_list",
        json_body={"ctx": apply_price_list_ctx},
    )
    assert ca_apl_resp.status_code == 200
    ca_apl_msg = ca_apl_resp.json().get("message")
    assert isinstance(ca_apl_msg, dict)
    ca_apl_children = _as_dict_list(ca_apl_msg.get("children"))
    assert len(ca_apl_children) == 1
    assert _as_float(ca_apl_children[0].get("price_list_rate")) == 8.4

    # Material Request -> Stock Entry mappers strip hidden valuation fields for Worker while Company Admin sees them
    transfer_mr = ca_client.create_doc(
        "Material Request",
        {
            "material_request_type": "Material Transfer",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 2,
                    "from_warehouse": src_wh_name,
                    "warehouse": dst_wh_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    transfer_mr_name = _as_str(transfer_mr["name"])
    cleanup.track_doc("Material Request", transfer_mr_name)
    assert ca_client.submit_doc_response("Material Request", transfer_mr_name).status_code == 200

    mr_mappers: tuple[tuple[str, JsonObject], ...] = (
        (
            "erpnext.stock.doctype.material_request.material_request.make_stock_entry",
            {"source_name": transfer_mr_name},
        ),
        (
            "erpnext.stock.doctype.material_request.material_request.make_in_transit_stock_entry",
            {"source_name": transfer_mr_name, "in_transit_warehouse": dst_wh_name},
        ),
    )
    for mapper_method, mapper_body in mr_mappers:
        worker_mapped = worker_a.call_method(mapper_method, json_body=mapper_body)
        assert worker_mapped.status_code == 200
        _assert_mr_mapped_stock_entry_stripped(
            worker_mapped.json().get("message"),
            context=f"Worker REST v1 {mapper_method}",
        )

        ca_mapped = ca_client.call_method(mapper_method, json_body=mapper_body)
        assert ca_mapped.status_code == 200
        ca_mapped_msg = ca_mapped.json().get("message")
        assert isinstance(ca_mapped_msg, dict)
        ca_mapped_items = _as_dict_list(ca_mapped_msg.get("items"))
        assert len(ca_mapped_items) == 1
        assert _as_float(ca_mapped_items[0].get("basic_rate")) == 37.5
        assert _as_float(ca_mapped_items[0].get("amount")) > 0.0

    mr_mapper_aliases: tuple[tuple[str, JsonObject], ...] = (
        (
            "erpnext.stock.doctype.material_request.test_material_request.make_stock_entry",
            {"source_name": transfer_mr_name},
        ),
        (
            "erpnext.stock.doctype.material_request.test_material_request.make_in_transit_stock_entry",
            {"source_name": transfer_mr_name, "in_transit_warehouse": dst_wh_name},
        ),
        (
            "erpnext.stock.doctype.stock_entry.test_stock_entry.make_in_transit_stock_entry",
            {"source_name": transfer_mr_name, "in_transit_warehouse": dst_wh_name},
        ),
    )
    for alias_mapper, mapper_body in mr_mapper_aliases:
        alias_mapped = worker_a.call_method(alias_mapper, json_body=mapper_body)
        assert alias_mapped.status_code == 200, (
            f"Worker REST v1 {alias_mapper} returned {alias_mapped.status_code}: {alias_mapped.text[:300]}"
        )
        _assert_mr_mapped_stock_entry_stripped(
            alias_mapped.json().get("message"),
            context=f"Worker REST v1 {alias_mapper}",
        )

    # Module-level _upstream_* attributes must not exist on site_blueprint.material_request_hooks (REST v1/v2 & MCP).
    mr_removed_upstreams: tuple[tuple[int, str, JsonObject], ...] = (
        (32, "site_blueprint.material_request_hooks._upstream_get_item_details", {"ctx": mr_item_details_ctx}),
        (33, "site_blueprint.material_request_hooks._upstream_apply_price_list", {"ctx": apply_price_list_ctx}),
        (34, "site_blueprint.material_request_hooks._upstream_get_batch_based_item_price", batch_price_body),
        (35, "site_blueprint.material_request_hooks._upstream_get_blanket_order_details", blanket_order_body),
        (36, "site_blueprint.material_request_hooks._upstream_apply_pricing_rule", pricing_rule_body),
        (
            37,
            "site_blueprint.material_request_hooks._upstream_remove_pricing_rule_for_item",
            {"pricing_rules": "[]", "item_details": {"doctype": "Material Request", "item_code": item_code}},
        ),
        (
            38,
            "site_blueprint.material_request_hooks._upstream_remove_pricing_rules",
            {"item_list": [{"doctype": "Material Request Item", "parenttype": "Material Request"}]},
        ),
        (39, "site_blueprint.material_request_hooks._upstream_make_stock_entry", {"source_name": transfer_mr_name}),
        (
            40,
            "site_blueprint.material_request_hooks._upstream_make_in_transit_stock_entry",
            {"source_name": transfer_mr_name, "in_transit_warehouse": dst_wh_name},
        ),
    )
    for req_id, removed_method, args in mr_removed_upstreams:
        _assert_method_missing_all_surfaces(worker_a, removed_method, args, req_id=req_id)

    worker_colleague_leave = worker_a.get_doc("Leave Application", colleague_leave_name)
    assert _as_str(worker_colleague_leave.get("description"))
    assert _as_str(worker_a.get_doc("Event", public_event_name).get("name")) == public_event_name

    # Own-entry writes: Timesheet (create -> read own with rates hidden -> submit -> cancel)
    own_ts = worker_a.create_doc(
        "Timesheet",
        {
            "company": company,
            "employee": worker_a_emp,
            "time_logs": [
                {
                    "activity_type": activity_type,
                    "from_time": "2026-12-02 08:00:00",
                    "hours": 3.0,
                    "project": project_name,
                }
            ],
        },
    )
    own_ts_name = _as_str(own_ts["name"])
    cleanup.track_doc("Timesheet", own_ts_name)

    own_ts_for_ca = ca_client.get_doc("Timesheet", own_ts_name)
    own_ts_logs = _as_dict_list(own_ts_for_ca.get("time_logs"))
    assert len(own_ts_logs) == 1
    own_ts_logs[0]["is_billable"] = 1
    own_ts_logs[0]["billing_hours"] = 3.0
    own_ts_logs[0]["billing_rate"] = 95.0
    own_ts_logs[0]["costing_rate"] = 45.0
    ca_client.update_doc("Timesheet", own_ts_name, {"time_logs": own_ts_logs})
    assert _as_float(ca_client.get_doc("Timesheet", own_ts_name).get("total_billable_amount")) > 0.0
    assert _as_float(worker_a.get_doc("Timesheet", own_ts_name).get("total_billable_amount")) == 0.0
    assert _as_float(ca_client.get_doc("Timesheet", own_ts_name).get("exchange_rate")) == 1.0
    assert not worker_a.get_doc("Timesheet", own_ts_name).get("exchange_rate")

    # Own Timesheet and Timesheet Detail filtered frappe.client.get lookups succeed
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={"doctype": "Timesheet", "filters": {"employee": worker_a_emp}},
        ).status_code
        == 200
    )
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={
                "doctype": "Timesheet Detail",
                "parent": "Timesheet",
                "filters": {"parent": own_ts_name},
            },
        ).status_code
        == 200
    )
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={"doctype": "Timesheet Detail", "filters": {"parent": own_ts_name}},
        ).status_code
        == 200
    )

    submit_resp = worker_a.submit_doc_response("Timesheet", own_ts_name)
    assert submit_resp.status_code == 200
    assert _as_int(worker_a.get_doc("Timesheet", own_ts_name).get("docstatus")) == 1

    cancel_resp = worker_a.cancel_doc_response("Timesheet", own_ts_name)
    assert cancel_resp.status_code == 200
    assert _as_int(worker_a.get_doc("Timesheet", own_ts_name).get("docstatus")) == 2

    # Own draft purchase Material Request (create -> edit own draft)
    own_mr = worker_a.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 4,
                    "warehouse": src_wh_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    own_mr_name = _as_str(own_mr["name"])
    cleanup.track_doc("Material Request", own_mr_name)
    assert _as_int(own_mr.get("docstatus")) == 0
    own_mr_items = _as_dict_list(own_mr.get("items"))
    assert len(own_mr_items) == 1
    own_mr_items[0]["qty"] = 6
    worker_a.update_doc("Material Request", own_mr_name, {"items": own_mr_items})
    own_mr_after = worker_a.get_doc("Material Request", own_mr_name)
    own_mr_after_items = _as_dict_list(own_mr_after.get("items"))
    assert len(own_mr_after_items) == 1
    assert _as_float(own_mr_after_items[0].get("qty")) == 6.0

    # Draft Stock Entry (never submitted -> zero Stock Ledger Entry postings)
    own_se = worker_a.create_doc(
        "Stock Entry",
        {
            "stock_entry_type": "Material Transfer",
            "company": company,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 2,
                    "s_warehouse": src_wh_name,
                    "t_warehouse": dst_wh_name,
                    "allow_zero_valuation_rate": 1,
                }
            ],
        },
    )
    own_se_name = _as_str(own_se["name"])
    cleanup.track_doc("Stock Entry", own_se_name)
    assert _as_int(own_se.get("docstatus")) == 0

    # Hidden Stock Entry Detail valuation/basic_rate stays blocked on aggregate and filter queries
    own_se_for_ca = ca_client.get_doc("Stock Entry", own_se_name)
    own_se_items = _as_dict_list(own_se_for_ca.get("items"))
    assert len(own_se_items) == 1
    assert _as_float(own_se_items[0].get("basic_rate")) == 37.5

    assert (
        worker_a.call_method(
            "frappe.client.get_list",
            json_body={
                "doctype": "Stock Entry Detail",
                "parent": "Stock Entry",
                "fields": ["parent", {"SUM": "basic_rate"}],
                "group_by": "parent",
            },
        ).status_code
        == 403
    )
    assert (
        worker_a.call_method(
            "frappe.client.get_list",
            json_body={
                "doctype": "Stock Entry Detail",
                "parent": "Stock Entry",
                "fields": ["name", "parent"],
                "filters": [["basic_rate", "=", 37.5]],
            },
        ).status_code
        == 403
    )
    ca_se_agg_resp = ca_client.call_method(
        "frappe.client.get_list",
        json_body={
            "doctype": "Stock Entry Detail",
            "parent": "Stock Entry",
            "fields": ["parent", {"SUM": "basic_rate"}],
            "filters": [["parent", "=", own_se_name]],
            "group_by": "parent",
        },
    )
    assert ca_se_agg_resp.status_code == 200
    ca_se_agg_rows = _as_dict_list(ca_se_agg_resp.json().get("message"))
    assert len(ca_se_agg_rows) == 1
    ca_se_agg_vals = [_as_float(val) for key, val in ca_se_agg_rows[0].items() if key != "parent"]
    assert ca_se_agg_vals == [37.5]

    # Own Leave Application
    own_leave = worker_a.create_doc(
        "Leave Application",
        {
            "employee": worker_a_emp,
            "leave_type": "Leave Without Pay",
            "from_date": "2026-12-21",
            "to_date": "2026-12-21",
            "description": "Dentist",
            "company": company,
        },
    )
    cleanup.track_doc("Leave Application", _as_str(own_leave["name"]))
    assert _as_int(own_leave.get("docstatus")) == 0

    # Own Event
    own_event = worker_a.create_doc(
        "Event",
        {
            "subject": f"Worker Calendar {token}",
            "starts_on": "2026-12-22 10:00:00",
            "event_type": "Public",
        },
    )
    cleanup.track_doc("Event", _as_str(own_event["name"]))

    # Dedicated-action note via add_comment
    comment_resp = worker_a.call_method(
        "frappe.desk.form.utils.add_comment",
        json_body={
            "reference_doctype": "Project",
            "reference_name": project_name,
            "content": "Completed site walk-through",
            "comment_email": worker_a_email,
            "comment_by": "Worker A",
        },
    )
    assert comment_resp.status_code == 200
    comment_msg = comment_resp.json().get("message")
    if isinstance(comment_msg, dict) and isinstance(comment_msg.get("name"), str):
        cleanup.track_doc("Comment", comment_msg["name"])


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP6")
def test_worker_refused_unauthorized_edits_financial_access_and_rename(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP6: Worker is refused colleague hours/edits, stock/MR submit/cancel, leave approval, rename, finance, attendance, staff profiles, projects."""
    company, abbr = _ensure_sandbox_company(admin_client)
    token = _uid()
    _, ca_client = _create_sandbox_user(
        admin_client,
        cleanup,
        prefix="ca-w6",
        role_profile="Company Admin",
        password=f"CaW6Pw!{token}",
    )

    worker_a_emp, worker_a_email, worker_a = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="w6-a",
        password=f"W6APw!{token}",
    )
    worker_b_emp, _, worker_b = _create_worker_via_company_admin(
        admin_client,
        ca_client,
        cleanup,
        company=company,
        prefix="w6-b",
        password=f"W6BPw!{token}",
    )

    item_group = _first_doc_name(admin_client, "Item Group", filters={"is_group": 0})
    uom = _first_doc_name(admin_client, "UOM")
    activity_type = _first_doc_name(admin_client, "Activity Type")

    item = ca_client.create_doc(
        "Item",
        {
            "item_code": f"W6-ITEM-{token}",
            "item_name": f"W6 Item {token}",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 1,
            "valuation_rate": 25.0,
        },
    )
    item_code = _as_str(item["name"])
    cleanup.track_doc("Item", item_code)

    wh_a = ca_client.create_doc(
        "Warehouse",
        {"warehouse_name": f"W6 Store A {token}", "company": company, "parent_warehouse": f"All Warehouses - {abbr}"},
    )
    wh_a_name = _as_str(wh_a["name"])
    cleanup.track_doc("Warehouse", wh_a_name)

    wh_b = ca_client.create_doc(
        "Warehouse",
        {"warehouse_name": f"W6 Store B {token}", "company": company, "parent_warehouse": f"All Warehouses - {abbr}"},
    )
    wh_b_name = _as_str(wh_b["name"])
    cleanup.track_doc("Warehouse", wh_b_name)

    project = ca_client.create_doc("Project", {"project_name": f"W6 Project {token}", "company": company})
    project_name = _as_str(project["name"])
    cleanup.track_doc("Project", project_name)

    # Records owned by worker_b
    b_ts = worker_b.create_doc(
        "Timesheet",
        {
            "company": company,
            "employee": worker_b_emp,
            "time_logs": [
                {
                    "activity_type": activity_type,
                    "from_time": "2026-12-03 08:00:00",
                    "hours": 1.0,
                    "project": project_name,
                }
            ],
        },
    )
    b_ts_name = _as_str(b_ts["name"])
    cleanup.track_doc("Timesheet", b_ts_name)
    assert worker_b.submit_doc_response("Timesheet", b_ts_name).status_code == 200

    b_se = worker_b.create_doc(
        "Stock Entry",
        {
            "stock_entry_type": "Material Transfer",
            "company": company,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 1,
                    "s_warehouse": wh_a_name,
                    "t_warehouse": wh_b_name,
                    "allow_zero_valuation_rate": 1,
                }
            ],
        },
    )
    b_se_name = _as_str(b_se["name"])
    cleanup.track_doc("Stock Entry", b_se_name)

    mr_date = _active_fiscal_year_date(admin_client, company)
    b_mr = worker_b.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 2,
                    "warehouse": wh_a_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    b_mr_name = _as_str(b_mr["name"])
    cleanup.track_doc("Material Request", b_mr_name)

    b_event = worker_b.create_doc(
        "Event",
        {"subject": f"Worker B Event {token}", "starts_on": "2026-12-23 09:00:00", "event_type": "Public"},
    )
    b_event_name = _as_str(b_event["name"])
    cleanup.track_doc("Event", b_event_name)

    b_leave = worker_b.create_doc(
        "Leave Application",
        {
            "employee": worker_b_emp,
            "leave_type": "Leave Without Pay",
            "from_date": "2026-12-24",
            "to_date": "2026-12-24",
            "description": "Personal",
            "company": company,
        },
    )
    b_leave_name = _as_str(b_leave["name"])
    cleanup.track_doc("Leave Application", b_leave_name)

    # Private attendance record for worker_b
    b_att = admin_client.create_doc(
        "Attendance",
        {
            "employee": worker_b_emp,
            "attendance_date": "2026-12-04",
            "status": "Present",
            "company": company,
        },
    )
    b_att_name = _as_str(b_att["name"])
    cleanup.track_doc("Attendance", b_att_name)

    # Own draft Stock Entry and Leave Application for worker_a
    a_se = worker_a.create_doc(
        "Stock Entry",
        {
            "stock_entry_type": "Material Transfer",
            "company": company,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 1,
                    "s_warehouse": wh_a_name,
                    "t_warehouse": wh_b_name,
                    "allow_zero_valuation_rate": 1,
                }
            ],
        },
    )
    a_se_name = _as_str(a_se["name"])
    cleanup.track_doc("Stock Entry", a_se_name)

    a_mr = worker_a.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 2,
                    "warehouse": wh_a_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    a_mr_name = _as_str(a_mr["name"])
    cleanup.track_doc("Material Request", a_mr_name)

    a_submitted_mr = worker_a.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 3,
                    "warehouse": wh_a_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    a_submitted_mr_name = _as_str(a_submitted_mr["name"])
    cleanup.track_doc("Material Request", a_submitted_mr_name)
    assert ca_client.submit_doc_response("Material Request", a_submitted_mr_name).status_code == 200
    assert _as_str(admin_client.get_doc("Material Request", a_submitted_mr_name).get("status")) == "Pending"

    ca_submitted_mr = ca_client.create_doc(
        "Material Request",
        {
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": mr_date,
            "schedule_date": mr_date,
            "items": [
                {
                    "item_code": item_code,
                    "qty": 5,
                    "warehouse": wh_a_name,
                    "project": project_name,
                    "schedule_date": mr_date,
                }
            ],
        },
    )
    ca_submitted_mr_name = _as_str(ca_submitted_mr["name"])
    cleanup.track_doc("Material Request", ca_submitted_mr_name)
    assert ca_client.submit_doc_response("Material Request", ca_submitted_mr_name).status_code == 200

    a_leave = worker_a.create_doc(
        "Leave Application",
        {
            "employee": worker_a_emp,
            "leave_type": "Leave Without Pay",
            "from_date": "2026-12-28",
            "to_date": "2026-12-28",
            "description": "Own request",
            "company": company,
        },
    )
    a_leave_name = _as_str(a_leave["name"])
    cleanup.track_doc("Leave Application", a_leave_name)

    a_ts = worker_a.create_doc(
        "Timesheet",
        {
            "company": company,
            "employee": worker_a_emp,
            "time_logs": [
                {
                    "activity_type": activity_type,
                    "from_time": "2026-12-05 08:00:00",
                    "hours": 2.5,
                    "project": project_name,
                }
            ],
        },
    )
    a_ts_name = _as_str(a_ts["name"])
    cleanup.track_doc("Timesheet", a_ts_name)

    # 1. Read another worker's hours or Timesheet Detail rows -> refused (and zero filter/get_next bisection oracle)
    assert worker_a.get_doc_response("Timesheet", b_ts_name).status_code == 403
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={"doctype": "Timesheet", "name": b_ts_name},
        ).status_code
        == 403
    )
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={
                "doctype": "Timesheet",
                "filters": {"employee": worker_b_emp, "total_hours": [">", 0.5], "docstatus": 1},
            },
        ).status_code
        == 404
    )
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={
                "doctype": "Timesheet",
                "filters": {"employee": worker_b_emp, "total_hours": [">", 99], "docstatus": 1},
            },
        ).status_code
        == 404
    )
    ts_detail_filter_bodies: tuple[JsonObject, ...] = (
        {"doctype": "Timesheet Detail", "parent": "Timesheet", "filters": {"hours": 1.0}},
        {"doctype": "Timesheet Detail", "parent": "Timesheet", "filters": {"hours": 99.0}},
        {"doctype": "Timesheet Detail", "filters": {"hours": 1.0}},
        {"doctype": "Timesheet Detail", "filters": {"hours": 99.0}},
    )
    for ts_detail_filter_body in ts_detail_filter_bodies:
        assert worker_a.call_method("frappe.client.get", json_body=ts_detail_filter_body).status_code == 404

    assert (
        worker_a.call_method(
            "frappe.desk.form.utils.get_next",
            json_body={"doctype": "Timesheet", "value": b_ts_name, "prev": 0, "sort_field": "total_hours"},
        ).status_code
        == 403
    )
    assert (
        worker_a.call_method(
            "frappe.desk.form.utils.get_next",
            json_body={
                "doctype": "Timesheet",
                "value": a_ts_name,
                "prev": 0,
                "sort_field": "total_billable_amount",
            },
        ).status_code
        == 403
    )
    worker_ts_names = {_as_str(row.get("name")) for row in worker_a.list_docs("Timesheet", fields=["name"])}
    assert b_ts_name not in worker_ts_names

    b_ts_logs = _as_dict_list(admin_client.get_doc("Timesheet", b_ts_name).get("time_logs"))
    assert len(b_ts_logs) == 1
    b_ts_detail_name = _as_str(b_ts_logs[0].get("name"))
    assert worker_a.get_doc_response("Timesheet Detail", b_ts_detail_name).status_code == 403
    assert worker_a.list_docs_response("Timesheet Detail").status_code == 403

    ts_detail_list_resp = worker_a.call_method(
        "frappe.client.get_list",
        json_body={
            "doctype": "Timesheet Detail",
            "parent": "Timesheet",
            "fields": ["name", "parent"],
            "limit_page_length": 0,
        },
    )
    assert ts_detail_list_resp.status_code == 200
    ts_detail_rows = _as_dict_list(ts_detail_list_resp.json().get("message"))
    assert all(
        _as_str(row.get("parent")) != b_ts_name and _as_str(row.get("name")) != b_ts_detail_name
        for row in ts_detail_rows
    )

    # 2. Change, cancel, or delete colleague's records -> refused
    assert worker_a.cancel_doc_response("Timesheet", b_ts_name).status_code == 403
    assert worker_a.delete_doc_response("Timesheet", b_ts_name).status_code == 403
    assert _as_int(admin_client.get_doc("Timesheet", b_ts_name).get("docstatus")) == 1

    assert worker_a.update_doc_response("Stock Entry", b_se_name, {"remarks": "tampered"}).status_code == 403
    assert worker_a.delete_doc_response("Stock Entry", b_se_name).status_code == 403

    assert worker_a.update_doc_response("Material Request", b_mr_name, {"title": "Tampered"}).status_code == 403
    assert worker_a.delete_doc_response("Material Request", b_mr_name).status_code == 403
    assert admin_client.get_doc("Material Request", b_mr_name).get("title") == b_mr.get("title")

    assert worker_a.update_doc_response("Event", b_event_name, {"subject": "Tampered"}).status_code == 403
    assert worker_a.delete_doc_response("Event", b_event_name).status_code == 403
    assert admin_client.get_doc("Event", b_event_name).get("subject") == b_event.get("subject")

    assert (
        worker_a.update_doc_response("Leave Application", b_leave_name, {"description": "Tampered"}).status_code == 403
    )
    assert worker_a.delete_doc_response("Leave Application", b_leave_name).status_code == 403
    assert admin_client.get_doc("Leave Application", b_leave_name).get("description") == b_leave.get("description")

    # 3. Submit Stock Entry, submit/stop/re-open/cancel Material Request, or approve/submit own Leave Application -> refused
    assert worker_a.submit_doc_response("Stock Entry", a_se_name).status_code == 403
    assert _as_int(admin_client.get_doc("Stock Entry", a_se_name).get("docstatus")) == 0

    assert worker_a.submit_doc_response("Material Request", a_mr_name).status_code == 403
    assert _as_int(admin_client.get_doc("Material Request", a_mr_name).get("docstatus")) == 0
    assert worker_a.cancel_doc_response("Material Request", ca_submitted_mr_name).status_code == 403
    assert _as_int(admin_client.get_doc("Material Request", ca_submitted_mr_name).get("docstatus")) == 1

    # Worker cannot stop or re-open own submitted Material Request (canonical or alias); Company Admin can
    mr_update_status = "erpnext.stock.doctype.material_request.material_request.update_status"
    mr_update_status_alias = "erpnext.stock.doctype.material_request.test_material_request.update_status"
    assert (
        worker_a.call_method(mr_update_status, json_body={"name": a_submitted_mr_name, "status": "Stopped"}).status_code
        == 403
    )
    _assert_v1_denied(worker_a, mr_update_status_alias, {"name": a_submitted_mr_name, "status": "Stopped"})
    assert _as_str(admin_client.get_doc("Material Request", a_submitted_mr_name).get("status")) == "Pending"

    assert (
        ca_client.call_method(
            mr_update_status, json_body={"name": a_submitted_mr_name, "status": "Stopped"}
        ).status_code
        == 200
    )
    assert _as_str(admin_client.get_doc("Material Request", a_submitted_mr_name).get("status")) == "Stopped"

    assert (
        worker_a.call_method(
            mr_update_status, json_body={"name": a_submitted_mr_name, "status": "Submitted"}
        ).status_code
        == 403
    )
    assert _as_str(admin_client.get_doc("Material Request", a_submitted_mr_name).get("status")) == "Stopped"

    assert (
        ca_client.call_method(
            mr_update_status, json_body={"name": a_submitted_mr_name, "status": "Submitted"}
        ).status_code
        == 200
    )
    assert _as_str(admin_client.get_doc("Material Request", a_submitted_mr_name).get("status")) == "Pending"

    worker_a.update_doc_response("Leave Application", a_leave_name, {"status": "Approved"})
    assert _as_str(admin_client.get_doc("Leave Application", a_leave_name).get("status")) == "Open"
    assert worker_a.submit_doc_response("Leave Application", a_leave_name).status_code == 403
    assert _as_int(admin_client.get_doc("Leave Application", a_leave_name).get("docstatus")) == 0

    # 4. Rename own login to an unused valid email -> refused
    unused_email = f"worker-renamed-{token}@sandbox.test"
    rename_resp = worker_a.call_method(
        "frappe.client.rename_doc",
        json_body={"doctype": "User", "old_name": worker_a_email, "new_name": unused_email},
    )
    assert rename_resp.status_code >= 400
    assert admin_client.get_doc_response("User", worker_a_email).status_code == 200
    assert admin_client.get_doc_response("User", unused_email).status_code == 404

    # 5. Read Sales Invoice, Payment Entry, GL Entry -> refused
    assert worker_a.list_docs_response("Sales Invoice").status_code == 403
    assert (
        worker_a.call_method(
            "frappe.client.get",
            json_body={"doctype": "Sales Invoice", "filters": {"name": "NONEXISTENT"}},
        ).status_code
        == 403
    )
    assert worker_a.list_docs_response("Payment Entry").status_code == 403
    assert worker_a.list_docs_response("GL Entry").status_code == 403

    # 6. Read another person's Attendance -> refused
    assert worker_a.get_doc_response("Attendance", b_att_name).status_code == 403

    # 7. Bank account and asset requests, staff profiles -> refused; Company Admin keeps the profile
    for request_type in ("Bank Details Change Request", "Asset Request"):
        assert worker_a.list_docs_response(request_type).status_code == 403
    own_bank_request: JsonObject = {
        "employee": worker_a_emp,
        "company": company,
        "bank_name": "Test Bank",
        "bank_ac_no": f"ACC-{token}",
        "proof": "/files/statement.pdf",
    }
    assert worker_a.create_doc_response("Bank Details Change Request", own_bank_request).status_code == 403
    assert (
        worker_a.create_doc_response(
            "Asset Request", {"employee": worker_a_emp, "company": company, "request_type": "Issue"}
        ).status_code
        == 403
    )

    profile = "hrms.hr.page.employee_profile.employee_profile"
    for employee in (worker_a_emp, worker_b_emp):
        _assert_method_denied_all_surfaces(worker_a, f"{profile}.get_profile", {"employee": employee}, req_id=61)
    # Upstream's test modules import these methods, and Frappe answers them under that path too.
    profile_alias = "hrms.hr.page.employee_profile.test_employee_profile"
    _assert_v1_denied(worker_a, f"{profile_alias}.get_profile", {"employee": worker_b_emp})
    a_blood_group = admin_client.get_doc("Employee", worker_a_emp).get("blood_group")
    profile_changes: tuple[tuple[str, JsonObject], ...] = (
        ("save_details", {"values": json.dumps({"blood_group": "O-"})}),
        ("save_sections", {"sections": json.dumps([{"type": "Headline", "content": "tampered"}])}),
        ("upload_document", {"document_type": "Passport", "file_url": "/files/passport.pdf"}),
        ("remove_document", {"document_type": "Passport"}),
    )
    for req_id, (action, args) in enumerate(profile_changes, start=62):
        _assert_method_denied_all_surfaces(worker_a, f"{profile}.{action}", args, req_id=req_id)
        _assert_v1_denied(worker_a, f"{profile_alias}.{action}", args)
    assert admin_client.get_doc("Employee", worker_a_emp).get("blood_group") == a_blood_group
    ca_profile = ca_client.call_method(f"{profile}.get_profile", json_body={"employee": worker_b_emp})
    assert ca_profile.status_code == 200, ca_profile.text[:300]
    assert "documents" in ca_profile.json()["message"]["private"]
    # Frappe HR's own grant for this list does not reach a site that is older than the list.
    assert ca_client.list_docs_response("Employee Document Type").status_code == 200
    assert worker_a.list_docs_response("Employee Document Type").status_code == 403

    # 8. Salary components, and changes to a colleague's non-conformance -> refused; own ones stay theirs
    assert worker_a.list_docs_response("Salary Component").status_code == 403
    assert ca_client.list_docs_response("Salary Component").status_code == 200
    procedure = _as_str(
        admin_client.create_doc("Quality Procedure", {"quality_procedure_name": f"Procedure {token}"})["name"]
    )
    cleanup.track_doc("Quality Procedure", procedure)
    non_conformances = []
    for reporter in (worker_a, worker_b):
        report = reporter.create_doc(
            "Non Conformance", {"subject": f"Loose railing {token}", "procedure": procedure, "status": "Open"}
        )
        non_conformances.append(_as_str(report["name"]))
        cleanup.track_doc("Non Conformance", non_conformances[-1])
    own_report, colleagues_report = non_conformances
    change: JsonObject = {"corrective_action": "Tightened"}
    assert worker_a.update_doc_response("Non Conformance", own_report, change).status_code == 200
    assert worker_a.get_doc_response("Non Conformance", colleagues_report).status_code == 200
    assert worker_a.update_doc_response("Non Conformance", colleagues_report, change).status_code == 403
    assert worker_a.delete_doc_response("Non Conformance", colleagues_report).status_code == 403
    assert ca_client.update_doc_response("Non Conformance", colleagues_report, change).status_code == 200
    assert ca_client.delete_doc_response("Non Conformance", colleagues_report).status_code in (200, 202)

    # 9. Create Project or Task -> refused
    assert (
        worker_a.create_doc_response(
            "Project", {"project_name": f"Denied Proj {token}", "company": company}
        ).status_code
        == 403
    )
    assert worker_a.create_doc_response("Task", {"subject": f"Denied Task {token}"}).status_code == 403


_RENAME_SETTLED_SCRIPT = """
import time

user = frappe.get_doc("User", sys.argv[2])
deadline = time.monotonic() + 120
while True:
    try:
        user.validate_no_pending_owner_sweep(user.name)
    except frappe.ValidationError:
        if time.monotonic() > deadline:
            raise
        time.sleep(1)
    else:
        print("settled")
        break
"""


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP7")
def test_system_administrator_reach_and_controlled_profile_assignment(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP7: System Admin keeps full expected reach, Company Admin is never overridden, rename recovery works."""
    company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()

    enabled_roles = {
        _as_str(row["name"])
        for row in admin_client.list_docs("Role", fields=["name"], filters={"disabled": 0})
        if _as_str(row.get("name"))
    }
    assignable_roles = enabled_roles - SYSTEM_ASSIGNED_ROLES - STAFF_ONLY_ROLES - INTEGRATION_ONLY_ROLES
    sysadmin_effective_roles = assignable_roles | {"All", "Desk User"}

    sysadmin_email = f"sysadmin-{token}@sandbox.test"
    sysadmin_password = f"SysAdminPw!{token}"
    admin_client.create_doc(
        "User",
        {
            "email": sysadmin_email,
            "first_name": "SysAdmin",
            "send_welcome_email": 0,
            "enabled": 1,
            "user_type": "System User",
            "new_password": sysadmin_password,
            "roles": [{"role": role} for role in sorted(assignable_roles)],
        },
    )
    cleanup.track_doc("User", sysadmin_email)
    created_sysadmin = admin_client.get_doc("User", sysadmin_email)
    assert assignable_roles.issubset(_extract_roles(created_sysadmin))

    # Prove actual authenticated login reach for the dedicated System Administrator (and confirm
    # an unbound System Manager carrying Calendar Publisher Read is never locked out of ordinary
    # administration while still being refused the dedicated publisher endpoint).
    sysadmin_client = cleanup.track_client(admin_client.new_session_for(sysadmin_email, sysadmin_password))
    assert sysadmin_client.list_docs("Company", fields=["name"], limit=1)
    if "Calendar Publisher Read" in enabled_roles:
        sysadmin_with_pub_email, sysadmin_with_pub_client = _create_sandbox_user(
            admin_client,
            cleanup,
            prefix="sysadmin-pubrole",
            password=f"SysAdminPubPw!{token}",
            roles=["System Manager", "Calendar Publisher Read"],
        )
        assert sysadmin_with_pub_email
        assert sysadmin_with_pub_client.list_docs("Company", fields=["name"], limit=1)
        assert (
            sysadmin_with_pub_client.request(
                "GET",
                "/api/method/site_blueprint.calendar_source.list_approved_absences",
                params={"company": company},
            ).status_code
            == 403
        )

    # Effective-reach diff across every DocType on the site (Custom DocPerm overrides standard DocPerm per DocType).
    all_doctypes = {
        _as_str(row["name"])
        for row in admin_client.list_docs("DocType", fields=["name"], filters={"istable": 0})
        if _as_str(row.get("name"))
    }
    raw_custom_perms = admin_client.list_docs("Custom DocPerm", fields=["*"])
    custom_by_dt: dict[str, list[JsonObject]] = defaultdict(list)
    for row in raw_custom_perms:
        parent = _as_str(row.get("parent"))
        if parent in all_doctypes:
            custom_by_dt[parent].append(row)

    # Read standard DocPerm rows via bench execute (DocPerm is a child table not exposed on /api/resource).
    std_perms_json = admin_client.run_bench(
        "execute",
        "frappe.get_all",
        "--args",
        json.dumps(["DocPerm"]),
        "--kwargs",
        json.dumps({"fields": ["parent", "role", "permlevel", *PERM_ACTIONS], "limit_page_length": 0}),
    )
    std_rows = _as_dict_list(json.loads(std_perms_json))
    std_by_dt: dict[str, list[JsonObject]] = defaultdict(list)
    for row in std_rows:
        parent = _as_str(row.get("parent"))
        if parent in all_doctypes:
            std_by_dt[parent].append(row)

    unexplained_gaps: list[tuple[str, int, str, list[tuple[str, int]]]] = []
    for dt in sorted(all_doctypes):
        effective_rows = custom_by_dt[dt] if dt in custom_by_dt else std_by_dt.get(dt, [])
        by_key_all: dict[tuple[int, str], set[tuple[str, int]]] = defaultdict(set)
        by_key_sysadmin: set[tuple[int, str]] = set()
        for row in effective_rows:
            role = _as_str(row.get("role"))
            if role not in enabled_roles:
                continue
            lvl = _as_int(row.get("permlevel"))
            if_owner = _as_int(row.get("if_owner"))
            for action in PERM_ACTIONS:
                if _as_int(row.get(action)):
                    by_key_all[(lvl, action)].add((role, if_owner))
                    if role in sysadmin_effective_roles and if_owner == 0:
                        by_key_sysadmin.add((lvl, action))
        for (lvl, action), grants in sorted(by_key_all.items()):
            if (lvl, action) in by_key_sysadmin:
                continue
            unexpected = [
                (role, if_owner)
                for role, if_owner in grants
                if role != "Administrator" and role not in STAFF_ONLY_ROLES and if_owner == 0
            ]
            if unexpected:
                unexplained_gaps.append((dt, lvl, action, sorted(unexpected)))

    assert unexplained_gaps == [], f"unexplained System Administrator reach gaps: {unexplained_gaps}"

    # Assigning Company Admin to an authorized login (even with an Employee record) is never overridden by Worker hook.
    auth_email = f"authorized-ca-{token}@sandbox.test"
    auth_emp = admin_client.create_doc(
        "Employee",
        {
            "first_name": f"AuthCA{token}",
            "gender": _first_doc_name(admin_client, "Gender"),
            "date_of_birth": "1985-03-10",
            "date_of_joining": "2026-01-01",
            "company": company,
            "status": "Active",
        },
    )
    auth_emp_name = _as_str(auth_emp["name"])
    cleanup.track_doc("Employee", auth_emp_name)

    admin_client.create_doc(
        "User",
        {
            "email": auth_email,
            "first_name": "AuthorizedCA",
            "send_welcome_email": 0,
            "enabled": 1,
            "user_type": "System User",
            "new_password": f"AuthCaPw!{token}",
            "role_profiles": [{"role_profile": "Company Admin"}],
        },
    )
    cleanup.track_doc("User", auth_email)
    admin_client.update_doc("Employee", auth_emp_name, {"user_id": auth_email})
    auth_user = admin_client.get_doc("User", auth_email)
    assert _extract_role_profiles(auth_user) == {"Company Admin"}

    # Controlled admin rename recovery: enable allow_rename, rename throwaway user, restore to 0, confirm non-admin refused.
    old_email = f"rename-old-{token}@sandbox.test"
    new_email = f"rename-new-{token}@sandbox.test"
    throwaway_pw = f"RenamePw!{token}"
    admin_client.create_doc(
        "User",
        {
            "email": old_email,
            "first_name": "RenameMe",
            "send_welcome_email": 0,
            "enabled": 1,
            "user_type": "System User",
            "new_password": throwaway_pw,
            "role_profiles": [{"role_profile": "Worker"}],
        },
    )
    cleanup.track_doc("User", old_email)
    cleanup.track_doc("User", new_email)

    def _set_allow_rename(value: str) -> None:
        admin_client.update_doc("Property Setter", "User-main-allow_rename", {"value": value})
        # PropertySetter.validate() clears cache before DB commit; clear again post-commit so
        # concurrent background workers cannot leave stale User meta cached in Redis.
        admin_client.run_bench("execute", "frappe.clear_cache", "--kwargs", json.dumps({"doctype": "User"}))

    cleanup.track_restore(lambda: _set_allow_rename("0"))
    _set_allow_rename("1")
    try:
        rename_ok = admin_client.call_method(
            "frappe.client.rename_doc",
            json_body={"doctype": "User", "old_name": old_email, "new_name": new_email},
        )
        assert rename_ok.status_code == 200, f"admin rename failed: {rename_ok.text[:300]}"
    finally:
        _set_allow_rename("0")

    assert admin_client.get_doc_response("User", new_email).status_code == 200
    assert _as_str(admin_client.get_doc("Property Setter", "User-main-allow_rename").get("value")) == "0"
    # A worker moves the ownership of the person's records; until it is done Frappe refuses to delete the login.
    assert admin_client.run_site_python(_RENAME_SETTLED_SCRIPT, new_email).strip() == "settled"

    renamed_client = cleanup.track_client(admin_client.new_session_for(new_email, throwaway_pw))
    refused_again = renamed_client.call_method(
        "frappe.client.rename_doc",
        json_body={"doctype": "User", "old_name": new_email, "new_name": f"rename-denied-{token}@sandbox.test"},
    )
    assert refused_again.status_code >= 400


def _db_insert_synthetic(admin: FrappeSandboxClient, cleanup: CleanupTracker, payload: JsonObject) -> str:
    """Insert one synthetic row directly via db_insert() without posting GL/SLE rows and register LIFO deletion."""
    doctype = _as_str(payload["doctype"])
    script = (
        "import json, sys, frappe\n"
        "site, raw = sys.argv[1], sys.argv[2]\n"
        "frappe.init(site=site, sites_path='/home/frappe/frappe-bench/sites')\n"
        "frappe.connect()\n"
        "try:\n"
        "    doc = frappe.get_doc(json.loads(raw))\n"
        "    doc.set_new_name()\n"
        "    doc.db_insert()\n"
        "    frappe.db.commit()\n"
        "    print(doc.name)\n"
        "finally:\n"
        "    frappe.destroy()\n"
    )
    # docker exec invokes the bench Python runtime inside the sandbox container; no host Python API exists.
    command = (
        "docker",
        "exec",
        "-w",
        "/home/frappe/frappe-bench/sites",
        admin.config.bench_container,
        "/home/frappe/frappe-bench/env/bin/python",
        "-c",
        script,
        admin.config.site,
        json.dumps(payload),
    )
    completed = subprocess.run(command, capture_output=True, text=True, check=True)
    name = completed.stdout.strip().splitlines()[-1].strip()
    assert name, f"synthetic {doctype} db_insert returned empty name"
    cleanup.track_restore(
        lambda: admin.run_bench("execute", "frappe.db.delete", "--args", json.dumps([doctype, {"name": name}]))
    )
    return name


def _seed_synthetic_sle(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    company: str,
    item_code: str,
    warehouse: str,
    posting_date: str,
    posting_time: str,
    qty: float,
    valuation_rate: float,
    token: str,
) -> str:
    """Insert one synthetic Stock Ledger Entry directly without posting GL rows and register LIFO deletion."""
    stock_value = qty * valuation_rate
    return _db_insert_synthetic(
        admin,
        cleanup,
        {
            "doctype": "Stock Ledger Entry",
            "company": company,
            "item_code": item_code,
            "warehouse": warehouse,
            "posting_date": posting_date,
            "posting_time": posting_time,
            "posting_datetime": f"{posting_date} {posting_time}",
            "actual_qty": qty,
            "qty_after_transaction": qty,
            "valuation_rate": valuation_rate,
            "incoming_rate": valuation_rate,
            "stock_value": stock_value,
            "stock_value_difference": stock_value,
            "stock_queue": json.dumps([[qty, valuation_rate]]),
            "voucher_type": "Stock Reconciliation",
            "voucher_no": f"SYNTH-SLE-{token}",
            "is_cancelled": 0,
            "docstatus": 1,
        },
    )


def _call_method_v2(client: FrappeSandboxClient, method: str, *, json_body: JsonObject) -> requests.Response:
    return client.request("POST", f"/api/v2/method/{method}", json_body=json_body)


def _call_mcp_tool(
    client: FrappeSandboxClient,
    tool: str,
    arguments: JsonObject,
    *,
    req_id: int = 1,
) -> JsonObject:
    response = client.request(
        "POST",
        "/api/v2/mcp",
        headers={"Accept": "application/json, text/event-stream"},
        json_body={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    assert response.status_code == 200, f"MCP {tool} returned HTTP {response.status_code}: {response.text[:400]}"
    payload = response.json()
    assert isinstance(payload, dict), f"MCP {tool} response was not a JSON object: {payload!r}"
    result = payload.get("result")
    assert isinstance(result, dict), f"MCP {tool} missing result object: {payload!r}"
    return {str(k): v for k, v in result.items()}


def _call_mcp_method(
    client: FrappeSandboxClient,
    method: str,
    args: JsonObject,
    *,
    req_id: int = 1,
) -> JsonObject:
    return _call_mcp_tool(client, "call_method", {"method": method, "args": args}, req_id=req_id)


def _assert_method_denied_all_surfaces(
    client: FrappeSandboxClient,
    method: str,
    args: JsonObject,
    *,
    req_id: int,
) -> None:
    for surface, resp, data_key in (
        ("REST v1", client.call_method(method, json_body=args), "message"),
        ("REST v2", _call_method_v2(client, method, json_body=args), "data"),
    ):
        assert resp.status_code == 403, f"{surface} {method} ({args!r}) returned {resp.status_code}: {resp.text[:300]}"
        payload = resp.json()
        assert isinstance(payload, dict) and data_key not in payload, (
            f"{surface} {method} unexpectedly included {data_key!r}: {payload!r}"
        )

    mcp_result = _call_mcp_method(client, method, args, req_id=req_id)
    assert mcp_result.get("isError") is True, f"MCP {method} ({args!r}) unexpectedly succeeded: {mcp_result!r}"
    assert "structuredContent" not in mcp_result, f"MCP {method} returned structuredContent on error: {mcp_result!r}"


def _assert_method_missing_all_surfaces(
    client: FrappeSandboxClient,
    method: str,
    args: JsonObject,
    *,
    req_id: int,
) -> None:
    """Assert a removed module-level attribute cannot be resolved over REST v1, REST v2, or MCP."""
    for surface, resp, data_key in (
        ("REST v1", client.call_method(method, json_body=args), "message"),
        ("REST v2", _call_method_v2(client, method, json_body=args), "data"),
    ):
        assert resp.status_code == 417, f"{surface} {method} ({args!r}) returned {resp.status_code}: {resp.text[:300]}"
        payload = resp.json()
        assert isinstance(payload, dict) and data_key not in payload, (
            f"{surface} {method} unexpectedly included {data_key!r}: {payload!r}"
        )

    mcp_result = _call_mcp_method(client, method, args, req_id=req_id)
    assert mcp_result.get("isError") is True, f"MCP {method} ({args!r}) unexpectedly succeeded: {mcp_result!r}"
    assert "structuredContent" not in mcp_result, f"MCP {method} returned structuredContent on error: {mcp_result!r}"


def _assert_mr_item_details_prices_stripped(value: object, *, item_code: str, context: str) -> None:
    assert isinstance(value, dict), f"{context}: expected dict, got {value!r}"
    assert _as_str(value.get("item_code")) == item_code, f"{context}: {value!r}"
    assert _as_str(value.get("stock_uom")), f"{context}: missing stock_uom in {value!r}"
    assert _as_float(value.get("price_list_rate")) == 0.0, f"{context}: {value!r}"
    assert _as_float(value.get("rate")) == 0.0, f"{context}: {value!r}"
    assert _as_float(value.get("amount")) == 0.0, f"{context}: {value!r}"
    assert _as_float(value.get("last_purchase_rate")) == 0.0, f"{context}: {value!r}"
    assert _as_float(value.get("valuation_rate")) == 0.0, f"{context}: {value!r}"


def _assert_mr_mapped_stock_entry_stripped(value: object, *, context: str) -> None:
    assert isinstance(value, dict), f"{context}: expected dict, got {value!r}"
    assert _as_float(value.get("total_outgoing_value")) == 0.0, f"{context}: {value!r}"
    assert _as_float(value.get("total_incoming_value")) == 0.0, f"{context}: {value!r}"
    items = _as_dict_list(value.get("items"))
    assert len(items) == 1, f"{context}: {value!r}"
    assert _as_float(items[0].get("basic_rate")) == 0.0, f"{context}: {items[0]!r}"
    assert _as_float(items[0].get("valuation_rate")) == 0.0, f"{context}: {items[0]!r}"
    assert _as_float(items[0].get("basic_amount")) == 0.0, f"{context}: {items[0]!r}"
    assert _as_float(items[0].get("amount")) == 0.0, f"{context}: {items[0]!r}"


def _call_method_all_surfaces(
    client: FrappeSandboxClient,
    method: str,
    args: JsonObject,
    *,
    label: str,
    req_id: int,
    include_v2: bool = True,
) -> list[tuple[str, object]]:
    results: list[tuple[str, object]] = []
    v1_resp = client.call_method(method, json_body=args)
    assert v1_resp.status_code == 200, f"{label} REST v1 {method}: {v1_resp.text[:300]}"
    results.append(("REST v1", v1_resp.json().get("message")))

    if include_v2:
        v2_resp = _call_method_v2(client, method, json_body=args)
        assert v2_resp.status_code == 200, f"{label} REST v2 {method}: {v2_resp.text[:300]}"
        results.append(("REST v2", v2_resp.json().get("data")))

    mcp_result = _call_mcp_method(client, method, args, req_id=req_id)
    assert mcp_result.get("isError") is False, f"{label} MCP {method} failed: {mcp_result!r}"
    structured = mcp_result.get("structuredContent")
    assert isinstance(structured, dict), f"{label} MCP {method} missing structuredContent: {mcp_result!r}"
    results.append(("MCP", structured.get("result")))
    return results


def _assert_privileged_rate_helpers(
    client: FrappeSandboxClient,
    *,
    label: str,
    item_code: str,
    company: str,
    warehouse: str,
    posting_date: str,
    expected_qty: float,
    expected_rate: float,
    check_item_read_helpers: bool,
) -> None:
    """Assert privileged roles keep current upstream valuation/cost rates over REST and MCP."""
    if check_item_read_helpers:
        vr_body: JsonObject = {"item_code": item_code, "company": company, "warehouse": warehouse}
        for surface, value in _call_method_all_surfaces(
            client,
            "erpnext.stock.get_item_details.get_valuation_rate",
            vr_body,
            label=label,
            req_id=11,
            include_v2=False,
        ):
            assert isinstance(value, dict), f"{label} {surface} get_valuation_rate: {value!r}"
            assert _as_float(value.get("valuation_rate")) == expected_rate

        sb_body: JsonObject = {"item_code": item_code, "warehouse": warehouse, "with_valuation_rate": True}
        for surface, value in _call_method_all_surfaces(
            client,
            "erpnext.stock.utils.get_stock_balance",
            sb_body,
            label=label,
            req_id=12,
            include_v2=False,
        ):
            assert isinstance(value, list) and len(value) == 2, f"{label} {surface} get_stock_balance: {value!r}"
            assert [_as_float(value[0]), _as_float(value[1])] == [expected_qty, expected_rate]

    inc_body: JsonObject = {
        "args": {
            "item_code": item_code,
            "warehouse": warehouse,
            "company": company,
            "posting_date": posting_date,
            "posting_time": "12:00:00",
            "qty": 1,
        }
    }
    for _, value in _call_method_all_surfaces(
        client, "erpnext.stock.utils.get_incoming_rate", inc_body, label=label, req_id=13, include_v2=False
    ):
        assert _as_float(value) == expected_rate

    wh_body: JsonObject = {
        "args": {
            "item_code": item_code,
            "warehouse": warehouse,
            "company": company,
            "posting_date": posting_date,
            "posting_time": "12:00:00",
        }
    }
    for surface, value in _call_method_all_surfaces(
        client,
        "erpnext.stock.doctype.stock_entry.stock_entry.get_warehouse_details",
        wh_body,
        label=label,
        req_id=14,
        include_v2=False,
    ):
        assert isinstance(value, dict), f"{label} {surface} get_warehouse_details: {value!r}"
        assert _as_float(value.get("actual_qty")) == expected_qty
        assert _as_float(value.get("basic_rate")) == expected_rate


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP8")
def test_stock_valuation_helpers_hide_cost_rates_from_worker(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP8: Stock valuation helpers withhold cost rates from Workers over REST and MCP while keeping privileged values."""
    company, abbr = _ensure_sandbox_company(admin_client)
    token = _uid()
    seeded_qty = 5.0
    seeded_rate = 37.5

    item_group = _first_doc_name(admin_client, "Item Group", filters={"is_group": 0})
    uom = _first_doc_name(admin_client, "UOM")
    item_code = f"VAL-RATE-{token}"
    admin_client.create_doc(
        "Item",
        {
            "item_code": item_code,
            "item_name": f"Valuation Item {token}",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 1,
            "valuation_rate": seeded_rate,
        },
    )
    cleanup.track_doc("Item", item_code)

    warehouse_doc = admin_client.create_doc(
        "Warehouse",
        {
            "warehouse_name": f"Val Store {token}",
            "company": company,
            "parent_warehouse": f"All Warehouses - {abbr}",
        },
    )
    warehouse = _as_str(warehouse_doc["name"])
    cleanup.track_doc("Warehouse", warehouse)

    # Seed one synthetic SLE strictly before today so default-date get_stock_balance and dated lookups see it.
    server_today = admin_client.run_bench("execute", "frappe.utils.nowdate").strip().strip('"')
    sle_date = (
        admin_client.run_bench("execute", "frappe.utils.add_days", "--args", json.dumps([server_today, -1]))
        .strip()
        .strip('"')
    )
    assert server_today and sle_date
    _seed_synthetic_sle(
        admin_client,
        cleanup,
        company=company,
        item_code=item_code,
        warehouse=warehouse,
        posting_date=sle_date,
        posting_time="00:00:00",
        qty=seeded_qty,
        valuation_rate=seeded_rate,
        token=token,
    )

    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    _, ca_client = _create_sandbox_user(
        admin_client, cleanup, prefix="ca-val", role_profile="Company Admin", password=f"CaValPw!{token}"
    )
    _, _, worker_client = _create_worker_via_company_admin(
        admin_client, ca_client, cleanup, company=company, prefix="worker-val", password=f"WorkerValPw!{token}"
    )

    # 1. Worker: get_valuation_rate and get_stock_balance(with_valuation_rate="0") refused on REST v1/v2 & MCP.
    # "0" is truthy in Python and upstream `if with_valuation_rate:`, killing no-guard, `is True`, and `cint()` mutations.
    _assert_method_denied_all_surfaces(
        worker_client,
        "erpnext.stock.get_item_details.get_valuation_rate",
        {"item_code": item_code, "company": company, "warehouse": warehouse},
        req_id=1,
    )
    _assert_method_denied_all_surfaces(
        worker_client,
        "erpnext.stock.utils.get_stock_balance",
        {"item_code": item_code, "warehouse": warehouse, "with_valuation_rate": "0"},
        req_id=2,
    )

    # 2. Worker: get_stock_balance without with_valuation_rate keeps returning scalar stock quantity.
    for surface, value in _call_method_all_surfaces(
        worker_client,
        "erpnext.stock.utils.get_stock_balance",
        {"item_code": item_code, "warehouse": warehouse},
        label="Worker",
        req_id=3,
    ):
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f"Worker {surface} get_stock_balance expected scalar qty, got {value!r}"
        )
        assert float(value) == seeded_qty

    # 3. Worker: get_incoming_rate returns 0.0 without error on REST v1/v2 & MCP.
    incoming_dict: JsonObject = {
        "item_code": item_code,
        "warehouse": warehouse,
        "company": company,
        "posting_date": server_today,
        "posting_time": "12:00:00",
        "qty": 1,
    }
    for surface, value in _call_method_all_surfaces(
        worker_client, "erpnext.stock.utils.get_incoming_rate", {"args": incoming_dict}, label="Worker", req_id=4
    ):
        assert isinstance(value, (int, float)) and not isinstance(value, bool), (
            f"Worker {surface} get_incoming_rate expected scalar 0.0, got {value!r}"
        )
        assert float(value) == 0.0

    # 4. Worker: get_warehouse_details keeps actual_qty=5.0 and zeroes basic_rate on REST v1/v2 & MCP.
    warehouse_dict: JsonObject = {
        "item_code": item_code,
        "warehouse": warehouse,
        "company": company,
        "posting_date": server_today,
        "posting_time": "12:00:00",
    }
    for surface, value in _call_method_all_surfaces(
        worker_client,
        "erpnext.stock.doctype.stock_entry.stock_entry.get_warehouse_details",
        {"args": warehouse_dict},
        label="Worker",
        req_id=5,
    ):
        assert isinstance(value, dict), f"Worker {surface} get_warehouse_details: {value!r}"
        assert set(value.keys()) == {"actual_qty", "basic_rate"}
        assert _as_float(value["actual_qty"]) == seeded_qty
        assert _as_float(value["basic_rate"]) == 0.0

    # 4b. Worker: removed site_blueprint._upstream_* attributes and ERPNext test-module aliases stay closed (REST v1/v2 & MCP).
    vr_args: JsonObject = {"item_code": item_code, "company": company, "warehouse": warehouse}
    sb_val_args: JsonObject = {"item_code": item_code, "warehouse": warehouse, "with_valuation_rate": "0"}
    val_removed_upstreams: tuple[tuple[int, str, JsonObject], ...] = (
        (61, "site_blueprint.stock_valuation_hooks._upstream_get_valuation_rate", vr_args),
        (62, "site_blueprint.stock_valuation_hooks._upstream_get_stock_balance", sb_val_args),
        (63, "site_blueprint.stock_valuation_hooks._upstream_get_incoming_rate", {"args": incoming_dict}),
        (64, "site_blueprint.stock_valuation_hooks._upstream_get_warehouse_details", {"args": warehouse_dict}),
    )
    for req_id, removed_method, args in val_removed_upstreams:
        _assert_method_missing_all_surfaces(worker_client, removed_method, args, req_id=req_id)

    for req_id, alias_method, args in (
        (65, "erpnext.stock.tests.test_get_item_details.get_valuation_rate", vr_args),
        (66, "erpnext.accounts.doctype.sales_invoice.test_sales_invoice.get_stock_balance", sb_val_args),
        (67, "erpnext.stock.doctype.stock_ledger_entry.test_stock_ledger_entry.get_stock_balance", sb_val_args),
        (68, "erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation.get_stock_balance", sb_val_args),
        (
            69,
            "erpnext.stock.doctype.stock_reservation_entry.test_stock_reservation_entry.get_stock_balance",
            sb_val_args,
        ),
        (70, "erpnext.stock.tests.test_utils.get_stock_balance", sb_val_args),
    ):
        _assert_method_denied_all_surfaces(worker_client, alias_method, args, req_id=req_id)

    # 5. Privileged logins keep exact upstream rates across REST and MCP.
    privileged_roles: tuple[tuple[str, str, list[str], bool], ...] = (
        ("Stock User", "stock-user-val", ["Stock User"], True),
        ("Stock Manager", "stock-mgr-val", ["Stock Manager"], True),
        ("Purchase User", "purch-user-val", ["Purchase User"], True),
        ("Purchase Manager", "purch-mgr-val", ["Purchase Manager"], False),
        ("System Manager", "sysmgr-val", ["System Manager"], False),
    )
    privileged_matrix: list[tuple[str, FrappeSandboxClient, bool]] = [
        ("Company Admin", ca_client, True),
        ("Administrator", admin_client, True),
    ]
    for role_label, prefix, roles, check_item_read in privileged_roles:
        _, role_client = _create_sandbox_user(
            admin_client, cleanup, prefix=prefix, roles=roles, password=f"PrivPw!{token}"
        )
        privileged_matrix.append((role_label, role_client, check_item_read))

    for role_label, role_client, check_item_read in privileged_matrix:
        _assert_privileged_rate_helpers(
            role_client,
            label=role_label,
            item_code=item_code,
            company=company,
            warehouse=warehouse,
            posting_date=server_today,
            expected_qty=seeded_qty,
            expected_rate=seeded_rate,
            check_item_read_helpers=check_item_read,
        )


def _seed_synthetic_bin(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    item_code: str,
    warehouse: str,
    stock_uom: str,
    qty: float,
    valuation_rate: float,
) -> str:
    """Insert one synthetic Bin row directly without posting GL/SLE rows and register LIFO deletion."""
    return _db_insert_synthetic(
        admin,
        cleanup,
        {
            "doctype": "Bin",
            "item_code": item_code,
            "warehouse": warehouse,
            "stock_uom": stock_uom,
            "actual_qty": qty,
            "projected_qty": qty,
            "valuation_rate": valuation_rate,
            "stock_value": qty * valuation_rate,
        },
    )


def _ensure_item_tax_template(admin: FrappeSandboxClient, cleanup: CleanupTracker, *, company: str, token: str) -> str:
    existing = admin.list_docs("Item Tax Template", fields=["name"], filters={"company": company}, limit=1)
    if existing:
        return _as_str(existing[0]["name"])
    tax_account = _first_doc_name(admin, "Account", filters={"company": company, "is_group": 0, "account_type": "Tax"})
    template = admin.create_doc(
        "Item Tax Template",
        {"title": f"Perm Tax {token}", "company": company, "taxes": [{"tax_type": tax_account, "tax_rate": 21.0}]},
    )
    name = _as_str(template["name"])
    cleanup.track_doc("Item Tax Template", name)
    return name


def _assert_v1_denied(client: FrappeSandboxClient, method: str, args: JsonObject) -> None:
    resp = client.call_method(method, json_body=args)
    assert resp.status_code == 403, f"REST v1 {method} ({args!r}) returned {resp.status_code}: {resp.text[:300]}"
    payload = resp.json()
    assert isinstance(payload, dict) and "message" not in payload


def _assert_privileged_permlevel_helpers(
    client: FrappeSandboxClient,
    *,
    label: str,
    seed: dict[str, object],
    check_stock_item: bool,
    check_customer: bool,
) -> None:
    """Assert privileged logins keep upstream values across REST v1 and MCP for UC-APP9 helpers."""
    company = _as_str(seed["company"])
    if check_stock_item:
        qsb_args: JsonObject = {
            "warehouse": seed["warehouse"],
            "date": seed["posting_date"],
            "item": seed["item_code"],
        }
        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.stock.doctype.quick_stock_balance.quick_stock_balance.get_stock_item_details",
            qsb_args,
            label=label,
            req_id=21,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} quick_stock_balance: {val!r}"
            assert _as_float(val.get("qty")) == _as_float(seed["qty"])
            assert _as_float(val.get("value")) == _as_float(seed["stock_value"])

        svig_args: JsonObject = {"no_cache": 1, "filters": json.dumps({"company": company})}
        item_group = _as_str(seed["item_group"])
        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.stock.dashboard_chart_source.stock_value_by_item_group.stock_value_by_item_group.get",
            svig_args,
            label=label,
            req_id=22,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} stock_value_by_item_group: {val!r}"
            labels = val.get("labels")
            datasets = _as_dict_list(val.get("datasets"))
            assert isinstance(labels, list) and item_group in labels and len(datasets) == 1
            values = datasets[0].get("values")
            assert isinstance(values, list)
            assert _as_float(values[labels.index(item_group)]) == _as_float(seed["stock_value"])

        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.stock.doctype.item.item.get_item_details",
            {"item_code": seed["item_code"], "company": company},
            label=label,
            req_id=23,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} item.get_item_details: {val!r}"
            for key in (
                "valuation_rate",
                "standard_rate",
                "last_purchase_rate",
                "max_discount",
                "over_billing_allowance",
            ):
                assert _as_float(val.get(key)) == _as_float(seed[key]), (
                    f"{label} {surface} Item.{key}: {val.get(key)!r}"
                )
            assert any(
                _as_str(row.get("item_tax_template")) == _as_str(seed["tax_template"])
                for row in _as_dict_list(val.get("taxes"))
            )

    if check_customer:
        party_args: JsonObject = {"party": seed["customer"], "party_type": "Customer", "company": company}
        for req_id, method in (
            (24, "erpnext.accounts.party.get_party_details"),
            (25, "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_party_details"),
        ):
            for surface, val in _call_method_all_surfaces(
                client, method, party_args, label=label, req_id=req_id, include_v2=False
            ):
                assert isinstance(val, dict), f"{label} {surface} {method}: {val!r}"
                assert _as_float(val.get("commission_rate")) == _as_float(seed["commission_rate"])
                sales_team = _as_dict_list(val.get("sales_team"))
                assert len(sales_team) == 1
                assert _as_str(sales_team[0].get("sales_person")) == _as_str(seed["sales_person"])
                assert _as_float(sales_team[0].get("commission_rate")) == _as_float(seed["sales_person_commission"])
                assert _as_float(sales_team[0].get("allocated_percentage")) == 100.0


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP9")
def test_permlevel_helpers_refuse_worker_and_keep_privileged_values(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP9: Stock-value, item-detail, customer-detail, and project-costing helpers refuse Workers while keeping privileged values and supplier lookups."""
    company, abbr = _ensure_sandbox_company(admin_client)
    token = _uid()
    qty, val_rate = 4.0, 42.5
    parent_item_group = _first_doc_name(admin_client, "Item Group", filters={"is_group": 1})
    item_group = _as_str(
        admin_client.create_doc(
            "Item Group",
            {"item_group_name": f"Perm Group {token}", "parent_item_group": parent_item_group, "is_group": 0},
        )["name"]
    )
    cleanup.track_doc("Item Group", item_group)
    uom = _first_doc_name(admin_client, "UOM")
    tax_template = _ensure_item_tax_template(admin_client, cleanup, company=company, token=token)
    item_code = f"PERM-ITEM-{token}"
    admin_client.create_doc(
        "Item",
        {
            "item_code": item_code,
            "item_name": f"Perm Item {token}",
            "item_group": item_group,
            "stock_uom": uom,
            "is_stock_item": 1,
            "valuation_rate": val_rate,
            "standard_rate": 95.0,
            "max_discount": 12.5,
            "over_billing_allowance": 7.5,
            "taxes": [{"item_tax_template": tax_template}],
        },
    )
    cleanup.track_doc("Item", item_code)
    admin_client.run_bench(
        "execute", "frappe.db.set_value", "--args", json.dumps(["Item", item_code, "last_purchase_rate", 38.25])
    )
    admin_client.run_bench("execute", "frappe.clear_document_cache", "--args", json.dumps(["Item", item_code]))

    warehouse = _as_str(
        admin_client.create_doc(
            "Warehouse",
            {
                "warehouse_name": f"Perm Store {token}",
                "company": company,
                "parent_warehouse": f"All Warehouses - {abbr}",
            },
        )["name"]
    )
    cleanup.track_doc("Warehouse", warehouse)

    server_today = admin_client.run_bench("execute", "frappe.utils.nowdate").strip().strip('"')
    sle_date = (
        admin_client.run_bench("execute", "frappe.utils.add_days", "--args", json.dumps([server_today, -1]))
        .strip()
        .strip('"')
    )
    _seed_synthetic_sle(
        admin_client,
        cleanup,
        company=company,
        item_code=item_code,
        warehouse=warehouse,
        posting_date=sle_date,
        posting_time="00:00:00",
        qty=qty,
        valuation_rate=val_rate,
        token=token,
    )
    _seed_synthetic_bin(
        admin_client, cleanup, item_code=item_code, warehouse=warehouse, stock_uom=uom, qty=qty, valuation_rate=val_rate
    )

    parent_sp = _first_doc_name(admin_client, "Sales Person", filters={"is_group": 1})
    sales_person = _as_str(
        admin_client.create_doc(
            "Sales Person",
            {
                "sales_person_name": f"Perm Rep {token}",
                "parent_sales_person": parent_sp,
                "commission_rate": "8.5",
                "enabled": 1,
            },
        )["name"]
    )
    cleanup.track_doc("Sales Person", sales_person)
    customer = _as_str(
        admin_client.create_doc(
            "Customer",
            {
                "customer_name": f"Perm Customer {token}",
                "customer_type": "Company",
                "customer_group": _first_doc_name(admin_client, "Customer Group", filters={"is_group": 0}),
                "territory": _first_doc_name(admin_client, "Territory", filters={"is_group": 0}),
                "default_commission_rate": 6.5,
                "sales_team": [{"sales_person": sales_person, "commission_rate": "8.5", "allocated_percentage": 100.0}],
            },
        )["name"]
    )
    cleanup.track_doc("Customer", customer)
    supplier = _as_str(
        admin_client.create_doc(
            "Supplier",
            {
                "supplier_name": f"Perm Supplier {token}",
                "supplier_group": _first_doc_name(admin_client, "Supplier Group", filters={"is_group": 0}),
                "supplier_type": "Company",
            },
        )["name"]
    )
    cleanup.track_doc("Supplier", supplier)

    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    _, ca_client = _create_sandbox_user(
        admin_client, cleanup, prefix="ca-perm", role_profile="Company Admin", password=f"CaPermPw!{token}"
    )
    _, _, worker_client = _create_worker_via_company_admin(
        admin_client, ca_client, cleanup, company=company, prefix="worker-perm", password=f"WorkerPermPw!{token}"
    )

    # 1-4. Worker refusals across REST v1/v2 & MCP on canonical paths and module-level import aliases.
    qsb_args: JsonObject = {"warehouse": warehouse, "date": server_today, "item": item_code}
    _assert_method_denied_all_surfaces(
        worker_client,
        "erpnext.stock.doctype.quick_stock_balance.quick_stock_balance.get_stock_item_details",
        qsb_args,
        req_id=1,
    )
    _assert_v1_denied(
        worker_client,
        "erpnext.stock.doctype.quick_stock_balance.test_quick_stock_balance.get_stock_item_details",
        qsb_args,
    )

    svig_chart: JsonObject = {
        "chart": json.dumps({"name": f"test-svig-{token}"}),
        "filters": json.dumps({"company": company}),
    }
    svig_nocache: JsonObject = {"no_cache": 1, "filters": json.dumps({"company": company})}
    svig_method = "erpnext.stock.dashboard_chart_source.stock_value_by_item_group.stock_value_by_item_group.get"
    _assert_method_denied_all_surfaces(worker_client, svig_method, svig_chart, req_id=2)
    _assert_method_denied_all_surfaces(worker_client, svig_method, svig_nocache, req_id=3)
    _assert_v1_denied(
        worker_client,
        "erpnext.stock.dashboard_chart_source.stock_value_by_item_group.test_stock_value_by_item_group.get",
        svig_nocache,
    )

    _assert_method_denied_all_surfaces(
        worker_client,
        "erpnext.stock.doctype.item.item.get_item_details",
        {"item_code": item_code, "company": company},
        req_id=4,
    )

    cust_args: JsonObject = {"party": customer, "party_type": "Customer", "company": company}
    _assert_method_denied_all_surfaces(worker_client, "erpnext.accounts.party.get_party_details", cust_args, req_id=5)
    _assert_method_denied_all_surfaces(
        worker_client, "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_party_details", cust_args, req_id=6
    )
    v2_doctype = _call_method_v2(worker_client, "Sales%20Invoice/get_party_details", json_body=cust_args)
    assert v2_doctype.status_code == 403 and isinstance(v2_doctype.json(), dict) and "data" not in v2_doctype.json()
    _assert_v1_denied(
        worker_client, "erpnext.stock.doctype.company_restriction.test_company_restriction.get_party_details", cust_args
    )

    project = _as_str(
        admin_client.create_doc(
            "Project",
            {
                "project_name": f"Perm Project {token}",
                "company": company,
                "estimated_costing": 1500.0,
                "percent_complete_method": "Manual",
                "percent_complete": 25.0,
            },
        )["name"]
    )
    cleanup.track_doc("Project", project)
    costing_method = "erpnext.projects.doctype.project.costing.project_costing.get_project_costing"
    for path, data_key in ((f"/api/method/{costing_method}", "message"), (f"/api/v2/method/{costing_method}", "data")):
        # The tab reads its totals with GET; another method is refused whoever asks.
        denied = worker_client.request("GET", path, params={"project": project})
        assert denied.status_code == 403 and data_key not in denied.json(), denied.text[:300]
        allowed = ca_client.request("GET", path, params={"project": project})
        assert allowed.status_code == 200, allowed.text[:300]
        assert _as_float(allowed.json()[data_key]["summary"]["estimate"]) == 1500.0
    assert _call_mcp_method(worker_client, costing_method, {"project": project}, req_id=8).get("isError") is True
    costing_alias = "erpnext.projects.doctype.project.costing.test_project_costing.get_project_costing"
    assert worker_client.request("GET", f"/api/method/{costing_alias}", params={"project": project}).status_code == 403

    # The monthly goal graph draws only fields its caller may read, whatever record it is asked for.
    graph_method = "frappe.utils.goal.get_monthly_goal_graph_data"
    last_month = (date.fromisoformat(server_today).replace(day=1) - timedelta(days=1)).isoformat()
    task = _as_str(
        admin_client.create_doc(
            "Task",
            {"subject": f"Perm Task {token}", "project": project, "exp_start_date": last_month},
        )["name"]
    )
    cleanup.track_doc("Task", task)
    project_graph: JsonObject = {
        "title": "Progress",
        "doctype": "Project",
        "docname": project,
        "goal_value_field": "percent_complete",
        "goal_total_field": "percent_complete",
        "goal_history_field": "notes",
        "goal_doctype": "Task",
        "goal_doctype_link": "project",
        "goal_field": "progress",
        "date_field": "exp_start_date",
        "aggregation": "count",
    }
    for name, hidden in (
        ("goal_value_field", "estimated_costing"),
        ("goal_total_field", "estimated_costing"),
        ("goal_history_field", "estimated_costing"),
        ("goal_field", "total_costing_amount"),
        # A table the Worker may read: its rows carry fields with levels of their own.
        ("goal_value_field", "users"),
        ("goal_total_field", "users"),
    ):
        _assert_method_denied_all_surfaces(worker_client, graph_method, {**project_graph, name: hidden}, req_id=9)
        _assert_v1_denied(
            worker_client, "frappe.tests.test_goal.get_monthly_goal_graph_data", {**project_graph, name: hidden}
        )
    # The graph takes the running month from the record itself and counts the tasks of the months before it.
    drawn_graphs: tuple[tuple[FrappeSandboxClient, str, JsonObject, list[float]], ...] = (
        (worker_client, "worker", {}, [1.0, 25.0]),
        (worker_client, "worker", {"date_field": "creation"}, [0.0, 25.0]),
        (ca_client, "company_admin", {"goal_total_field": "estimated_costing"}, [1.0, 1500.0]),
    )
    for client, label, choice, last_two_months in drawn_graphs:
        for surface, graph in _call_method_all_surfaces(
            client, graph_method, {**project_graph, **choice}, label=label, req_id=10
        ):
            assert isinstance(graph, dict), f"{surface}: {graph!r}"
            assert graph["data"]["datasets"][0]["values"] == [0.0] * 10 + last_two_months, f"{surface}: {graph!r}"

    # A Worker reads the company without its credit limit, sales target and turnover.
    limit_before = _as_float(admin_client.get_doc("Company", company).get("credit_limit"))
    admin_client.update_doc("Company", company, {"credit_limit": 777.0})
    try:
        assert _as_float(ca_client.get_doc("Company", company).get("credit_limit")) == 777.0
        assert not worker_client.get_doc("Company", company).get("credit_limit")
    finally:
        admin_client.update_doc("Company", company, {"credit_limit": limit_before})

    # 5. Worker Supplier lookup stays usable across REST v1/v2 & MCP.
    for surface, value in _call_method_all_surfaces(
        worker_client,
        "erpnext.accounts.party.get_party_details",
        {"party": supplier, "party_type": "Supplier", "company": company},
        label="Worker",
        req_id=7,
    ):
        assert isinstance(value, dict) and _as_str(value.get("supplier")) == supplier, f"Worker {surface}: {value!r}"

    # 6. Privileged logins keep exact upstream values across REST v1 and MCP.
    seed: dict[str, object] = {
        "company": company,
        "warehouse": warehouse,
        "posting_date": server_today,
        "item_code": item_code,
        "item_group": item_group,
        "tax_template": tax_template,
        "qty": qty,
        "stock_value": qty * val_rate,
        "valuation_rate": val_rate,
        "standard_rate": 95.0,
        "last_purchase_rate": 38.25,
        "max_discount": 12.5,
        "over_billing_allowance": 7.5,
        "customer": customer,
        "sales_person": sales_person,
        "commission_rate": 6.5,
        "sales_person_commission": 8.5,
    }
    privileged_matrix: list[tuple[str, FrappeSandboxClient, bool, bool]] = [
        ("Company Admin", ca_client, True, True),
        ("Administrator", admin_client, True, True),
    ]
    for role_label, prefix, roles, chk_stock, chk_cust in (
        ("Stock User", "stock-user-perm", ["Stock User"], True, True),
        ("Stock Manager", "stock-mgr-perm", ["Stock Manager"], True, True),
        ("Sales User", "sales-user-perm", ["Sales User"], True, True),
        ("Purchase User", "purch-user-perm", ["Purchase User"], True, False),
        ("Sales Manager", "sales-mgr-perm", ["Sales Manager"], False, True),
    ):
        _, role_client = _create_sandbox_user(
            admin_client, cleanup, prefix=prefix, roles=roles, password=f"PrivPermPw!{token}"
        )
        privileged_matrix.append((role_label, role_client, chk_stock, chk_cust))

    # ERPNext's validate_employee_role strips Employee unless a linked Employee record references user_id.
    sm_email, sm_client = _create_sandbox_user(
        admin_client, cleanup, prefix="sysmgr-emp-perm", roles=["System Manager"], password=f"PrivPermPw!{token}"
    )
    sm_emp = admin_client.create_doc(
        "Employee",
        {
            "first_name": f"SysMgrEmp{token}",
            "gender": _first_doc_name(admin_client, "Gender"),
            "date_of_birth": "1990-01-01",
            "date_of_joining": "2026-01-01",
            "company": company,
            "status": "Active",
            "user_id": sm_email,
            "create_user_permission": 0,
        },
    )
    cleanup.track_doc("Employee", _as_str(sm_emp["name"]))
    assert {"System Manager", "Employee"}.issubset(_extract_roles(admin_client.get_doc("User", sm_email)))
    privileged_matrix.append(("System Manager + Employee", sm_client, True, True))

    for role_label, role_client, chk_stock, chk_cust in privileged_matrix:
        _assert_privileged_permlevel_helpers(
            role_client, label=role_label, seed=seed, check_stock_item=chk_stock, check_customer=chk_cust
        )


def _assert_privileged_timesheet_contact_helpers(
    client: FrappeSandboxClient,
    *,
    label: str,
    seed: dict[str, object],
    timesheet_name: str,
    timelog_name: str,
    billing_hours: float,
    billing_amount: float,
    check_rates: bool,
    check_project_queries: bool,
    check_contact: bool,
) -> None:
    """Assert privileged logins retain upstream values over REST v1 and MCP for UC-APP10 helpers."""
    company_currency = _as_str(seed["company_currency"])
    if check_rates:
        args: JsonObject = {
            "employee": seed["colleague_emp"],
            "activity_type": seed["activity_type"],
            "currency": company_currency,
        }
        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.projects.doctype.timesheet.timesheet.get_activity_cost",
            args,
            label=label,
            req_id=31,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} get_activity_cost: {val!r}"
            assert _as_float(val.get("billing_rate")) == _as_float(seed["billing_rate"])
            assert _as_float(val.get("costing_rate")) == _as_float(seed["costing_rate"])

        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_detail_rate",
            {"timelog": timelog_name, "currency": company_currency},
            label=label,
            req_id=32,
            include_v2=False,
        ):
            assert _as_float(val) == billing_amount, f"{label} {surface} get_timesheet_detail_rate: {val!r}"

        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_data",
            {"name": timesheet_name},
            label=label,
            req_id=36,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} get_timesheet_data: {val!r}"
            assert _as_float(val.get("billing_hours")) == billing_hours
            assert _as_float(val.get("billing_amount")) == billing_amount

    if check_project_queries:
        pw_args: JsonObject = {"project": seed["project"], "parent": timesheet_name}
        for req_id, method in (
            (33, "erpnext.projects.doctype.timesheet.timesheet.get_projectwise_timesheet_data"),
            (34, "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_projectwise_timesheet_data"),
        ):
            for surface, val in _call_method_all_surfaces(
                client, method, pw_args, label=label, req_id=req_id, include_v2=False
            ):
                rows = _as_dict_list(val)
                assert len(rows) == 1, f"{label} {surface} {method}: {val!r}"
                assert _as_str(rows[0].get("name")) == timelog_name
                assert _as_float(rows[0].get("billing_hours")) == billing_hours
                assert _as_float(rows[0].get("billing_amount")) == billing_amount

        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_data",
            {"name": timesheet_name, "project": seed["project"]},
            label=label,
            req_id=35,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} get_timesheet_data(project): {val!r}"
            assert _as_float(val.get("billing_hours")) == billing_hours
            assert _as_str(val.get("timesheet_detail")) == timelog_name

    if check_contact:
        for surface, val in _call_method_all_surfaces(
            client,
            "erpnext.setup.doctype.employee.employee.get_contact_details",
            {"employee": seed["colleague_emp"]},
            label=label,
            req_id=37,
            include_v2=False,
        ):
            assert isinstance(val, dict), f"{label} {surface} get_contact_details: {val!r}"
            assert _as_str(val.get("contact_email")) == _as_str(seed["colleague_email"])


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP10")
def test_timesheet_and_employee_contact_helpers_withhold_hidden_values_from_worker(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP10: Timesheet rate, billing, and employee contact helpers hide permlevel-3 values from Workers while keeping hour logging and privileged access usable."""
    company, _ = _ensure_sandbox_company(admin_client)
    company_currency = _as_str(admin_client.get_doc("Company", company).get("default_currency")) or "EUR"
    token = _uid()
    billing_rate, costing_rate, worker_hours = 120.0, 55.0, 3.0
    worker_billing_amount = billing_rate * worker_hours

    activity_type = _as_str(
        admin_client.create_doc(
            "Activity Type",
            {"activity_type": f"Guard Activity {token}", "billing_rate": billing_rate, "costing_rate": costing_rate},
        )["name"]
    )
    cleanup.track_doc("Activity Type", activity_type)
    project = _as_str(
        admin_client.create_doc("Project", {"project_name": f"Guard Project {token}", "company": company})["name"]
    )
    cleanup.track_doc("Project", project)

    colleague_email = f"colleague-private-{token}@sandbox.test"
    colleague_emp = _as_str(
        admin_client.create_doc(
            "Employee",
            {
                "first_name": f"Colleague{token}",
                "gender": _first_doc_name(admin_client, "Gender"),
                "date_of_birth": "1991-04-12",
                "date_of_joining": "2026-01-10",
                "company": company,
                "status": "Active",
                "personal_email": colleague_email,
                "prefered_contact_email": "Personal Email",
            },
        )["name"]
    )
    cleanup.track_doc("Employee", colleague_emp)
    assert _as_str(admin_client.get_doc("Employee", colleague_emp).get("prefered_email")) == colleague_email

    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    _, ca_client = _create_sandbox_user(
        admin_client, cleanup, prefix="ca-ts", role_profile="Company Admin", password=f"CaTsPw!{token}"
    )
    worker_emp, _, worker_client = _create_worker_via_company_admin(
        admin_client, ca_client, cleanup, company=company, prefix="worker-ts", password=f"WorkerTsPw!{token}"
    )

    def _submit_billable_timesheet(
        owner: FrappeSandboxClient, employee: str, from_time: str, hours: float, *, amended_from: str | None = None
    ) -> str:
        payload: JsonObject = {
            "company": company,
            "employee": employee,
            "currency": company_currency,
            "time_logs": [
                {
                    "activity_type": activity_type,
                    "from_time": from_time,
                    "hours": hours,
                    "project": project,
                    "is_billable": 1,
                }
            ],
        }
        if amended_from is not None:
            payload["amended_from"] = amended_from
        ts_name = _as_str(owner.create_doc("Timesheet", payload)["name"])
        cleanup.track_doc("Timesheet", ts_name)
        assert owner.submit_doc_response("Timesheet", ts_name).status_code == 200
        return ts_name

    # Seed Worker's own submitted billable Timesheet and verify server-computed rates stay hidden from Worker.
    worker_ts_name = _submit_billable_timesheet(worker_client, worker_emp, "2026-12-06 08:00:00", worker_hours)
    ca_ts_logs = _as_dict_list(ca_client.get_doc("Timesheet", worker_ts_name).get("time_logs"))
    assert len(ca_ts_logs) == 1
    worker_timelog_name = _as_str(ca_ts_logs[0].get("name"))
    assert worker_timelog_name
    assert _as_float(ca_ts_logs[0].get("billing_rate")) == billing_rate
    assert _as_float(ca_ts_logs[0].get("costing_rate")) == costing_rate
    assert _as_float(ca_ts_logs[0].get("billing_hours")) == worker_hours
    assert _as_float(ca_ts_logs[0].get("billing_amount")) == worker_billing_amount

    worker_ts_view = worker_client.get_doc("Timesheet", worker_ts_name)
    worker_ts_logs = _as_dict_list(worker_ts_view.get("time_logs"))
    assert len(worker_ts_logs) == 1 and _as_float(worker_ts_view.get("total_billable_amount")) == 0.0
    for hidden_key in ("billing_rate", "costing_rate", "billing_amount", "billing_hours"):
        assert _as_float(worker_ts_logs[0].get(hidden_key)) == 0.0

    # 1. Worker: get_activity_cost (canonical + test_timesheet alias, with invalid non-company currency) zeroes rates.
    cost_args_worker: JsonObject = {
        "employee": colleague_emp,
        "activity_type": activity_type,
        "currency": "INVALID-CCY",
    }
    for req_id, method in (
        (1, "erpnext.projects.doctype.timesheet.timesheet.get_activity_cost"),
        (2, "erpnext.projects.doctype.timesheet.test_timesheet.get_activity_cost"),
    ):
        for surface, value in _call_method_all_surfaces(
            worker_client, method, cost_args_worker, label="Worker", req_id=req_id
        ):
            assert isinstance(value, dict) and set(value.keys()) == {"billing_rate", "costing_rate"}, (
                f"Worker {surface} {method}: {value!r}"
            )
            assert _as_float(value["billing_rate"]) == 0.0 and _as_float(value["costing_rate"]) == 0.0

    # 2-5. Worker refusals across REST v1/v2 & MCP on canonical paths and module-level import aliases.
    pw_args: JsonObject = {"project": project, "parent": worker_ts_name}
    denied_calls: tuple[tuple[int, str, JsonObject], ...] = (
        (
            3,
            "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_detail_rate",
            {"timelog": worker_timelog_name, "currency": company_currency},
        ),
        (4, "erpnext.projects.doctype.timesheet.timesheet.get_projectwise_timesheet_data", pw_args),
        (5, "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_projectwise_timesheet_data", pw_args),
        (6, "erpnext.projects.doctype.timesheet.test_timesheet.get_projectwise_timesheet_data", pw_args),
        (
            7,
            "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_data",
            {"name": worker_ts_name, "project": project},
        ),
        (8, "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_data", {"name": worker_ts_name}),
        (9, "erpnext.setup.doctype.employee.employee.get_contact_details", {"employee": colleague_emp}),
    )
    for req_id, method, args in denied_calls:
        _assert_method_denied_all_surfaces(worker_client, method, args, req_id=req_id)

    v2_si_pw = _call_method_v2(worker_client, "Sales%20Invoice/get_projectwise_timesheet_data", json_body=pw_args)
    assert v2_si_pw.status_code == 403 and isinstance(v2_si_pw.json(), dict) and "data" not in v2_si_pw.json()

    # 6. Privileged logins keep exact upstream values across REST v1 and MCP.
    seed: dict[str, object] = {
        "company_currency": company_currency,
        "activity_type": activity_type,
        "billing_rate": billing_rate,
        "costing_rate": costing_rate,
        "project": project,
        "colleague_emp": colleague_emp,
        "colleague_email": colleague_email,
    }
    privileged_matrix: list[tuple[str, FrappeSandboxClient, bool, bool, bool]] = [
        ("Company Admin", ca_client, True, True, True),
        ("Administrator", admin_client, True, True, True),
    ]
    for role_label, prefix, roles, chk_rates, chk_proj, chk_contact in (
        ("Projects User", "proj-user-ts", ["Projects User"], True, True, False),
        ("Accounts User", "acct-user-ts", ["Accounts User"], True, False, False),
        ("HR Manager", "hr-mgr-ts", ["HR Manager"], False, False, True),
    ):
        _, role_client = _create_sandbox_user(
            admin_client, cleanup, prefix=prefix, roles=roles, password=f"PrivTsPw!{token}"
        )
        privileged_matrix.append((role_label, role_client, chk_rates, chk_proj, chk_contact))

    for role_label, role_client, chk_rates, chk_proj, chk_contact in privileged_matrix:
        _assert_privileged_timesheet_contact_helpers(
            role_client,
            label=role_label,
            seed=seed,
            timesheet_name=worker_ts_name,
            timelog_name=worker_timelog_name,
            billing_hours=worker_hours,
            billing_amount=worker_billing_amount,
            check_rates=chk_rates,
            check_project_queries=chk_proj,
            check_contact=chk_contact,
        )

    # System Manager + Employee holds Timesheet level-0 read only as if_owner, so verify against its own timesheet.
    sm_email, sm_client = _create_sandbox_user(
        admin_client, cleanup, prefix="sysmgr-emp-ts", roles=["System Manager"], password=f"PrivTsPw!{token}"
    )
    sm_emp = _as_str(
        admin_client.create_doc(
            "Employee",
            {
                "first_name": f"SysMgrTs{token}",
                "gender": _first_doc_name(admin_client, "Gender"),
                "date_of_birth": "1990-01-01",
                "date_of_joining": "2026-01-01",
                "company": company,
                "status": "Active",
                "user_id": sm_email,
                "create_user_permission": 0,
            },
        )["name"]
    )
    cleanup.track_doc("Employee", sm_emp)
    assert {"System Manager", "Employee"}.issubset(_extract_roles(admin_client.get_doc("User", sm_email)))

    sm_hours = 2.0
    sm_ts_name = _submit_billable_timesheet(sm_client, sm_emp, "2026-12-07 08:00:00", sm_hours)
    sm_ts_logs = _as_dict_list(admin_client.get_doc("Timesheet", sm_ts_name).get("time_logs"))
    assert len(sm_ts_logs) == 1
    _assert_privileged_timesheet_contact_helpers(
        sm_client,
        label="System Manager + Employee",
        seed=seed,
        timesheet_name=sm_ts_name,
        timelog_name=_as_str(sm_ts_logs[0].get("name")),
        billing_hours=sm_hours,
        billing_amount=billing_rate * sm_hours,
        check_rates=True,
        check_project_queries=True,
        check_contact=True,
    )

    # 7. Worker retains own-hours cancel + amend + resubmit lifecycle with server-computed rates hidden on read-back.
    assert worker_client.cancel_doc_response("Timesheet", worker_ts_name).status_code == 200
    assert _as_int(worker_client.get_doc("Timesheet", worker_ts_name).get("docstatus")) == 2
    amended_hours = 4.0
    amended_ts_name = _submit_billable_timesheet(
        worker_client, worker_emp, "2026-12-06 08:00:00", amended_hours, amended_from=worker_ts_name
    )
    assert _as_int(worker_client.get_doc("Timesheet", amended_ts_name).get("docstatus")) == 1
    ca_amended_logs = _as_dict_list(ca_client.get_doc("Timesheet", amended_ts_name).get("time_logs"))
    assert len(ca_amended_logs) == 1 and _as_float(ca_amended_logs[0].get("billing_amount")) == (
        billing_rate * amended_hours
    )
    worker_amended_view = worker_client.get_doc("Timesheet", amended_ts_name)
    worker_amended_logs = _as_dict_list(worker_amended_view.get("time_logs"))
    assert len(worker_amended_logs) == 1 and _as_float(worker_amended_view.get("total_billable_amount")) == 0.0
    assert _as_float(worker_amended_logs[0].get("billing_rate")) == 0.0
    assert _as_float(worker_amended_logs[0].get("billing_amount")) == 0.0


def _assert_billed(
    reader: FrappeSandboxClient, timesheet: str, *, hours: float, billing_rate: float, costing_rate: float
) -> None:
    """The one time log of a Timesheet and the totals carry these hours at these rates."""
    record = reader.get_doc("Timesheet", timesheet)
    logs = _as_dict_list(record.get("time_logs"))
    assert len(logs) == 1
    amounts = {"billing_amount": hours * billing_rate, "costing_amount": hours * costing_rate}
    expected = {"hours": hours, "billing_hours": hours, "billing_rate": billing_rate, "costing_rate": costing_rate}
    assert {field: _as_float(logs[0].get(field)) for field in expected | amounts} == expected | amounts
    totals = {
        "total_hours": hours,
        "total_billable_hours": hours,
        "total_billable_amount": amounts["billing_amount"],
        "total_costing_amount": amounts["costing_amount"],
    }
    assert {field: _as_float(record.get(field)) for field in totals} == totals


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP14")
def test_worker_hours_carry_the_configured_rates_and_the_hours_worked(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP14: No request of a Worker decides a rate or billing hours, and a rate set by a Company Admin stays."""
    company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()
    repair, survey = (
        _as_str(
            admin_client.create_doc(
                "Activity Type",
                {"activity_type": f"{name} {token}", "billing_rate": billing_rate, "costing_rate": costing_rate},
            )["name"]
        )
        for name, billing_rate, costing_rate in (("Repair", 50.0, 20.0), ("Survey", 200.0, 80.0))
    )
    cleanup.track_doc("Activity Type", repair)
    cleanup.track_doc("Activity Type", survey)

    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    _, ca_client = _create_sandbox_user(
        admin_client, cleanup, prefix="ca-rate", role_profile="Company Admin", password=f"CaRatePw!{token}"
    )
    worker_emp, _, worker = _create_worker_via_company_admin(
        admin_client, ca_client, cleanup, company=company, prefix="worker-rate", password=f"WorkerRatePw!{token}"
    )

    def two_hours_of_repair(day: str) -> JsonObject:
        return {
            "company": company,
            "employee": worker_emp,
            "time_logs": [
                {
                    "activity_type": repair,
                    "is_billable": 1,
                    "from_time": f"{day} 08:00:00",
                    "to_time": f"{day} 10:00:00",
                    "hours": 2.0,
                    "billing_hours": 10.0,
                    "billing_rate": 999.0,
                    "costing_rate": 1.0,
                }
            ],
        }

    # Recorded and corrected over REST, on the Timesheet as a whole.
    by_rest = _as_str(worker.create_doc("Timesheet", two_hours_of_repair("2026-11-02"))["name"])
    cleanup.track_doc("Timesheet", by_rest)
    _assert_billed(ca_client, by_rest, hours=2.0, billing_rate=50.0, costing_rate=20.0)
    logs = _as_dict_list(worker.get_doc("Timesheet", by_rest).get("time_logs"))
    logs[0].update({"activity_type": survey, "to_time": "2026-11-02 11:00:00", "hours": 3.0})
    worker.update_doc("Timesheet", by_rest, {"time_logs": logs})
    _assert_billed(ca_client, by_rest, hours=3.0, billing_rate=200.0, costing_rate=80.0)

    # A row under a name the Timesheet does not hold would count in the totals without being stored.
    stray = {**logs[0], "name": f"stray-{token}", "from_time": "2026-11-02 13:00:00", "to_time": "2026-11-02 14:00:00"}
    refused = worker.update_doc_response("Timesheet", by_rest, {"time_logs": [*logs, {**stray, "billing_rate": 999.0}]})
    assert refused.status_code == 417, refused.text[:400]
    _assert_billed(ca_client, by_rest, hours=3.0, billing_rate=200.0, costing_rate=80.0)

    # Recorded over MCP, and corrected there on the time log itself.
    created = _call_mcp_tool(
        worker, "create_document", {"doctype": "Timesheet", "data": two_hours_of_repair("2026-11-03")}
    )
    assert created.get("isError") is False, created
    content = created.get("structuredContent")
    assert isinstance(content, dict)
    by_mcp = _as_str(content.get("name"))
    cleanup.track_doc("Timesheet", by_mcp)
    _assert_billed(ca_client, by_mcp, hours=2.0, billing_rate=50.0, costing_rate=20.0)
    time_log = _as_str(_as_dict_list(worker.get_doc("Timesheet", by_mcp).get("time_logs"))[0].get("name"))
    corrected = _call_mcp_tool(
        worker,
        "update_document",
        {
            "doctype": "Timesheet Detail",
            "name": time_log,
            "data": {"activity_type": survey, "to_time": "2026-11-03 10:30:00", "hours": 2.5},
        },
    )
    assert corrected.get("isError") is False, corrected
    _assert_billed(ca_client, by_mcp, hours=2.5, billing_rate=200.0, costing_rate=80.0)

    # Rates a Company Admin set are a decision, which the Worker's correction and submission leave alone.
    agreed = _as_str(worker.create_doc("Timesheet", two_hours_of_repair("2026-11-04"))["name"])
    cleanup.track_doc("Timesheet", agreed)
    logs = _as_dict_list(ca_client.get_doc("Timesheet", agreed).get("time_logs"))
    logs[0].update({"billing_rate": 95.0, "costing_rate": 45.0})
    ca_client.update_doc("Timesheet", agreed, {"time_logs": logs})
    logs = _as_dict_list(worker.get_doc("Timesheet", agreed).get("time_logs"))
    logs[0].update({"to_time": "2026-11-04 11:00:00", "hours": 3.0})
    worker.update_doc("Timesheet", agreed, {"time_logs": logs})
    assert worker.submit_doc_response("Timesheet", agreed).status_code == 200
    _assert_billed(ca_client, agreed, hours=3.0, billing_rate=95.0, costing_rate=45.0)

    # A submitted record is corrected by its amendment, so its totals keep the hours of its time logs.
    worker.update_doc("Timesheet", agreed, {"total_hours": 40.0, "total_billable_hours": 40.0})
    _assert_billed(ca_client, agreed, hours=3.0, billing_rate=95.0, costing_rate=45.0)


def _ensure_site_blueprint(admin: FrappeSandboxClient) -> None:
    """Install and migrate site_blueprint so its Role fixture and auth_hooks are active."""
    if "site_blueprint" not in admin.run_bench("list-apps"):
        admin.run_bench("install-app", "site_blueprint")
    admin.run_bench("migrate")
    assert admin.get_doc_response("Role", "Calendar Publisher Read").status_code == 200


def _bind_calendar_publishers(
    admin: FrappeSandboxClient, cleanup: CleanupTracker, bindings: dict[str, JsonObject]
) -> None:
    """Add publisher bindings to site_config.json, reload every worker, and restore the prior ones afterwards.

    The site's encryption key is persisted first, so bind before issuing API keys: every worker then
    encrypts and decrypts api_secret from the identical site configuration.
    """
    admin.run_bench("execute", "frappe.utils.password.get_encryption_key")
    site_cfg = admin.read_site_config()
    assert _as_str(site_cfg.get("encryption_key")), "expected persisted encryption_key in site_config.json"
    had_prior_bindings = "calendar_publisher_bindings" in site_cfg
    raw_prior_bindings = site_cfg.get("calendar_publisher_bindings")
    prior_bindings: dict[str, object] = (
        {str(k): v for k, v in raw_prior_bindings.items()} if isinstance(raw_prior_bindings, dict) else {}
    )

    def _restore_bindings() -> None:
        latest_cfg = admin.read_site_config()
        if had_prior_bindings:
            latest_cfg["calendar_publisher_bindings"] = prior_bindings
        else:
            latest_cfg.pop("calendar_publisher_bindings", None)
        admin.write_site_config_and_reload(latest_cfg)

    cleanup.track_restore(_restore_bindings)
    admin.write_site_config_and_reload({**site_cfg, "calendar_publisher_bindings": {**prior_bindings, **bindings}})


def _create_token_user(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    email: str,
    first_name: str,
    user_type: str,
    roles: tuple[str, ...],
) -> dict[str, str]:
    """Create a user holding exactly `roles` and return the headers that authenticate it by API token."""
    admin.create_doc(
        "User",
        {
            "email": email,
            "first_name": first_name,
            "user_type": user_type,
            "enabled": 1,
            "send_welcome_email": 0,
            "roles": [{"role": role} for role in roles],
        },
    )
    cleanup.track_doc("User", email)
    keys_resp = admin.call_method("frappe.core.doctype.user.user.generate_keys", json_body={"user": email})
    assert keys_resp.status_code == 200
    api_secret = _as_str(keys_resp.json().get("message", {}).get("api_secret"))
    api_key = _as_str(admin.get_doc("User", email).get("api_key"))
    assert api_key and api_secret
    return {"Authorization": f"token {api_key}:{api_secret}"}


def _create_second_company(
    admin: FrappeSandboxClient, cleanup: CleanupTracker, *, first_company: str, name: str, abbr: str
) -> str:
    """Create another accounting Company on the site, in the first one's currency and country."""
    first = admin.get_doc("Company", first_company)
    admin.create_doc(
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
        # HRMS v16's Company on_update hook appends an Expense Claim Account child row for
        # the new company to each Expense Claim Type; strip only rows referencing this
        # company before CleanupTracker deletes it.
        for row in admin.list_docs("Expense Claim Type", fields=["name"]):
            ect_name = _as_str(row.get("name"))
            if not ect_name:
                continue
            accounts = _as_dict_list(admin.get_doc("Expense Claim Type", ect_name).get("accounts"))
            filtered = [acct for acct in accounts if _as_str(acct.get("company")) != name]
            if len(filtered) != len(accounts):
                admin.update_doc("Expense Claim Type", ect_name, {"accounts": filtered})

    cleanup.track_restore(_cleanup_claim_accounts)
    return name


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP11")
def test_dedicated_calendar_publisher_identity_reads_only_minimized_approved_absences_and_refuses_excluded_access(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP11: Dedicated non-Desk integration identity reads paginated minimized approved absences via real Frappe routing and is refused all excluded access."""
    company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()
    site_fqdn = admin_client.config.site.lower()

    _ensure_site_blueprint(admin_client)

    prior_enable_mcp = _as_int(admin_client.get_doc("System Settings", "System Settings").get("enable_mcp"))
    cleanup.track_restore(
        lambda: admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": prior_enable_mcp})
    )
    if prior_enable_mcp != 1:
        admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 1})

    pub_email = f"cal-publisher-{token}@sandbox.test"
    over_email = f"cal-overpriv-{token}@sandbox.test"

    binding: JsonObject = {"company": company, "site_fqdn": site_fqdn, "display_name_field": "first_name"}
    _bind_calendar_publishers(admin_client, cleanup, {pub_email: binding, over_email: binding})

    # Create a dedicated Website User holding ONLY Calendar Publisher Read (no Desk User / Employee).
    pub_headers = _create_token_user(
        admin_client,
        cleanup,
        email=pub_email,
        first_name=f"CalPub{token}",
        user_type="Website User",
        roles=("Calendar Publisher Read",),
    )
    # Also create an over-privileged user holding both Calendar Publisher Read and Desk User (must be refused).
    over_headers = _create_token_user(
        admin_client,
        cleanup,
        email=over_email,
        first_name=f"CalOver{token}",
        user_type="System User",
        roles=("Calendar Publisher Read", "Desk User"),
    )

    # Seed a second accounting Company on the same site to prove cross-company exclusion during ordinary reads.
    company_currency = _as_str(admin_client.get_doc("Company", company).get("default_currency")) or "EUR"
    other_company = _create_second_company(
        admin_client, cleanup, first_company=company, name=f"Other Co {token}", abbr=f"O{token[:4].upper()}"
    )

    # Establish a Holiday List and submitted Holiday List Assignments for both the primary and
    # second accounting companies when absent so HRMS v16 leave validation resolves holidays
    # cleanly regardless of sandbox pre-seeding.
    holiday_list = _as_str(
        admin_client.create_doc(
            "Holiday List",
            {
                "holiday_list_name": f"CalPub Holidays {token}",
                "from_date": "2025-01-01",
                "to_date": "2026-12-31",
            },
        )["name"]
    )
    cleanup.track_doc("Holiday List", holiday_list)
    if not admin_client.list_docs(
        "Holiday List Assignment",
        fields=["name"],
        filters={"applicable_for": "Company", "assigned_to": company, "docstatus": 1},
        limit=1,
    ):
        primary_hla = _as_str(
            admin_client.create_doc(
                "Holiday List Assignment",
                {
                    "applicable_for": "Company",
                    "assigned_to": company,
                    "holiday_list": holiday_list,
                    "from_date": "2025-01-01",
                },
            )["name"]
        )
        cleanup.track_doc("Holiday List Assignment", primary_hla)
        assert admin_client.submit_doc_response("Holiday List Assignment", primary_hla).status_code == 200
    other_hla = _as_str(
        admin_client.create_doc(
            "Holiday List Assignment",
            {
                "applicable_for": "Company",
                "assigned_to": other_company,
                "holiday_list": holiday_list,
                "from_date": "2025-01-01",
            },
        )["name"]
    )
    cleanup.track_doc("Holiday List Assignment", other_hla)
    assert admin_client.submit_doc_response("Holiday List Assignment", other_hla).status_code == 200

    # Seed Employees (with private personal details), Leave Type, Leave Applications (bound + other company), Event, and Timesheet.
    gender = _first_doc_name(admin_client, "Gender")
    emp1 = _as_str(
        admin_client.create_doc(
            "Employee",
            {
                "first_name": f"Robin{token}",
                "last_name": "SecretSurname",
                "gender": gender,
                "date_of_birth": "1990-05-10",
                "date_of_joining": "2025-01-10",
                "company": company,
                "status": "Active",
                "personal_email": f"robin-{token}@private.invalid",
            },
        )["name"]
    )
    cleanup.track_doc("Employee", emp1)
    emp2 = _as_str(
        admin_client.create_doc(
            "Employee",
            {
                "first_name": f"Sora{token}",
                "last_name": "PrivateSurname",
                "gender": gender,
                "date_of_birth": "1992-07-14",
                "date_of_joining": "2025-01-10",
                "company": company,
                "status": "Active",
                "personal_email": f"sora-{token}@private.invalid",
            },
        )["name"]
    )
    cleanup.track_doc("Employee", emp2)
    emp_other = _as_str(
        admin_client.create_doc(
            "Employee",
            {
                "first_name": f"ForeignEmp{token}",
                "last_name": "OtherCompanySurname",
                "gender": gender,
                "date_of_birth": "1993-08-20",
                "date_of_joining": "2025-01-10",
                "company": other_company,
                "status": "Active",
                "personal_email": f"foreign-{token}@private.invalid",
            },
        )["name"]
    )
    cleanup.track_doc("Employee", emp_other)

    leave_type = _as_str(
        admin_client.create_doc(
            "Leave Type",
            {
                "leave_type_name": f"PrivateMedical-{token}",
                "allow_negative": 1,
                "is_lwp": 1,
                "include_holiday": 1,
            },
        )["name"]
    )
    cleanup.track_doc("Leave Type", leave_type)

    created_leaves: list[str] = []

    def _cleanup_leave_dependents() -> None:
        if not created_leaves:
            return
        for leave_name in reversed(created_leaves):
            resp = admin_client.get_doc_response("Leave Application", leave_name)
            if resp.status_code == 200:
                data = resp.json().get("data")
                if isinstance(data, dict) and _as_int(data.get("docstatus")) == 1:
                    cancel_resp = admin_client.cancel_doc_response("Leave Application", leave_name)
                    assert cancel_resp.status_code == 200, (
                        f"failed to cancel Leave Application {leave_name}: {cancel_resp.text[:300]}"
                    )
        linked_attendance = admin_client.list_docs(
            "Attendance",
            fields=["name", "docstatus"],
            filters={"leave_application": ["in", created_leaves]},
        )
        for att in linked_attendance:
            att_name = _as_str(att.get("name"))
            if not att_name:
                continue
            if _as_int(att.get("docstatus")) == 1:
                admin_client.cancel_doc_response("Attendance", att_name)
            admin_client.delete_doc("Attendance", att_name)
        linked_ledger = admin_client.list_docs(
            "Leave Ledger Entry",
            fields=["name", "docstatus"],
            filters={"transaction_type": "Leave Application", "transaction_name": ["in", created_leaves]},
        )
        for entry in linked_ledger:
            entry_name = _as_str(entry.get("name"))
            if not entry_name:
                continue
            if _as_int(entry.get("docstatus")) == 1:
                admin_client.cancel_doc_response("Leave Ledger Entry", entry_name)
            admin_client.delete_doc("Leave Ledger Entry", entry_name)

    cleanup.track_restore(_cleanup_leave_dependents)

    def _create_leave(
        employee: str,
        *,
        leave_company: str = company,
        from_date: str,
        to_date: str,
        status: str,
        description: str,
        half_day: int = 0,
        half_day_date: str | None = None,
        submit: bool = False,
        cancel: bool = False,
    ) -> str:
        payload: JsonObject = {
            "employee": employee,
            "company": leave_company,
            "leave_type": leave_type,
            "from_date": from_date,
            "to_date": to_date,
            "half_day": half_day,
            "status": status,
            "description": description,
        }
        if half_day_date is not None:
            payload["half_day_date"] = half_day_date
        name = _as_str(admin_client.create_doc("Leave Application", payload)["name"])
        created_leaves.append(name)
        cleanup.track_doc("Leave Application", name)
        if submit:
            assert admin_client.submit_doc_response("Leave Application", name).status_code == 200
        if cancel:
            assert admin_client.cancel_doc_response("Leave Application", name).status_code == 200
        return name

    lap_app_1 = _create_leave(
        emp1,
        from_date="2026-06-01",
        to_date="2026-06-02",
        status="Approved",
        description=f"Private surgery {token}",
        submit=True,
    )
    lap_app_2 = _create_leave(
        emp2,
        from_date="2026-06-10",
        to_date="2026-06-10",
        status="Approved",
        description=f"Private clinic {token}",
        half_day=1,
        half_day_date="2026-06-10",
        submit=True,
    )
    lap_app_3 = _create_leave(
        emp1,
        from_date="2026-06-12",
        to_date="2026-06-13",
        status="Approved",
        description=f"Private notes {token}",
        submit=True,
    )
    lap_other_company = _create_leave(
        emp_other,
        leave_company=other_company,
        from_date="2026-06-08",
        to_date="2026-06-09",
        status="Approved",
        description=f"Foreign company leave {token}",
        submit=True,
    )
    lap_open = _create_leave(
        emp1, from_date="2026-06-15", to_date="2026-06-15", status="Open", description="Open leave"
    )
    lap_rejected = _create_leave(
        emp1,
        from_date="2026-06-16",
        to_date="2026-06-16",
        status="Rejected",
        description="Rejected leave",
        submit=True,
    )
    lap_cancelled = _create_leave(
        emp1,
        from_date="2026-06-17",
        to_date="2026-06-17",
        status="Approved",
        description="Cancelled leave",
        submit=True,
        cancel=True,
    )

    fallback_event = _as_str(
        admin_client.create_doc(
            "Event",
            {
                "subject": f"Fallback Away {token}",
                "starts_on": "2026-06-20 09:00:00",
                "event_type": "Public",
            },
        )["name"]
    )
    cleanup.track_doc("Event", fallback_event)

    activity_type = _as_str(
        admin_client.create_doc("Activity Type", {"activity_type": f"CalPub Activity {token}"})["name"]
    )
    cleanup.track_doc("Activity Type", activity_type)
    seeded_timesheet = _as_str(
        admin_client.create_doc(
            "Timesheet",
            {
                "company": company,
                "employee": emp1,
                "currency": company_currency,
                "time_logs": [
                    {
                        "activity_type": activity_type,
                        "from_time": "2026-06-03 08:00:00",
                        "hours": 2.0,
                        "is_billable": 0,
                    }
                ],
            },
        )["name"]
    )
    cleanup.track_doc("Timesheet", seeded_timesheet)

    pub_client = cleanup.track_client(admin_client.new_anonymous_session())
    endpoint = "/api/method/site_blueprint.calendar_source.list_approved_absences"

    # Positive paginated keyset read through real Frappe HTTP routing & auth_hooks.
    all_items: list[JsonObject] = []
    after_name: str | None = None
    expected_gen: str | None = None
    pages_seen = 0
    for _ in range(50):
        params: dict[str, str] = {"company": company, "page_size": "2"}
        if after_name is not None:
            params["after_name"] = after_name
        if expected_gen is not None:
            params["expected_generation"] = expected_gen
        resp = pub_client.request("GET", endpoint, params=params, headers=pub_headers)
        assert resp.status_code == 200, f"expected 200 from pinned Frappe projection endpoint: {resp.text[:300]}"
        page = resp.json()["message"]
        assert page["contract_version"] == "1"
        assert page["site_fqdn"] == site_fqdn
        assert page["company"] == company
        assert page["authenticated_user"] == pub_email
        assert page["display_name_field"] == "first_name"
        if expected_gen is None:
            expected_gen = _as_str(page["generation"])
            assert len(expected_gen) == 64
        else:
            assert page["generation"] == expected_gen
        pages_seen += 1
        all_items.extend(_as_dict_list(page.get("items")))
        if not page.get("has_more"):
            break
        after_name = _as_str(page.get("next_cursor"))
        assert after_name
    assert pages_seen >= 2

    by_source = {_as_str(item.get("source_name")): item for item in all_items}
    assert {lap_app_1, lap_app_2, lap_app_3}.issubset(by_source.keys())
    for excluded_name in (lap_open, lap_rejected, lap_cancelled, lap_other_company):
        assert excluded_name not in by_source
    # Prove every single returned leave belongs strictly to the bound accounting company.
    for returned_source in by_source:
        leave_doc = admin_client.get_doc("Leave Application", returned_source)
        assert _as_str(leave_doc.get("company")) == company
    assert by_source[lap_app_1] == {
        "source_name": lap_app_1,
        "employee_id": emp1,
        "display_name": f"Robin{token}",
        "from_date": "2026-06-01",
        "to_date": "2026-06-02",
        "half_day": False,
        "half_day_date": None,
    }
    assert by_source[lap_app_2] == {
        "source_name": lap_app_2,
        "employee_id": emp2,
        "display_name": f"Sora{token}",
        "from_date": "2026-06-10",
        "to_date": "2026-06-10",
        "half_day": True,
        "half_day_date": "2026-06-10",
    }
    raw_payload = json.dumps(all_items)
    for forbidden in (
        f"Private surgery {token}",
        f"Private clinic {token}",
        f"PrivateMedical-{token}",
        "SecretSurname",
        f"robin-{token}@private.invalid",
        f"Fallback Away {token}",
        f"ForeignEmp{token}",
        f"Foreign company leave {token}",
    ):
        assert forbidden not in raw_payload

    # Negative probes against real Frappe routes, params, cmd overrides, other company, MCP, writes, and Desk User.
    assert pub_client.request("GET", "/api/resource/Leave%20Application", headers=pub_headers).status_code == 403
    assert pub_client.request("GET", "/api/resource/Employee", headers=pub_headers).status_code == 403
    assert pub_client.request("GET", "/api/resource/Event", headers=pub_headers).status_code == 403
    assert pub_client.request("GET", "/api/resource/Timesheet", headers=pub_headers).status_code == 403
    assert (
        pub_client.request(
            "GET", endpoint, params={"company": company, "fields": '["description"]'}, headers=pub_headers
        ).status_code
        == 403
    )
    assert (
        pub_client.request("GET", endpoint, params={"cmd": "frappe.client.get_list"}, headers=pub_headers).status_code
        == 403
    )
    assert (
        pub_client.request(
            "GET",
            endpoint,
            params={"company": company},
            json_body={"cmd": "frappe.client.get_list"},
            headers=pub_headers,
        ).status_code
        == 403
    )
    assert (
        pub_client.request("GET", endpoint, params={"company": other_company}, headers=pub_headers).status_code == 403
    )
    assert (
        pub_client.request(
            "POST", "/api/v2/mcp", json_body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=pub_headers
        ).status_code
        == 403
    )
    assert (
        pub_client.request(
            "POST", "/api/resource/Event", json_body={"subject": "denied"}, headers=pub_headers
        ).status_code
        == 403
    )
    assert pub_client.request("GET", endpoint, params={"company": company}, headers=over_headers).status_code == 403


def _read_calendar_source(
    client: FrappeSandboxClient, headers: dict[str, str], *, company: str, source: str
) -> tuple[JsonObject, list[JsonObject]]:
    """Read every page of one granted source; return the last page's header and all entries."""
    params = {"company": company, "source": source, "page_size": "1"}
    entries: list[JsonObject] = []
    for _ in range(50):
        resp = client.request(
            "GET", "/api/method/site_blueprint.calendar_entries.list_calendar_entries", params=params, headers=headers
        )
        assert resp.status_code == 200, f"source {source} refused: {resp.text[:400]}"
        page = resp.json()["message"]
        entries.extend(_as_dict_list(page.pop("items")))
        if not page["has_more"]:
            return page, entries
        params |= {"after_name": page["next_cursor"], "expected_generation": page["generation"]}
    raise AssertionError(f"source {source} never reached its last page")


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP12")
def test_calendar_publisher_identity_reads_only_the_business_records_its_company_granted(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP12: The identity reads exactly the granted records of its own company and nothing else."""
    foreign_company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()
    _ensure_site_blueprint(admin_client)
    # The bound company starts empty, so a source must return exactly what this test granted.
    company = _create_second_company(
        admin_client,
        cleanup,
        first_company=foreign_company,
        name=f"Granted Co {token}",
        abbr=f"G{token[:4].upper()}",
    )
    currency = _as_str(admin_client.get_doc("Company", company).get("default_currency"))

    records = CleanupTracker(admin_client)

    def _delete_records() -> None:
        # Deleting a voucher removes its ledger rows only while this setting is on.
        settings = admin_client.get_doc("Accounts Settings", "Accounts Settings")
        prior = _as_int(settings.get("delete_linked_ledger_entries"))
        admin_client.update_doc("Accounts Settings", "Accounts Settings", {"delete_linked_ledger_entries": 1})
        try:
            records.cleanup()
        finally:
            admin_client.update_doc("Accounts Settings", "Accounts Settings", {"delete_linked_ledger_entries": prior})

    cleanup.track_restore(_delete_records)

    def _make(doctype: str, payload: JsonObject, *, submit: bool = False) -> str:
        name = _as_str(admin_client.create_doc(doctype, payload)["name"])
        records.track_doc(doctype, name)
        if submit:
            resp = admin_client.submit_doc_response(doctype, name)
            assert resp.status_code == 200, f"submitting {doctype} failed: {resp.text[:600]}"
        return name

    def _child_names(doctype: str, name: str, table: str) -> list[str]:
        return [_as_str(row["name"]) for row in _as_dict_list(admin_client.get_doc(doctype, name)[table])]

    today = date.today()

    def _in(days: int) -> str:
        return (today + timedelta(days=days)).isoformat()

    # Masters both companies share.
    customer = _make("Customer", {"customer_name": f"Customer {token}", "customer_type": "Company"})
    supplier = _make("Supplier", {"supplier_name": f"Supplier {token}", "supplier_type": "Company"})
    item = _make(
        "Item",
        {
            "item_code": f"CAL-{token}",
            "item_name": f"Service {token}",
            "item_group": _first_doc_name(admin_client, "Item Group", filters={"is_group": 0}),
            "stock_uom": _first_doc_name(admin_client, "UOM"),
            "is_stock_item": 0,
        },
    )
    shared_type = _make("Project Type", {"project_type": f"Shared {token}"})
    internal_type = _make("Project Type", {"project_type": f"Internal {token}"})
    field_task = _make("Task Type", {"__newname": f"Field {token}"})
    office_task = _make("Task Type", {"__newname": f"Office {token}"})

    def _holiday_list(label: str, holidays: list[JsonObject]) -> str:
        return _make(
            "Holiday List",
            {
                "holiday_list_name": f"{label} {token}",
                "from_date": _in(-1),
                "to_date": _in(90),
                "holidays": list(holidays),
            },
        )

    closures = _holiday_list(
        "Closures",
        [
            {"holiday_date": _in(20), "description": "Yearly closure"},
            {"holiday_date": _in(21), "description": "Holiday the company works"},
        ],
    )
    _holiday_list("Unselected", [{"holiday_date": _in(22), "description": "Unselected list"}])

    # Work: one granted project with its task and to-do, beside unselected, foreign and personnel ones.
    def _project(label: str, project_type: str, owner: str = company) -> str:
        return _make(
            "Project",
            {
                "project_name": f"{label} {token}",
                "company": owner,
                "project_type": project_type,
                "customer": customer,
                "expected_start_date": _in(5),
                "expected_end_date": _in(40),
            },
        )

    def _task(label: str, task_type: str, project: str, owner: str = company) -> str:
        return _make(
            "Task",
            {
                "subject": f"{label} {token}",
                "type": task_type,
                "project": project,
                "company": owner,
                "exp_start_date": f"{_in(6)} 09:00:00",
                "exp_end_date": f"{_in(6)} 16:30:00",
            },
        )

    project = _project("Shared project", shared_type)
    internal_project = _project("Internal project", internal_type)
    foreign_project = _project("Foreign project", shared_type, foreign_company)
    task = _task("Survey", field_task, project)
    _task("Office work", office_task, internal_project)
    _task("Foreign work", field_task, foreign_project, foreign_company)

    assignee = f"cal-assignee-{token}@sandbox.test"
    _create_token_user(
        admin_client,
        cleanup,
        email=assignee,
        first_name=f"Robin{token}",
        user_type="System User",
        roles=("Employee",),
    )
    employee = _make(
        "Employee",
        {
            "first_name": f"Robin{token}",
            "last_name": "PrivateSurname",
            "gender": _first_doc_name(admin_client, "Gender"),
            "date_of_birth": "1990-05-10",
            "date_of_joining": "2026-01-10",
            "company": company,
            "status": "Active",
            "user_id": assignee,
            "create_user_permission": 0,
        },
    )
    _make(
        "Holiday List Assignment",
        {"applicable_for": "Employee", "assigned_to": employee, "holiday_list": closures, "from_date": _in(0)},
        submit=True,
    )
    separation = _make(
        "Employee Separation",
        {
            "employee": employee,
            "company": company,
            "boarding_begins_on": _in(5),
            "activities": [{"activity_name": "Return keys", "begin_on": 1, "duration": 1}],
        },
        submit=True,
    )
    # HRMS named this project and task after the person. Selected types leave only that origin to exclude them.
    personnel_project = _as_str(admin_client.get_doc("Employee Separation", separation).get("project"))
    personnel_task = _first_doc_name(admin_client, "Task", filters={"project": personnel_project})
    admin_client.update_doc(
        "Project",
        personnel_project,
        {"project_type": shared_type, "expected_start_date": _in(5), "expected_end_date": _in(40)},
    )
    admin_client.update_doc("Task", personnel_task, {"type": field_task})

    def _todo(reference_type: str, reference_name: str) -> str:
        return _make(
            "ToDo",
            {
                "description": f"Private instruction {token}",
                "allocated_to": assignee,
                "date": _in(8),
                "reference_type": reference_type,
                "reference_name": reference_name,
            },
        )

    todo = _todo("Task", task)
    _todo("Task", personnel_task)
    _todo("Project", foreign_project)
    _todo("Customer", customer)

    def _event(label: str, category: str, reference: tuple[str, str] | None) -> str:
        payload: JsonObject = {
            "subject": f"{label} {token}",
            "description": f"Private agenda {token}",
            "event_type": "Public",
            "event_category": category,
            "starts_on": f"{_in(9)} 13:00:00",
            "ends_on": f"{_in(9)} 14:00:00",
        }
        if reference is not None:
            payload["event_participants"] = [{"reference_doctype": reference[0], "reference_docname": reference[1]}]
        return _make("Event", payload)

    appointment = _event("Site meeting", "Meeting", ("Project", project))
    _event("Foreign meeting", "Meeting", ("Project", foreign_project))
    _event("Unlinked meeting", "Meeting", None)
    _event("Personnel meeting", "Meeting", ("Project", personnel_project))
    _event("Robin away", "Other", None)
    _event("Robin away with staff link", "Meeting", ("Employee", employee))

    def _maintenance_schedule(owner: str) -> str:
        return _make(
            "Maintenance Schedule",
            {
                "company": owner,
                "customer": customer,
                "customer_name": f"Customer {token}",
                "transaction_date": _in(0),
                "items": [{"item_code": item, "start_date": _in(1), "end_date": _in(31), "no_of_visits": 2}],
            },
            submit=True,
        )

    maintenance = _maintenance_schedule(company)
    _maintenance_schedule(foreign_company)

    def _purchase_order(owner: str) -> str:
        return _make(
            "Purchase Order",
            {
                "company": owner,
                "supplier": supplier,
                "transaction_date": _in(0),
                "schedule_date": _in(10),
                "items": [
                    {
                        "item_code": item,
                        "qty": 1,
                        "rate": 10,
                        "schedule_date": _in(10),
                        "expected_delivery_date": _in(12),
                    },
                    {"item_code": item, "qty": 1, "rate": 10, "schedule_date": _in(10)},
                ],
            },
            submit=True,
        )

    order = _purchase_order(company)
    _purchase_order(foreign_company)

    def _sales_invoice(owner: str) -> str:
        return _make(
            "Sales Invoice",
            {
                "company": owner,
                "customer": customer,
                "items": [{"item_code": item, "qty": 1, "rate": 100}],
                "payment_schedule": [
                    {"due_date": _in(14), "invoice_portion": 30},
                    {"due_date": _in(28), "invoice_portion": 70},
                ],
            },
            submit=True,
        )

    receivable = _sales_invoice(company)
    _sales_invoice(foreign_company)
    # A payment that names no payment term settles the first instalment only through the invoice balance.
    company_doc = admin_client.get_doc("Company", company)
    _make(
        "Payment Entry",
        {
            "payment_type": "Receive",
            "company": company,
            "party_type": "Customer",
            "party": customer,
            "paid_from": _as_str(company_doc["default_receivable_account"]),
            "paid_to": _as_str(company_doc["default_cash_account"]),
            "paid_amount": 30,
            "received_amount": 30,
            "reference_no": f"PAY-{token}",
            "reference_date": _in(0),
            "references": [
                {"reference_doctype": "Sales Invoice", "reference_name": receivable, "allocated_amount": 30}
            ],
        },
        submit=True,
    )

    def _purchase_invoice(owner: str) -> str:
        return _make(
            "Purchase Invoice",
            {
                "company": owner,
                "supplier": supplier,
                "due_date": _in(15),
                "items": [{"item_code": item, "qty": 1, "rate": 250}],
            },
            submit=True,
        )

    payable = _purchase_invoice(company)
    held = admin_client.call_method(
        "run_doc_method",
        json_body={
            "dt": "Purchase Invoice",
            "dn": payable,
            "method": "block_invoice",
            "args": {"release_date": _in(11), "hold_comment": f"Private dispute {token}"},
        },
    )
    assert held.status_code == 200, held.text[:400]
    _purchase_invoice(foreign_company)

    readers = ["planning@sandbox.test"]

    def _grant(kind: str, details: list[str], select: JsonObject, *, links: bool = False) -> JsonObject:
        return {
            "kind": kind,
            "reader_groups": list(readers),
            "select": select,
            "details": list(details),
            "links": links,
        }

    grants: JsonObject = {
        "closures": _grant(
            "company_closure", ["title"], {"holiday_lists": [closures], "closed_on": [_in(20)]}, links=True
        ),
        "projects": _grant("project_timeline", ["title", "party"], {"project_types": [shared_type]}, links=True),
        "tasks": _grant(
            "task", ["title", "project"], {"task_types": [field_task], "parts": ["work", "deadline"]}, links=True
        ),
        "todos": _grant("todo_assignment", ["assignee"], {"reference_doctypes": ["Task", "Project"]}),
        "events": _grant("event_appointment", ["title"], {"event_categories": ["Meeting"], "unlinked": "exclude"}),
        "visits": _grant("maintenance_visit", ["party", "item"], {}),
        "deliveries": _grant("expected_delivery", ["party", "reference"], {"unconfirmed": "required_by"}),
        "receivables": _grant("receivable", ["party", "reference", "amount"], {}, links=True),
        "payables": _grant("payable", ["amount"], {}),
    }
    publisher = f"cal-entries-{token}@sandbox.test"
    site_fqdn = admin_client.config.site.lower()
    _bind_calendar_publishers(
        admin_client,
        cleanup,
        {
            publisher: {
                "company": company,
                "site_fqdn": site_fqdn,
                "display_name_field": "first_name",
                "sources": grants,
            }
        },
    )
    headers = _create_token_user(
        admin_client,
        cleanup,
        email=publisher,
        first_name=f"CalEntries{token}",
        user_type="Website User",
        roles=("Calendar Publisher Read",),
    )
    client = cleanup.track_client(admin_client.new_anonymous_session())

    def _entry(
        key: str,
        start: str,
        end: str | None = None,
        *,
        details: JsonObject,
        segment: str | None = None,
        link_path: str | None = None,
    ) -> JsonObject:
        return {
            "entry_key": key,
            "segment": segment,
            "timed": "T" in start,
            "start": start,
            "end": end or start,
            "details": details,
            "link_path": link_path,
        }

    task_details: JsonObject = {"title": f"Survey {token}", "project": f"Shared project {token}"}
    task_link = f"/desk/task/{task}"
    first_visit, second_visit = _child_names("Maintenance Schedule", maintenance, "schedules")
    confirmed_row, unconfirmed_row = _child_names("Purchase Order", order, "items")
    _, second_instalment = _child_names("Sales Invoice", receivable, "payment_schedule")
    (payable_instalment,) = _child_names("Purchase Invoice", payable, "payment_schedule")
    visit_details: JsonObject = {"party": f"Customer {token}", "item": f"Service {token}"}
    order_details: JsonObject = {"party": f"Supplier {token}", "reference": order}
    expected: dict[str, list[JsonObject]] = {
        "closures": [
            _entry(
                _in(20),
                _in(20),
                details={"title": "Yearly closure"},
                link_path=f"/desk/holiday-list/{closures.replace(' ', '%20')}",
            )
        ],
        "projects": [
            _entry(
                project,
                _in(5),
                _in(40),
                details={"title": f"Shared project {token}", "party": f"Customer {token}"},
                link_path=f"/desk/project/{project}",
            )
        ],
        "tasks": [
            _entry(f"{task}:deadline", _in(6), details=task_details, segment="deadline", link_path=task_link),
            _entry(
                f"{task}:work",
                f"{_in(6)}T09:00:00",
                f"{_in(6)}T16:30:00",
                details=task_details,
                link_path=task_link,
            ),
        ],
        "todos": [_entry(todo, _in(8), details={"assignee": f"Robin{token}"})],
        "events": [
            _entry(
                appointment,
                f"{_in(9)}T13:00:00",
                f"{_in(9)}T14:00:00",
                details={"title": f"Site meeting {token}"},
            )
        ],
        "visits": [
            _entry(first_visit, _in(16), details=visit_details),
            _entry(second_visit, _in(31), details=visit_details),
        ],
        "deliveries": [
            _entry(confirmed_row, _in(12), details=order_details),
            _entry(unconfirmed_row, _in(10), details=order_details, segment="required_by"),
        ],
        "receivables": [
            _entry(
                second_instalment,
                _in(28),
                details={"party": f"Customer {token}", "reference": receivable, "amount": f"70.00 {currency}"},
                link_path=f"/desk/sales-invoice/{receivable}",
            )
        ],
        "payables": [_entry(payable_instalment, _in(15), details={"amount": f"250.00 {currency}"}, segment="on_hold")],
    }
    time_zone = _as_str(admin_client.get_doc("System Settings", "System Settings").get("time_zone"))
    for source, entries in expected.items():
        header, returned = _read_calendar_source(client, headers, company=company, source=source)
        assert returned == sorted(entries, key=lambda entry: _as_str(entry["entry_key"])), source
        assert (header["site_fqdn"], header["company"], header["authenticated_user"]) == (site_fqdn, company, publisher)
        assert (header["source"], header["reader_groups"], header["time_zone"]) == (source, readers, time_zone)

    endpoint = "/api/method/site_blueprint.calendar_entries.list_calendar_entries"

    def _status(method: str, path: str, params: dict[str, str] | None = None) -> int:
        return client.request(method, path, params=params, headers=headers).status_code

    assert _status("GET", endpoint, {"company": company, "source": "payroll"}) == 403
    assert _status("GET", endpoint, {"company": company}) == 403
    assert _status("GET", endpoint, {"company": foreign_company, "source": "projects"}) == 403
    assert _status("POST", endpoint, {"company": company, "source": "projects"}) == 403
    for doctype in (
        "Holiday List",
        "Project",
        "Task",
        "ToDo",
        "Event",
        "Maintenance Schedule",
        "Purchase Order",
        "Sales Invoice",
        "Purchase Invoice",
    ):
        assert _status("GET", f"/api/resource/{doctype}") == 403, doctype

    # The company withdraws one grant; the other sources stay readable.
    site_cfg = admin_client.read_site_config()
    bindings = site_cfg["calendar_publisher_bindings"]
    assert isinstance(bindings, dict)
    del bindings[publisher]["sources"]["receivables"]
    admin_client.write_site_config_and_reload(site_cfg)
    assert _status("GET", endpoint, {"company": company, "source": "receivables"}) == 403
    assert _status("GET", endpoint, {"company": company, "source": "payables"}) == 200


# Reads what Frappe itself grants the login, so a grant that a newer release brings shows up here
# whichever way it arrives: a new record type, a new role row, or a new field on a shared record.
_REACH_SCRIPT = """
import json
from frappe.model import no_value_fields
from frappe.permissions import get_role_permissions

frappe.set_user(sys.argv[2])
actions, fields = {}, {}
for doctype in frappe.get_all("DocType", filters={"istable": 0}, pluck="name", order_by="name"):
    meta = frappe.get_meta(doctype)
    # Asked as the owner, because Frappe otherwise leaves out what a person may do with their own records only.
    rights = dict(get_role_permissions(meta, is_owner=True))
    own = rights.pop("if_owner")
    rights.pop("has_if_owner_enabled")
    granted = [
        f"{right} (own)" if own.get(right) else right
        for right, given in sorted(rights.items())
        if given or own.get(right)
    ]
    if not granted:
        continue
    actions[doctype] = ", ".join(granted)
    if not (rights.get("read") or own.get("read")):
        continue
    readable = meta.get_permlevel_access("read")
    shown = [df for df in meta.fields if (df.permlevel or 0) in readable]
    fields[doctype] = sorted(df.fieldname for df in shown if df.fieldtype not in no_value_fields)
    for table in shown:
        if table.fieldtype in ("Table", "Table MultiSelect"):
            child = frappe.get_meta(table.options)
            levels = child.get_permlevel_access("read", parenttype=doctype)
            fields[f"{doctype}.{table.fieldname}"] = sorted(
                df.fieldname
                for df in child.fields
                if (df.permlevel or 0) in levels and df.fieldtype not in no_value_fields
            )
print(json.dumps({"actions": actions, "fields": fields}))
"""


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP13")
def test_worker_reaches_only_what_was_accepted_for_the_installed_release(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    snapshot: SnapshotAssertion,
) -> None:
    """UC-APP13: A newer ERPNext release does not widen what a Worker reaches."""
    company, _ = _ensure_sandbox_company(admin_client)
    _, worker_email, _ = _create_worker_via_company_admin(
        admin_client, admin_client, cleanup, company=company, prefix="w13", password=f"W13Pw!{_uid()}"
    )
    reach = json.loads(admin_client.run_site_python(_REACH_SCRIPT, worker_email))
    # The snapshot report stops a hundred lines after the first difference; a review needs all of them.
    print(json.dumps(reach, indent=1))
    assert reach == snapshot


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-APP15")
def test_planned_crew_and_work_site_are_shared_on_the_site_and_leave_it_only_as_permitted(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    """UC-APP15: A company admin plans who works where; a calendar gets names and town only by grant."""
    company, _ = _ensure_sandbox_company(admin_client)
    token = _uid()
    _, planner = _create_sandbox_user(
        admin_client, cleanup, prefix="planner", password=f"PlanPw!{token}", role_profile="Company Admin"
    )
    crew_logins: list[str] = []
    crew: list[str] = []
    for prefix in ("ada", "bas"):
        employee, login, worker = _create_worker_via_company_admin(
            admin_client, planner, cleanup, company=company, prefix=prefix, password=f"CrewPw!{token}"
        )
        planner.update_doc("Employee", employee, {"last_name": f"Surname{token}", "cell_number": "555-0100"})
        crew.append(employee)
        crew_logins.append(login)
    names = sorted(_as_str(planner.get_doc("Employee", employee)["first_name"]) for employee in crew)

    task_type = _as_str(admin_client.create_doc("Task Type", {"__newname": f"Site work {token}"})["name"])
    cleanup.track_doc("Task Type", task_type)
    address = planner.create_doc(
        "Address",
        {
            "address_title": f"Quay {token}",
            "address_type": "Other",
            "address_line1": f"Private Street {token}",
            "city": f"Delft {token}",
            "country": "Netherlands",
            "phone": "555-0199",
        },
    )
    work_site = _as_str(address["name"])
    cleanup.track_doc("Address", work_site)
    day = (date.today() + timedelta(days=6)).isoformat()
    task = _as_str(
        planner.create_doc(
            "Task",
            {
                "subject": f"Mount panels {token}",
                "type": task_type,
                "company": company,
                "exp_start_date": f"{day} 08:00:00",
                "exp_end_date": f"{day} 17:00:00",
            },
        )["name"]
    )
    cleanup.track_doc("Task", task)

    planner.update_doc("Task", task, {"work_site": work_site, "crew": [{"employee": employee} for employee in crew]})
    seen = worker.get_doc("Task", task)
    assert seen["work_site"] == work_site
    assert [row["employee"] for row in _as_dict_list(seen["crew"])] == crew
    assert worker.update_doc_response("Task", task, {"crew": []}).status_code == 403
    assert worker.update_doc_response("Task", task, {"work_site": None}).status_code == 403

    def _grant(details: list[str]) -> JsonObject:
        return {
            "kind": "task",
            "reader_groups": ["planning@sandbox.test"],
            "select": {"task_types": [task_type], "parts": ["work", "deadline"]},
            "details": list(details),
        }

    publisher = f"cal-crew-{token}@sandbox.test"
    _bind_calendar_publishers(
        admin_client,
        cleanup,
        {
            publisher: {
                "company": company,
                "site_fqdn": admin_client.config.site.lower(),
                "display_name_field": "first_name",
                "absences": False,
                "sources": {"attendance": _grant(["crew", "work_site"]), "bare": _grant([])},
            }
        },
    )
    headers = _create_token_user(
        admin_client,
        cleanup,
        email=publisher,
        first_name=f"CalCrew{token}",
        user_type="Website User",
        roles=("Calendar Publisher Read",),
    )
    client = cleanup.track_client(admin_client.new_anonymous_session())
    deadline: JsonObject = {
        "entry_key": f"{task}:deadline",
        "segment": "deadline",
        "timed": False,
        "start": day,
        "end": day,
        "details": {},
        "link_path": None,
    }
    work: JsonObject = {
        "entry_key": f"{task}:work",
        "segment": None,
        "timed": True,
        "start": f"{day}T08:00:00",
        "end": f"{day}T17:00:00",
        "details": {},
        "link_path": None,
    }
    header, attendance = _read_calendar_source(client, headers, company=company, source="attendance")
    assert attendance == [deadline, {**work, "details": {"crew": ", ".join(names), "work_site": f"Delft {token}"}}]
    _, bare = _read_calendar_source(client, headers, company=company, source="bare")
    assert bare == [deadline, work]
    answers = json.dumps([header, attendance, bare])
    for private in (f"Private Street {token}", f"Quay {token}", "555-01", f"Surname{token}", *crew_logins, *crew):
        assert private not in answers
    for doctype in ("Address", "Employee", "Task"):
        assert client.request("GET", f"/api/resource/{doctype}", headers=headers).status_code == 403, doctype
