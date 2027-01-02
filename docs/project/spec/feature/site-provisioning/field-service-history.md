---
description: Durable physical Service Sites, Site Equipment records, multi-Job Sales Order allocation, private document separation, and reversible migration boundaries delivered by site_blueprint.
delivered_by:
  - field-sites-and-job-history
---

# Field Service History — Spec

## What it is

Defines the site-provisioning behavioral contract for durable physical sites (`Service Site`),
installed equipment (`Site Equipment`), Job-to-Site/Equipment linking on `Project`, multi-Job
order protection, commercial-link hiding from `Worker`, and reversible cut-over of existing
site records delivered by `site_blueprint` (`project/erpnext-ops/spec/domain/site-provisioning`,
`project/erpnext-ops/adr/0010-jobs-as-projects-and-visits-as-tasks`,
`project/erpnext-ops/adr/0011-service-sites-and-site-equipment-in-site-blueprint`).

## Canonical fields

### Physical site and equipment records

- **`Service Site`** carries a stable series identifier, site name, disabled flag, and
  non-secret technical notes, with no customer link so technical history survives customer
  changes. Site addresses (`Address` of type `Shipping`) and site contacts attach through
  native dynamic links without altering `Customer` billing addresses.
- **`Site Equipment`** records one installed physical unit at a `Service Site`, separating
  catalog models (`Item`, optional), physical installed units (nameplate serial number,
  manufacturer, model, status, install and warranty dates, technical notes), and optional
  warehouse serial tracking (`Serial No`, restricted to permission level 3). Recording
  pre-existing or third-party equipment creates zero stock ledger entries and requires no
  warehouse serial tracking or catalog item.
- **`Project` fields (`service_site`, `site_equipment`)** are non-mandatory and unvalidated
  across saves so existing projects, internal projects, moved units, and `Worker` hours
  submission (`Timesheet` submission saving `Project`) are never blocked. Installing or
  migrating `site_blueprint` preserves unrelated company-specific `Custom Field`s on
  `Project`.

### Multi-Job order guard and commercial-link boundaries

- **Single vs. multi-Job orders:** A `Sales Order` covering multiple Jobs leaves
  `Sales Order.project` and `Project.sales_order` empty and allocates each Job on its
  `Sales Order Item` rows so native `Project` costing computes independent sales, labour,
  material, and margin figures per Job. Creating a new `Project` with `Project.sales_order`
  pointing at a `Sales Order` already linked to another `Project` (on header or rows) is
  refused before insert so contract amounts cannot be silently overwritten or double-counted.
- **Commercial links and metadata hidden from `Worker`:** Commercial links, pricing terms,
  tax/payment/hold metadata, and accounting dimensions on `Project`, `Timesheet`,
  `Timesheet Detail`, `Stock Entry`, `Stock Entry Detail`, `Material Request`,
  `Material Request Item`, `Customer`, `Supplier`, and `Address` are kept at permission
  level 3, while `Worker` retains read access to `Service Site`, `Site Equipment` (excluding
  its warehouse `Serial No` link), `Project`, `Task`, and own draft `Stock Entry`,
  `Material Request`, and `Timesheet` workflows.
- **Private external links and issued editions:** Original external files and exact issued
  editions linked by stable reference (or uploaded privately when no external store retains
  the edition) as Frappe `File` records with `is_private = 1` require no second binary copy
  and no manual filename versioning, and inherit read permissions from their attached record:
  files attached to `Service Site`, `Site Equipment`, `Project`, or `Item` are readable by
  `Worker` and `Company Admin`, while files attached to commercial records (`Quotation`,
  `Sales Order`, `Sales Invoice`, `Purchase Invoice`) are refused to `Worker`.

### Reversible migration posture

- Migrating existing records onto `Service Site` and per-Job `Project` records leaves
  submitted `Timesheet` and `Stock Entry` documents untouched, preserves existing `Task` IDs
  and `Customer` billing addresses, keeps undated individual work steps alongside a dated
  completion task and multiple distinct dated tasks sharing identical date ranges as their own
  native records without inventing visits or collapsing tasks by date, and remains reversible
  per Job until the first submitted booking against that Job
  (`project/erpnext-ops/procedure/migrate-field-sites-and-jobs`).

## Use cases

### UC-FSH1:

```gherkin
Scenario: Crew member opens a scheduled visit, reads site equipment and technical documents, and records hours and materials without seeing commercial details
  Given a company site provisioned with the site blueprint
  And a physical site with installed third-party equipment recorded without any stock transaction and a private technical document link
  And a job linked to that site, its equipment, and a customer order carrying a private commercial document link and commercial metadata
  And two independently scheduled dated visits assigned to a worker under that job
  When the worker reads the scheduled visits, the job, the site, the installed equipment, and the technical document, submits hours against the job and visit, and drafts material taken for the job
  Then ERPNext permits reading the site, equipment, technical document, and visits and permits submitting own hours and drafting own material entries
  And ERPNext withholds commercial links, commercial metadata, warehouse serial links, and commercial document attachments from the worker while keeping them visible to a company admin
  And ERPNext refuses the worker from creating or modifying sites or site equipment
```

### UC-FSH2:

```gherkin
Scenario: Company admin tracks independent Job costs under one Sales Order, records warranty work, and continues site history across a change of customer
  Given a company site provisioned with the site blueprint
  And two physical sites with installed equipment and a customer with a distinct billing address and a separate site shipping address
  When the company admin creates two independent jobs at those sites under one accepted sales order via row-level allocation, attempts to bind a second job to the same order header, records hours and materials on each job, creates a separate unbilled warranty job for the same site and equipment, and later creates a new job at the same site for a new customer
  Then ERPNext refuses claiming the same sales order header on a second job
  And each job reports its own independent contracted sales and actual costs while the warranty job records its own cost without reopening the finished installation job
  And the new customer's job reaches the site's prior equipment and technical history while keeping the previous customer's commercial history and billing address separate
```

### UC-FSH3:

```gherkin
Scenario: Company admin migrates existing open job tasks and site addresses onto sites and per-job projects and reverses an unbooked migration cleanly
  Given a company site provisioned with the site blueprint
  And an existing customer project holding undated work-step tasks alongside a dated completion task, two distinct open dated tasks with identical date ranges assigned to a worker, a completed historical task with submitted hours, a shipping address linked to the project, and a distinct customer billing address
  When the company admin creates a physical site, links the existing shipping address to the site without removing the customer billing address, moves the unbooked open tasks to new per-job projects without inventing visits or collapsing distinct tasks by date while leaving the completed task and submitted hours untouched, verifies worker permissions, and then reverses an unbooked job move using the recorded mapping
  Then every migrated open task preserves its native identity, assignment, date shape, and worker readability under the new job while submitted historical records remain unmodified
  And reversing the unbooked move restores the original project linkage and removes the empty job cleanly
```

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/adr/0010-jobs-as-projects-and-visits-as-tasks](../../../adr/0010-jobs-as-projects-and-visits-as-tasks.md)
- [project/erpnext-ops/adr/0011-service-sites-and-site-equipment-in-site-blueprint](../../../adr/0011-service-sites-and-site-equipment-in-site-blueprint.md)
- [project/erpnext-ops/procedure/migrate-field-sites-and-jobs](../../../procedure/migrate-field-sites-and-jobs.md)
- [erpnext/spec/access-profiles](../../../../domain/erpnext/spec/access-profiles.md)
