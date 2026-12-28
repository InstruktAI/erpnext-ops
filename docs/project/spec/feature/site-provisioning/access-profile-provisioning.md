---
description: Repeatable provisioning and runtime enforcement of uniform Company Admin and Worker access profiles, automatic Worker onboarding assignment, and login-rename protection on company ERPNext sites.
---

# Access Profile Provisioning — Spec

## What it is

Defines the site-level provisioning and runtime enforcement capability that delivers uniform
role-based access to every company ERPNext site. Domain-level profile purpose, invariants, and
configuration ownership live in `erpnext/spec/access-profiles` and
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

- **Company Admin and Worker profile enforcement.** A provisioned site enforces the `Company Admin`
  and `Worker` capability, refusal, field-hiding, and departing-staff boundaries defined by
  `erpnext/spec/access-profiles` and verified by the closing acceptance check in
  `project/erpnext-ops/procedure/customer-onboarding`.
- **Scoped automatic `Worker` assignment.** Creating a login from a staff record assigns the
  `Worker` profile automatically without creating per-person access records, and never overrides
  an explicitly assigned `Company Admin` or system-administrator profile.
- **System Administrator preservation.** Blueprint access rules preserve full expected reach for
  a system administrator login across all site record types (any difference limited to expected
  built-in bootstrap-administrator, record-owner, or staff-only rules), and login renaming remains
  temporarily toggleable under system-administrator authority for controlled email-address changes
  (`project/erpnext-ops/procedure/customer-onboarding`).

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
  When the worker reads shared site-work records including colleagues' material requests and records their own hours, draft material entries, draft purchase material requests, leave requests, calendar entries, and dedicated-action notes
  Then ERPNext permits those reads and own-entry writes including submitting and cancelling own hours and editing own draft material requests
  And payroll, bank, private HR, material request price, and financial or valuation rate fields are hidden from the worker while remaining visible to a Company Admin login
```

<!-- planned-change:refresh-erpnext-stack-image -->

### UC-APP6:

```gherkin
Scenario Outline: Worker is refused unauthorized reads, edits, financial access, and login renaming
  Given a company site provisioned with the site access blueprint
  And a login holding the Worker profile
  When the worker attempts to <restricted_action>
  Then ERPNext refuses the action

  Examples:
    | restricted_action |
    | read another worker's hours or timesheet detail rows |
    | change, cancel, or delete another worker's hours, draft material entry, draft material request, calendar entry, or leave request |
    | submit a material entry, submit, stop, re-open, or cancel a material request, or approve their own leave request |
    | rename their own login to an unused valid email address |
    | read an invoice, payment, or ledger entry |
    | read another person's private attendance record |
    | create a project or a task |
```

<!-- change:refresh-erpnext-stack-image -->

### UC-APP6:

```gherkin
Scenario Outline: Worker is refused unauthorized reads, edits, financial access, and login renaming
  Given a company site provisioned with the site access blueprint
  And a login holding the Worker profile
  When the worker attempts to <restricted_action>
  Then ERPNext refuses the action

  Examples:
    | restricted_action |
    | read another worker's hours or timesheet detail rows |
    | change, cancel, or delete another worker's hours, draft material entry, draft material request, calendar entry, or leave request |
    | submit a material entry, submit, stop, re-open, or cancel a material request, or approve their own leave request |
    | rename their own login to an unused valid email address |
    | read an invoice, payment, or ledger entry |
    | read another person's private attendance record |
    | read, raise or change a request for another bank account or for a company asset |
    | open a staff profile's documents or change a staff record through it |
    | read a salary component |
    | change or delete another person's non-conformance report |
    | create a project or a task |
```

<!-- /planned-change:refresh-erpnext-stack-image -->

### UC-APP7:

```gherkin
Scenario: System administrator retains full expected reach and controlled profile assignment
  Given a company site provisioned with the site access blueprint
  And a system administrator login holding all assignable enabled site roles
  When the system administrator checks their effective reach across all site record types and assigns the Company Admin profile to an authorized company login
  Then every difference between the system administrator's reach and any enabled role's rules is an expected built-in bootstrap-administrator, record-owner, or staff-only rule
  And the authorized company login holds the Company Admin profile without automatic Worker assignment overriding it
```

### UC-APP8:

```gherkin
Scenario: Stock valuation and cost helpers withhold cost rates from a Worker while keeping them for privileged roles
  Given a company site provisioned with the site access blueprint
  And an item with a known stock valuation rate in a warehouse
  When a Worker login requests stock valuation, incoming cost, warehouse stock details, or stock balance with valuation rate over REST and over MCP
  Then ERPNext returns no stock valuation or cost rate to the Worker login while keeping stock quantity lookups and draft stock-entry warehouse and quantity updates usable without exposing cost rates
  And Company Admin, stock and purchase roles, and System Manager logins receive the item's current valuation and cost rates from those same helpers
```

<!-- planned-change:refresh-erpnext-stack-image -->

### UC-APP9:

```gherkin
Scenario: Stock-value, item-detail, and customer-detail helpers refuse a Worker while keeping privileged values and supplier lookups usable
  Given a company site provisioned with the site access blueprint
  And a stocked item with known stock value, valuation, selling, and purchase rates, a customer with a default commission rate and sales team, and a supplier
  When a Worker login calls quick stock balance details, the item-group stock-value chart, item master details, or customer party details over REST and over MCP
  Then ERPNext refuses those calls for the Worker login without returning stock values, hidden item prices or rates, or customer commission and sales-team details, while keeping Worker supplier party lookups usable
  And Company Admin, the permitted stock, purchase, and sales roles, and System Manager logins receive the current stock values, item rates, and customer commission and sales-team details from those same helpers
```

<!-- change:refresh-erpnext-stack-image -->

### UC-APP9:

```gherkin
Scenario: Stock-value, item-detail, customer-detail, project-costing, and goal-graph helpers refuse a Worker while keeping privileged values and supplier lookups usable
  Given a company site provisioned with the site access blueprint
  And a stocked item with known stock value, valuation, selling, and purchase rates, a customer with a default commission rate and sales team, a supplier, and a project with an estimated cost
  When a Worker login calls quick stock balance details, the item-group stock-value chart, item master details, customer party details, project costing, or a goal graph drawn from a hidden amount over REST and over MCP
  Then ERPNext refuses those calls for the Worker login without returning stock values, hidden item prices or rates, customer commission and sales-team details, or project costs and margins, while keeping Worker supplier party lookups and goal graphs of readable fields usable
  And Company Admin, the permitted stock, purchase, and sales roles, and System Manager logins receive the current stock values, item rates, customer commission and sales-team details, and project costs from those same helpers
  And the Worker login reads the company without its credit limit, sales target and turnover
```

<!-- /planned-change:refresh-erpnext-stack-image -->

### UC-APP10:

```gherkin
Scenario: Timesheet rate, billing, and employee contact helpers withhold hidden values from a Worker while keeping own hour logging and privileged values usable
  Given a company site provisioned with the site access blueprint
  And an activity type with configured billing and costing rates, a submitted billable timesheet owned by the Worker, and a colleague staff record whose preferred contact email is a personal email
  When a Worker login calls activity cost lookup, timesheet detail billing rate, projectwise timesheet billing data, timesheet billing summary, or colleague employee contact lookup over REST and over MCP
  Then ERPNext returns no billing rate, costing rate, billing amount, hidden billing hours, or private email address to the Worker login while keeping the Worker's own hour logging, submission, cancellation, and amendment usable
  And Company Admin, the permitted project, accounts, and HR roles, and System Manager logins receive the current billing and costing rates, timesheet billing data, and colleague contact email from those same helpers
```

### UC-APP11:

```gherkin
Scenario: Dedicated calendar-publisher integration identity reads only minimized approved absences for its bound company and is refused excluded records, fields, routes, and writes
  Given a company site provisioned with the site access blueprint
  And a dedicated non-Desk calendar-publisher integration identity bound to one accounting company
  And submitted approved, open, rejected, and cancelled leave applications with reasons and leave types, another accounting company's approved leave, public fallback events, and timesheets exist on the site
  When the dedicated integration identity requests the approved-absence projection and also attempts generic record reads, excluded-field reads, alternate dispatch overrides, another accounting company, MCP calls, and writes
  Then ERPNext returns only paginated, generation-bound minimized approved absences with approved display names and dates for the bound company
  And ERPNext refuses every generic record read, excluded field, alternate dispatch override, other-company request, MCP call, and write attempt
```


### UC-APP12:

```gherkin
Scenario: The calendar-publisher identity reads only the business records its company granted
  Given a calendar-publisher identity bound to one accounting company with grants for closures, projects, tasks, to-dos, appointments, maintenance visits, deliveries, receivables and payables
  And the site also holds records of another accounting company, unselected records, personnel projects and an absence recorded as a public event
  When the identity requests each granted source and also requests an ungranted source, another company and generic records
  Then ERPNext returns for each grant only the selected records of the bound company with the permitted details
  And ERPNext refuses every other request
  And removing a grant from the binding ends access to that source
```

<!-- planned:refresh-erpnext-stack-image -->

### UC-APP13:

```gherkin
Scenario: System administrator moves a company site to a newer ERPNext release without widening what a Worker reaches
  Given a company site whose newer ERPNext release brings record types and fields the previous one did not have
  When the system administrator migrates the site with the site access blueprint
  Then a login holding the Worker profile reaches exactly the record types, actions and shared-record fields accepted for that release
```

<!-- /planned:refresh-erpnext-stack-image -->

## Known caveats

- Company-specific setup (optional custom fields from company intake, company statements, and
  charts of accounts) remains outside this uniform blueprint and is applied per company during
  onboarding (`project/erpnext-ops/procedure/customer-onboarding`).
- Pre-delivery and pre-rollout verification of blueprint changes runs exclusively on a dedicated
  sandbox site, never against a live company site; installing and migrating the released blueprint
  (`project/erpnext-ops/procedure/company-site-setup`) and accepting a company site's own access
  before its people start (`project/erpnext-ops/procedure/customer-onboarding`) run on the
  company site itself (`erpnext/policy/operating-disciplines`).

## See Also

- [project/erpnext-ops/adr/0003-site-blueprint-app](../../../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/procedure/company-site-setup](../../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../../procedure/customer-onboarding.md)
- [erpnext/principle/role-based-access](../../../../domain/erpnext/principle/role-based-access.md)
- [erpnext/principle/business-and-system](../../../../domain/erpnext/principle/business-and-system.md)
- [erpnext/spec/access-profiles](../../../../domain/erpnext/spec/access-profiles.md)
- [erpnext/policy/operating-disciplines](../../../../domain/erpnext/policy/operating-disciplines.md)
