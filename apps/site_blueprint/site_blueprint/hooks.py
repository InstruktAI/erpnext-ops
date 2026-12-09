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
        "dt": "Role Profile",
        "filters": [["name", "in", ["Company Admin", "Worker"]]],
    }
]

override_doctype_class: dict[str, str] = {
    "Role Profile": "site_blueprint.role_profile.BlueprintRoleProfile",
}

override_whitelisted_methods: dict[str, str] = {
    "erpnext.stock.doctype.material_request.material_request.update_status": (
        "site_blueprint.material_request_hooks.update_status"
    ),
}

doc_events: dict[str, dict[str, str]] = {
    "User": {
        "before_validate": "site_blueprint.user_hooks.assign_worker_profile_for_employee",
    }
}
