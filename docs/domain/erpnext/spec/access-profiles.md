---
description: The two predefined ERPNext role profiles on every company site — Company Admin and Worker — what each profile is for, how a person receives it, and how access changes are requested.
---

# Access Profiles — Spec

## What it is

Every company site carries the same two predefined ERPNext role profiles — **Company Admin** and **Worker** — delivering the trust-based role boundary of `erpnext/principle/role-based-access` alongside `erpnext/principle/business-and-system`. This spec states what each profile is for, how a person receives it, and the rules that keep access uniform; the exact role assignments, DocType permissions, and field permission levels live in the site's configuration rather than in documentation.

## Canonical fields

### Predefined profiles

| Profile | Who it is for | What it covers | How a person receives it |
| --- | --- | --- | --- |
| `Company Admin` | People who run and configure the company's business in ERPNext | Full business operations and business configuration, including adding staff records, creating worker logins from them, and marking departing staff as left — everything except acts that change access itself (role profiles, user permissions, login renames, system settings) or run server code (custom fields, scripts, workflows, print layouts, integrations, bulk import) | Assigned by the system administrator |
| `Worker` | People who do the company's work on site and report their own hours, materials taken, and absences | Reading what working together on site needs (colleagues with contact, emergency, health, and team details, jobs, customers and addresses, materials and stock levels, hours, material entries, leave requests, and public calendar entries — without money, rates, or private HR/payroll fields) and writing only their own entries (hours, draft material entries, leave requests, calendar entries, and notes through dedicated actions) | Received automatically when a login is created from a staff record (`erpnext/procedure/add-a-person`) |

### Access mechanism rules

- **Predefined profiles only.** Company users receive access solely through the site's `Company Admin` or `Worker` profile; `System Manager` stays exclusively with the system administrator and dedicated administrative identities (`erpnext/principle/business-and-system`).
- **No per-person access records.** Never create per-person `User Permission` records on a company site, and never set `Create User Permission` when creating a login from a staff record (`erpnext/procedure/add-a-person`).
- **Changing a profile or grant.** Any request to change what a profile permits, or to grant or remove `Company Admin`, is a request to the system administrator recorded as a to-do (`erpnext/policy/operating-disciplines`).
- **Login renaming stays disabled.** A login's email address identifies the person across ERPNext and connected company tools; renaming a login is disabled on the site and changes only under system administrator authority (`erpnext/policy/operating-disciplines`).
- **Departing staff.** Marking a staff record as left switches that person's login off (`erpnext/procedure/add-a-person`).

## Known caveats

- A field hidden by permission level under a `Worker` login reads back as zero for numeric amounts and empty for other fields; under a `Worker` login, a zero amount means not shown, while the underlying amounts remain preserved on submitted or drafted documents.
- A record created for a worker by someone else is read-only to that worker: they can read it and cannot edit or cancel it.
- ERPNext refuses overlapping hours records for the same person and refuses material entries for items with no known valuation rate.
- System-entry records such as notes and communications are written only through ERPNext's dedicated actions (`erpnext/policy/operating-disciplines`).

## See Also

- [erpnext/principle/role-based-access](../principle/role-based-access.md)
- [erpnext/principle/business-and-system](../principle/business-and-system.md)
- [erpnext/procedure/add-a-person](../procedure/add-a-person.md)
- [erpnext/procedure/person-onboarding](../procedure/person-onboarding.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
