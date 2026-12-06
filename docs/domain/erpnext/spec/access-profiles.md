---
description: The two role-level access profiles on every company site — Company Admin and Worker — what each profile is for, how a person receives it, and the site access invariants.
---

# Access Profiles — Spec

## What it is

Defines the two role-level access profiles — **Company Admin** and **Worker** — that realize `erpnext/principle/role-based-access` alongside `erpnext/principle/business-and-system`. This spec states what each profile is for, how a person receives it, and the site-level invariants; exact role lists, DocType rules, and field permission levels live in the site's configuration rather than in documentation.

## Canonical fields

### Role profiles

<!-- planned-change:site-blueprint-app -->
| Profile | Who it is for | What it covers | How a person receives it |
| --- | --- | --- | --- |
| `Company Admin` | People who run and configure the company's business in ERPNext | Full business operations and business configuration, including adding staff records, creating worker logins from them, and marking departing staff as left — everything except acts that change access itself (role profiles, user permissions, login renames, system settings) or run server code (custom fields, scripts, workflows, print layouts, integrations, bulk import) | Assigned by the system administrator through the site's `Company Admin` Role Profile (or equivalent site-configured business roles without `System Manager` where the named profile is not yet installed) |
| `Worker` | People who do the company's work on site and report their own hours, materials taken, and absences | Reading what working together on site needs (colleagues with contact, emergency, health, and team details, jobs, customers and addresses, materials and stock levels, hours, material entries, leave requests, and public calendar entries — without money, rates, or private HR/payroll fields) and writing only their own entries (hours, draft material entries, leave requests, calendar entries, and notes) | Received through a login created from a staff record where the site assigns `Worker` access on staff-login creation (`erpnext/procedure/add-a-person`), or assigned by the system administrator where staff-login creation does not yet assign it |
<!-- change:site-blueprint-app -->
| Profile | Who it is for | What it covers | How a person receives it |
| --- | --- | --- | --- |
| `Company Admin` | People who run and configure the company's business in ERPNext | Full business operations and business configuration, including adding staff records, creating worker logins from them, and marking departing staff as left — everything except acts that change access itself (role profiles, user permissions, login renames, system settings) or run server code (custom fields, scripts, workflows, print layouts, integrations, bulk import) | Assigned by the system administrator |
| `Worker` | People who do the company's work on site and report their own hours, materials taken, and absences | Reading what working together on site needs (colleagues with contact, emergency, health, and team details, jobs, customers and addresses, materials and stock levels, hours, material entries, leave requests, and public calendar entries — without money, rates, or private HR/payroll fields) and writing only their own entries (hours, draft material entries, leave requests, calendar entries, and notes) | Received automatically when a login is created from a staff record (`erpnext/procedure/add-a-person`) |
<!-- /planned-change:site-blueprint-app -->

### Access mechanism invariants

<!-- planned-change:site-blueprint-app -->
- **Two role levels only.** Company users receive only the site's `Company Admin` or `Worker` access — via the site's named `Company Admin` and `Worker` Role Profiles where configured on the site, or the equivalent site-configured role sets until uniform site blueprint packaging is installed; `System Manager` stays exclusively with the system administrator and dedicated administrative identities (`erpnext/principle/business-and-system`).
<!-- change:site-blueprint-app -->
- **Predefined profiles only.** Company users receive access solely through the site's `Company Admin` or `Worker` Role Profile; `System Manager` stays exclusively with the system administrator and dedicated administrative identities (`erpnext/principle/business-and-system`).
<!-- /planned-change:site-blueprint-app -->
- **No per-person access records.** Company sites carry no per-person `User Permission` records (`erpnext/procedure/add-a-person`).
- **Profile changes go to the system administrator.** Changing what a profile permits, or granting or removing `Company Admin`, is performed only by the system administrator (`erpnext/policy/operating-disciplines`).
- **Login renaming stays disabled.** Renaming a `User` login is disabled on company sites so canonical email addresses stay aligned across systems; changes run only under system administrator authority (`erpnext/policy/operating-disciplines`).
- **Departing staff.** Marking a staff record as left switches that person's login off (`erpnext/procedure/add-a-person`).

## Known caveats

<!-- planned-change:site-blueprint-app -->
- ERPNext as shipped does not bundle the `Company Admin` and `Worker` Role Profiles or assign a `Worker` Role Profile automatically when creating a login from a staff record; the system administrator configures the site's access rules and disables login renaming during site setup, and completes `Worker` access assignment where staff-login creation does not yet assign it, until uniform site blueprint packaging is installed on the site.
<!-- change:site-blueprint-app -->
<!-- /planned-change:site-blueprint-app -->
- A field hidden by permission level under a `Worker` login reads back as zero for numeric amounts and empty for other fields; under a `Worker` login, a zero amount means not shown, while the underlying amounts remain preserved on submitted or drafted documents.
- A record created for a worker by someone else is read-only to that worker: they can read it and cannot edit or cancel it.
- ERPNext refuses overlapping hours records for the same person and refuses material entries for items with no known valuation rate.

## See Also

- [erpnext/principle/role-based-access](../principle/role-based-access.md)
- [erpnext/principle/business-and-system](../principle/business-and-system.md)
- [erpnext/procedure/add-a-person](../procedure/add-a-person.md)
- [erpnext/procedure/person-onboarding](../procedure/person-onboarding.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
