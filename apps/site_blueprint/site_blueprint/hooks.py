"""Frappe application metadata, fixture sync, and document lifecycle hooks for site_blueprint."""

app_name = "site_blueprint"
app_title = "Site Blueprint"
app_publisher = "InstruktAI"
app_description = (
    "Uniform Company Admin and Worker access profiles, field visibility rules, and login-rename protection"
)
app_email = "ops@instrukt.ai"
app_license = "GPL-3.0-or-later"

required_apps: list[str] = ["erpnext", "hrms"]

fixtures: list[dict[str, object]] = [
    {
        "dt": "Role",
        "filters": [["name", "=", "Calendar Publisher Read"]],
    },
    {
        "dt": "Role Profile",
        "filters": [["name", "in", ["Company Admin", "Worker"]]],
    },
]

welcome_email = "site_blueprint.welcome_email.subject"
after_install = "site_blueprint.welcome_email.set_password_link_lifetime"
after_migrate = "site_blueprint.welcome_email.set_password_link_lifetime"

override_doctype_class: dict[str, str] = {
    "Role Profile": "site_blueprint.role_profile.BlueprintRoleProfile",
}

override_whitelisted_methods: dict[str, str] = {
    "erpnext.stock.doctype.material_request.material_request.update_status": (
        "site_blueprint.material_request_hooks.update_status"
    ),
    "erpnext.stock.doctype.material_request.test_material_request.update_status": (
        "site_blueprint.material_request_hooks.update_status"
    ),
    "erpnext.stock.get_item_details.get_item_details": ("site_blueprint.material_request_hooks.get_item_details"),
    "erpnext.stock.doctype.packed_item.packed_item.get_item_details": (
        "site_blueprint.material_request_hooks.get_item_details"
    ),
    "erpnext.accounts.doctype.pricing_rule.test_pricing_rule.get_item_details": (
        "site_blueprint.material_request_hooks.get_item_details"
    ),
    "erpnext.stock.doctype.batch.test_batch.get_item_details": (
        "site_blueprint.material_request_hooks.get_item_details"
    ),
    "erpnext.stock.doctype.item.test_item.get_item_details": ("site_blueprint.material_request_hooks.get_item_details"),
    "erpnext.stock.tests.test_get_item_details.get_item_details": (
        "site_blueprint.material_request_hooks.get_item_details"
    ),
    "erpnext.stock.get_item_details.apply_price_list": ("site_blueprint.material_request_hooks.apply_price_list"),
    "erpnext.accounts.doctype.pricing_rule.test_pricing_rule.apply_price_list": (
        "site_blueprint.material_request_hooks.apply_price_list"
    ),
    "erpnext.stock.get_item_details.get_batch_based_item_price": (
        "site_blueprint.material_request_hooks.get_batch_based_item_price"
    ),
    "erpnext.stock.get_item_details.get_blanket_order_details": (
        "site_blueprint.material_request_hooks.get_blanket_order_details"
    ),
    "erpnext.manufacturing.doctype.blanket_order.test_blanket_order.get_blanket_order_details": (
        "site_blueprint.material_request_hooks.get_blanket_order_details"
    ),
    "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule": (
        "site_blueprint.material_request_hooks.apply_pricing_rule"
    ),
    "erpnext.accounts.doctype.coupon_code.test_coupon_code.apply_pricing_rule": (
        "site_blueprint.material_request_hooks.apply_pricing_rule"
    ),
    "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rule_for_item": (
        "site_blueprint.material_request_hooks.remove_pricing_rule_for_item"
    ),
    "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rules": (
        "site_blueprint.material_request_hooks.remove_pricing_rules"
    ),
    "erpnext.stock.doctype.material_request.material_request.make_stock_entry": (
        "site_blueprint.material_request_hooks.make_stock_entry"
    ),
    "erpnext.stock.doctype.material_request.test_material_request.make_stock_entry": (
        "site_blueprint.material_request_hooks.make_stock_entry"
    ),
    "erpnext.stock.doctype.material_request.material_request.make_in_transit_stock_entry": (
        "site_blueprint.material_request_hooks.make_in_transit_stock_entry"
    ),
    "erpnext.stock.doctype.material_request.test_material_request.make_in_transit_stock_entry": (
        "site_blueprint.material_request_hooks.make_in_transit_stock_entry"
    ),
    "erpnext.stock.doctype.stock_entry.test_stock_entry.make_in_transit_stock_entry": (
        "site_blueprint.material_request_hooks.make_in_transit_stock_entry"
    ),
    "erpnext.stock.get_item_details.get_valuation_rate": ("site_blueprint.stock_valuation_hooks.get_valuation_rate"),
    "erpnext.stock.tests.test_get_item_details.get_valuation_rate": (
        "site_blueprint.stock_valuation_hooks.get_valuation_rate"
    ),
    "erpnext.stock.utils.get_incoming_rate": ("site_blueprint.stock_valuation_hooks.get_incoming_rate"),
    "erpnext.stock.doctype.stock_entry.stock_entry.get_warehouse_details": (
        "site_blueprint.stock_valuation_hooks.get_warehouse_details"
    ),
    "erpnext.stock.utils.get_stock_balance": ("site_blueprint.stock_valuation_hooks.get_stock_balance"),
    "erpnext.accounts.doctype.sales_invoice.test_sales_invoice.get_stock_balance": (
        "site_blueprint.stock_valuation_hooks.get_stock_balance"
    ),
    "erpnext.stock.doctype.stock_ledger_entry.test_stock_ledger_entry.get_stock_balance": (
        "site_blueprint.stock_valuation_hooks.get_stock_balance"
    ),
    "erpnext.stock.doctype.stock_reconciliation.test_stock_reconciliation.get_stock_balance": (
        "site_blueprint.stock_valuation_hooks.get_stock_balance"
    ),
    "erpnext.stock.doctype.stock_reservation_entry.test_stock_reservation_entry.get_stock_balance": (
        "site_blueprint.stock_valuation_hooks.get_stock_balance"
    ),
    "erpnext.stock.tests.test_utils.get_stock_balance": ("site_blueprint.stock_valuation_hooks.get_stock_balance"),
    "erpnext.stock.doctype.quick_stock_balance.quick_stock_balance.get_stock_item_details": (
        "site_blueprint.stock_valuation_hooks.get_stock_item_details"
    ),
    "erpnext.stock.doctype.quick_stock_balance.test_quick_stock_balance.get_stock_item_details": (
        "site_blueprint.stock_valuation_hooks.get_stock_item_details"
    ),
    "erpnext.stock.dashboard_chart_source.stock_value_by_item_group.stock_value_by_item_group.get": (
        "site_blueprint.stock_valuation_hooks.get_stock_value_by_item_group"
    ),
    "erpnext.stock.dashboard_chart_source.stock_value_by_item_group.test_stock_value_by_item_group.get": (
        "site_blueprint.stock_valuation_hooks.get_stock_value_by_item_group"
    ),
    "erpnext.stock.doctype.item.item.get_item_details": ("site_blueprint.stock_valuation_hooks.get_item_details"),
    "erpnext.accounts.party.get_party_details": ("site_blueprint.stock_valuation_hooks.get_party_details"),
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_party_details": (
        "site_blueprint.stock_valuation_hooks.get_party_details"
    ),
    "erpnext.stock.doctype.company_restriction.test_company_restriction.get_party_details": (
        "site_blueprint.stock_valuation_hooks.get_party_details"
    ),
    "erpnext.accounts.test_party.get_party_details": ("site_blueprint.stock_valuation_hooks.get_party_details"),
    "erpnext.accounts.doctype.sales_taxes_and_charges_template.test_sales_taxes_and_charges_template.get_party_details": (
        "site_blueprint.stock_valuation_hooks.get_party_details"
    ),
    "erpnext.accounts.party.get_payment_terms_template": (
        "site_blueprint.stock_valuation_hooks.get_payment_terms_template"
    ),
    "erpnext.accounts.party.get_address_tax_category": (
        "site_blueprint.stock_valuation_hooks.get_address_tax_category"
    ),
    "erpnext.accounts.test_party.get_address_tax_category": (
        "site_blueprint.stock_valuation_hooks.get_address_tax_category"
    ),
    "erpnext.accounts.doctype.loyalty_program.loyalty_program.get_loyalty_program_details": (
        "site_blueprint.stock_valuation_hooks.get_loyalty_program_details"
    ),
    "erpnext.accounts.doctype.loyalty_program.loyalty_program.get_loyalty_program_details_with_points": (
        "site_blueprint.stock_valuation_hooks.get_loyalty_program_details_with_points"
    ),
    "erpnext.accounts.doctype.loyalty_program.test_loyalty_program.get_loyalty_program_details_with_points": (
        "site_blueprint.stock_valuation_hooks.get_loyalty_program_details_with_points"
    ),
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_loyalty_program_details_with_points": (
        "site_blueprint.stock_valuation_hooks.get_loyalty_program_details_with_points"
    ),
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_loyalty_programs": (
        "site_blueprint.stock_valuation_hooks.get_loyalty_programs"
    ),
    "erpnext.projects.doctype.timesheet.timesheet.get_activity_cost": (
        "site_blueprint.timesheet_contact_hooks.get_activity_cost"
    ),
    "erpnext.projects.doctype.timesheet.test_timesheet.get_activity_cost": (
        "site_blueprint.timesheet_contact_hooks.get_activity_cost"
    ),
    "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_detail_rate": (
        "site_blueprint.timesheet_contact_hooks.get_timesheet_detail_rate"
    ),
    "erpnext.projects.doctype.timesheet.timesheet.get_projectwise_timesheet_data": (
        "site_blueprint.timesheet_contact_hooks.get_projectwise_timesheet_data"
    ),
    "erpnext.projects.doctype.timesheet.test_timesheet.get_projectwise_timesheet_data": (
        "site_blueprint.timesheet_contact_hooks.get_projectwise_timesheet_data"
    ),
    "erpnext.accounts.doctype.sales_invoice.sales_invoice.get_projectwise_timesheet_data": (
        "site_blueprint.timesheet_contact_hooks.get_projectwise_timesheet_data"
    ),
    "erpnext.projects.doctype.timesheet.timesheet.get_timesheet_data": (
        "site_blueprint.timesheet_contact_hooks.get_timesheet_data"
    ),
    "erpnext.setup.doctype.employee.employee.get_contact_details": (
        "site_blueprint.timesheet_contact_hooks.get_contact_details"
    ),
    "frappe.utils.goal.get_monthly_goal_graph_data": "site_blueprint.goal_graph_hooks.get_monthly_goal_graph_data",
    "frappe.tests.test_goal.get_monthly_goal_graph_data": (
        "site_blueprint.goal_graph_hooks.get_monthly_goal_graph_data"
    ),
    "erpnext.projects.doctype.project.costing.project_costing.get_project_costing": (
        "site_blueprint.project_costing_hooks.get_project_costing"
    ),
    "erpnext.projects.doctype.project.costing.test_project_costing.get_project_costing": (
        "site_blueprint.project_costing_hooks.get_project_costing"
    ),
    "erpnext.projects.doctype.project.project.get_cost_center_name": (
        "site_blueprint.project_costing_hooks.get_cost_center_name"
    ),
    "erpnext.projects.doctype.project.test_project.get_cost_center_name": (
        "site_blueprint.project_costing_hooks.get_cost_center_name"
    ),
    "hrms.hr.page.employee_profile.employee_profile.get_profile": ("site_blueprint.employee_profile_hooks.get_profile"),
    "hrms.hr.page.employee_profile.employee_profile.save_details": (
        "site_blueprint.employee_profile_hooks.save_details"
    ),
    "hrms.hr.page.employee_profile.employee_profile.save_sections": (
        "site_blueprint.employee_profile_hooks.save_sections"
    ),
    "hrms.hr.page.employee_profile.employee_profile.upload_document": (
        "site_blueprint.employee_profile_hooks.upload_document"
    ),
    "hrms.hr.page.employee_profile.employee_profile.remove_document": (
        "site_blueprint.employee_profile_hooks.remove_document"
    ),
    "hrms.hr.page.employee_profile.test_employee_profile.get_profile": (
        "site_blueprint.employee_profile_hooks.get_profile"
    ),
    "hrms.hr.page.employee_profile.test_employee_profile.save_details": (
        "site_blueprint.employee_profile_hooks.save_details"
    ),
    "hrms.hr.page.employee_profile.test_employee_profile.save_sections": (
        "site_blueprint.employee_profile_hooks.save_sections"
    ),
    "hrms.hr.page.employee_profile.test_employee_profile.upload_document": (
        "site_blueprint.employee_profile_hooks.upload_document"
    ),
    "hrms.hr.page.employee_profile.test_employee_profile.remove_document": (
        "site_blueprint.employee_profile_hooks.remove_document"
    ),
}

doc_events: dict[str, dict[str, str]] = {
    "Project": {
        "before_insert": "site_blueprint.project_sales_order_hooks.prevent_duplicate_sales_order_header_claim",
    },
    "User": {
        "before_validate": "site_blueprint.user_hooks.assign_worker_profile_for_employee",
    },
    "Timesheet": {
        "before_validate": "site_blueprint.timesheet_hooks.derive_hidden_values",
        "before_update_after_submit": "site_blueprint.timesheet_hooks.keep_submitted_totals",
    },
    "Timesheet Detail": {
        "before_validate": "site_blueprint.timesheet_hooks.derive_hidden_values_of_row",
    },
    "Purchase Invoice": {
        "validate": "site_blueprint.external_invoice_hooks.validate_purchase_invoice",
        "before_cancel": "site_blueprint.external_invoice_hooks.clear_external_invoice_key",
        "before_discard": "site_blueprint.external_invoice_hooks.clear_external_invoice_key_on_discard",
    },
    "Sales Invoice": {
        "validate": "site_blueprint.external_invoice_hooks.validate_sales_invoice",
        "before_cancel": "site_blueprint.external_invoice_hooks.clear_external_invoice_key",
        "before_discard": "site_blueprint.external_invoice_hooks.clear_external_invoice_key_on_discard",
        "before_update_after_submit": "site_blueprint.external_invoice_hooks.validate_sales_invoice_after_submit",
    },
}

auth_hooks: list[str] = [
    "site_blueprint.calendar_source.restrict_calendar_publisher_request",
]
