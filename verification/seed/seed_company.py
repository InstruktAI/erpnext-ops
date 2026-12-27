"""Seed one tenant's company or its administrator over the site's own HTTP interface.

Runs in the driver container. ERPNext's setup wizard can answer success without
having done anything, so every step reads its records back.

Usage: seed_company.py <company|people> <alpha|beta>
"""

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

import requests

READY_DEADLINE_SECONDS = 180
# The integration suite writes documents dated in this year whatever today is.
FIRST_FISCAL_YEAR = 2026


class Tenant(StrEnum):
    ALPHA = "alpha"
    BETA = "beta"


class Step(StrEnum):
    COMPANY = "company"
    PEOPLE = "people"


@dataclass(frozen=True)
class Company:
    """The synthetic answers a tenant gives the setup wizard."""

    name: str
    abbreviation: str
    country: str
    currency: str
    timezone: str


COMPANIES = {
    Tenant.ALPHA: Company("Sandbox Co", "SC", "Netherlands", "EUR", "Europe/Amsterdam"),
    Tenant.BETA: Company("Beta Sandbox Co", "BSC", "United States", "USD", "America/New_York"),
}


class Site:
    """The site's Administrator, over HTTPS."""

    def __init__(self, tenant: Tenant) -> None:
        self._url = os.environ[f"VERIFY_{tenant.upper()}_URL"]
        self._session = requests.Session()

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + READY_DEADLINE_SECONDS
        while True:
            try:
                answer = self._session.get(f"{self._url}/api/method/ping", timeout=10)
                if answer.ok:
                    return
                state = f"HTTP {answer.status_code}"
            except requests.RequestException as error:
                state = type(error).__name__
            if time.monotonic() > deadline:
                raise RuntimeError(f"{self._url} did not answer in {READY_DEADLINE_SECONDS} seconds: {state}")
            time.sleep(1)

    def sign_in(self, password: str) -> None:
        self.call("login", {"usr": "Administrator", "pwd": password})

    def call(self, method: str, arguments: dict[str, object]) -> object:
        answer = self._session.post(f"{self._url}/api/method/{method}", json=arguments, timeout=600)
        if not answer.ok:
            raise RuntimeError(f"{method} answered HTTP {answer.status_code}: {answer.text[-2000:]}")
        message: object = answer.json().get("message")
        return message

    def names(self, doctype: str, filters: dict[str, object] | None = None) -> set[str]:
        listed = self.call(
            "frappe.client.get_list",
            {"doctype": doctype, "filters": json.dumps(filters or {}), "limit_page_length": 0},
        )
        if not isinstance(listed, list):
            raise TypeError(f"listing {doctype} answered {type(listed).__name__}")
        return {str(row["name"]) for row in listed}

    def insert(self, document: dict[str, object]) -> None:
        self.call("frappe.client.insert", {"doc": document})

    def configure(self, settings: str, switches: dict[str, int]) -> None:
        self.call("frappe.client.set_value", {"doctype": settings, "name": settings, "fieldname": switches})
        for switch, wanted in switches.items():
            stored = self.call("frappe.client.get_single_value", {"doctype": settings, "field": switch})
            if stored != wanted:
                raise RuntimeError(f"{settings} kept {switch} at {stored!r}")

    def require(self, doctype: str, names: set[str]) -> None:
        missing = names - self.names(doctype)
        if missing:
            raise RuntimeError(f"seeding left no {doctype} named {sorted(missing)}")


def seed_company(site: Site, tenant: Tenant) -> None:
    """Run the setup wizard, let agents connect, and cover every fiscal year a mission can write in."""
    company = COMPANIES[tenant]
    site.call(
        "frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
        {
            "args": {
                "language": "English",
                "country": company.country,
                "timezone": company.timezone,
                "currency": company.currency,
                "company_name": company.name,
                "company_abbr": company.abbreviation,
                "chart_of_accounts": "Standard",
                "fy_start_date": f"{FIRST_FISCAL_YEAR}-01-01",
                "fy_end_date": f"{FIRST_FISCAL_YEAR}-12-31",
                "setup_demo": 0,
                "enable_telemetry": 0,
            }
        },
    )
    for year in range(FIRST_FISCAL_YEAR + 1, date.today().year + 2):
        site.insert(
            {
                "doctype": "Fiscal Year",
                "year": str(year),
                "year_start_date": f"{year}-01-01",
                "year_end_date": f"{year}-12-31",
            }
        )
    site.configure("System Settings", {"enable_mcp": 1})
    site.configure("OAuth Settings", {"show_auth_server_metadata": 1, "show_protected_resource_metadata": 1})
    site.require("Company", {company.name})
    site.require("Warehouse", {f"Stores - {company.abbreviation}"})
    site.require("Fiscal Year", {str(FIRST_FISCAL_YEAR), str(date.today().year)})


def seed_people(site: Site, tenant: Tenant) -> None:
    """Give the tenant a company administrator, the person a black-box mission acts as."""
    address = f"admin@{tenant}.sandbox.invalid"
    site.insert(
        {
            "doctype": "User",
            "email": address,
            "first_name": "Company",
            "last_name": "Admin",
            "send_welcome_email": 0,
            "new_password": os.environ["VERIFY_PASSWORD"],
            "role_profiles": [{"role_profile": "Company Admin"}],
        }
    )
    site.require("Role Profile", {"Company Admin", "Worker"})
    site.require("User", {address})


STEPS: dict[Step, Callable[[Site, Tenant], None]] = {Step.COMPANY: seed_company, Step.PEOPLE: seed_people}


def main(arguments: list[str]) -> None:
    step, tenant = Step(arguments[0]), Tenant(arguments[1])
    site = Site(tenant)
    site.wait_until_ready()
    site.sign_in(os.environ["VERIFY_PASSWORD"])
    STEPS[step](site, tenant)
    print(f"seeded {step} on {tenant}")


if __name__ == "__main__":
    main(sys.argv[1:])
