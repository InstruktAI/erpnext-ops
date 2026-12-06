---
description: Repeatable provisioning and runtime enforcement of uniform Company Admin and Worker access profiles, automatic Worker onboarding assignment, and login-rename protection on company ERPNext sites.
delivered_by:
  - site-blueprint-app
---

# Access Profile Provisioning — Spec

## What it is

Defines the site-level provisioning and runtime enforcement capability that delivers uniform
role-based access to every company ERPNext site (`project/erpnext-ops/adr/0003-site-blueprint-app`).
Domain-level profile purpose and invariants live in `erpnext/spec/access-profiles` and
`erpnext/principle/role-based-access`; this spec defines what operators and company users
experience when the access blueprint is installed, re-applied on migration, and enforced at runtime.

## Canonical fields

### Provisioning contract

- **Uniform, company-agnostic delivery.** Installing the site access blueprint on any company
  ERPNext site supplies the predefined `Company Admin` and `Worker` role profiles, their access
  and field-visibility rules, automatic `Worker` profile assignment when a login is created from
  a staff record, and disabled login renaming — with no company-specific data, accounts, or
  tenant references.
- **Idempotent re-application.** Re-applying the blueprint during site migration converges
  blueprint-owned profiles, access rules, and the login-rename lock cleanly without creating
  duplicate rules and without disturbing existing company records, user logins, or unrelated
  site customizations.
- **Zero per-person access records.** Neither blueprint provisioning nor worker login creation
  from a staff record creates per-person access records (`erpnext/spec/access-profiles`).

### Runtime enforcement boundaries

- **Company Admin reach and limits.** A `Company Admin` login operates and configures all
  business areas, adds staff records, creates worker logins from staff records (with each new
  login receiving the `Worker` profile automatically and zero per-person access records), and
  marks departing staff as left. ERPNext refuses system-administrator acts, role/profile/access
  changes, changes to other people's logins, system-settings and company-statement changes,
  server-side customization (custom fields, scripts, workflows, print layouts), integrations,
  and bulk imports.
- **Worker reach and limits.** A `Worker` login reads shared operational context needed for
  teamwork on site and writes only its own operational entries (submitting and cancelling own
  hours, drafting material entries, recording leave requests, adding public calendar entries,
  and writing notes through dedicated actions). Payroll, bank, private HR, and financial or
  valuation rate fields remain hidden under a `Worker` login while remaining visible to a
  `Company Admin` login. ERPNext refuses changes to other workers' entries, material submission,
  self-approval of leave, login renaming, reading financial or ledger records or another person's
  private attendance, and creating projects or tasks.
- **System Administrator preservation.** Blueprint access rules preserve full expected reach for
  a system administrator login across all site record types (any difference limited to expected
  built-in bootstrap-administrator, record-owner, or staff-only rules). Automatic `Worker`
  assignment does not override explicitly assigned `Company Admin` or system-administrator
  access, and login renaming remains temporarily toggleable under system-administrator authority
  for controlled email-address changes (`project/erpnext-ops/procedure/customer-onboarding`).

## Use cases

### UC-APP1:

```gherkin
Scenario: System administrator provisions uniform access profiles on a company site
  Given a company ERPNext site without the uniform access blueprint
  When the system administrator installs the site access blueprint on that site
  Then the site provides the predefined Company Admin and Worker role profiles with their configured access rules
  And login renaming is disabled on the site
  And no company-specific data or per-person access records are introduced
```

### UC-APP2:

```gherkin
Scenario: System administrator re-applies the access blueprint idempotently on migration
  Given a company ERPNext site with the access blueprint installed alongside existing company records and user logins
  When the system administrator re-applies the site access blueprint during site migration
  Then the predefined Company Admin and Worker role profiles, their access rules, and the login-rename lock remain in effect without duplicate rules
  And existing company records and user logins remain undisturbed
```

### UC-APP3:

```gherkin
Scenario: Company admin runs business operations and onboards a worker
  Given a company site provisioned with the site access blueprint
  And a login holding the Company Admin profile
  When the company admin manages business records and business-area configuration, adds a staff record, and creates a login from that staff record
  Then ERPNext permits those business operations and staff-onboarding actions
  And the created login receives the Worker profile automatically
  And no per-person access record is created
```

### UC-APP4:

```gherkin
Scenario Outline: Company admin is refused system administration and access or code changes
  Given a company site provisioned with the site access blueprint
  And a login holding the Company Admin profile
  When the company admin attempts to <restricted_action>
  Then ERPNext refuses the action

  Examples:
    | restricted_action |
    | change the company's statement in system settings |
    | assign or change a login's roles or role profile |
    | modify another person's login or rename a login |
    | add a custom field, script, workflow, or print layout |
    | configure an integration or start a bulk import |
```

### UC-APP5:

```gherkin
Scenario: Worker views shared site-work context and records own work without seeing financial or private HR fields
  Given a company site provisioned with the site access blueprint
  And a login holding the Worker profile linked to a staff record
  When the worker reads shared site-work records and records their own hours, draft material entries, leave requests, calendar entries, and dedicated-action notes
  Then ERPNext permits those reads and own-entry writes including submitting and cancelling own hours
  And payroll, bank, private HR, and financial or valuation rate fields are hidden from the worker while remaining visible to a Company Admin login
```

### UC-APP6:

```gherkin
Scenario Outline: Worker is refused unauthorized edits, financial access, and login renaming
  Given a company site provisioned with the site access blueprint
  And a login holding the Worker profile
  When the worker attempts to <restricted_action>
  Then ERPNext refuses the action

  Examples:
    | restricted_action |
    | change, cancel, or delete another worker's hours, draft material entry, calendar entry, or leave request |
    | submit a material entry or approve their own leave request |
    | rename their own login to an unused valid email address |
    | read an invoice, payment, or ledger entry |
    | read another person's private attendance record |
    | create a project or a task |
```

### UC-APP7:

```gherkin
Scenario: System administrator retains full expected reach and controlled profile assignment
  Given a company site provisioned with the site access blueprint
  And a system administrator login holding all assignable enabled site roles
  When the system administrator checks their effective reach across all site record types and assigns the Company Admin profile to an authorized company login
  Then every difference between the system administrator's reach and any enabled role's rules is an expected built-in bootstrap-administrator, record-owner, or staff-only rule
  And the authorized company login holds the Company Admin profile without automatic Worker assignment overriding it
```

## Known caveats

- Exact role assignments, DocType rules, and field permission levels live in the blueprint
  configuration itself rather than duplicated in specification prose
  (`project/erpnext-ops/adr/0003-site-blueprint-app`).
- Company-specific setup (optional custom fields from company intake, company statements, and
  charts of accounts) remains outside this uniform blueprint and is applied per company during
  onboarding (`project/erpnext-ops/procedure/customer-onboarding`).
- Blueprint installation, migration, and acceptance verification run exclusively on a dedicated
  sandbox site, never against a live company site (`erpnext/policy/operating-disciplines`).

## See Also

- [project/erpnext-ops/adr/0003-site-blueprint-app](../../../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/procedure/company-site-setup](../../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../../procedure/customer-onboarding.md)
- [erpnext/principle/role-based-access](../../../../domain/erpnext/principle/role-based-access.md)
- [erpnext/principle/business-and-system](../../../../domain/erpnext/principle/business-and-system.md)
- [erpnext/spec/access-profiles](../../../../domain/erpnext/spec/access-profiles.md)
- [erpnext/policy/operating-disciplines](../../../../domain/erpnext/policy/operating-disciplines.md)
