---
description: Reversible per-site migration procedure moving existing ERPNext job tasks, addresses, and order allocations onto Service Site, Site Equipment, and per-Job Project records with permission verification.
delivered_by:
  - field-sites-and-job-history
---

# Migrate Field Sites and Jobs — Procedure

## Required reads

- [erpnext/policy/operating-disciplines](../../domain/erpnext/policy/operating-disciplines.md)
- [erpnext/spec/access-profiles](../../domain/erpnext/spec/access-profiles.md)

## Goal

Move an existing company ERPNext site from Jobs modeled as `Task` records under overarching
customer `Project` records onto physical `Service Site`, `Site Equipment`, and per-Job
`Project` records without rewriting submitted financial or stock history, breaking record
identities, mixing site and billing addresses, or widening `Worker` access.

## Preconditions

- The site runs a bench image release carrying `Service Site`, `Site Equipment`,
  `Project Site Equipment`, and the `Project` blueprint custom fields (`service_site`,
  `site_equipment`), verified through `bench --site <site> migrate`
  (`project/erpnext-ops/spec/domain/site-provisioning`).
- A full site backup (database, public/private files, and `site_config.json`) was taken and
  verified before starting (`UPGRADING.md`).
- Migration mutations execute under a `Company Admin` login; permission verification uses one
  named `Worker` test login (removed afterwards) or verified `Worker` login
  (`erpnext/spec/access-profiles`).
- A private rollback log (outside public repositories) is opened to record every created
  `Service Site`, `Site Equipment`, and `Project` ID alongside every original `Task.project`,
  `Task.parent_task`, `Address.links`, `Sales Order Item.project`, and draft record reference
  changed during the cut-over.

## Steps

### 1. Inventory existing records per physical site

Read all open and recent `Project`, `Task`, `Address`, `Sales Order`, draft `Timesheet`, and
draft `Stock Entry` records. Group work by physical site with a company admin before writing
anything: deciding which records share one physical site and which open tasks represent
independent Jobs is business judgment, not a mechanical patch.

Classify each existing record before changing it:

| Existing record | Cut-over action |
| --- | --- |
| `Project` representing one Job at one physical site | Keep the `Project` ID unchanged; set `service_site` (and `site_equipment` when known) |
| Completed `Task` or `Project` with submitted bookings | Leave historical records and submitted `Timesheet` / `Stock Entry` vouchers untouched; link `service_site` on the `Project` only when all its work belonged to one site |
| Open `Task` under an overarching customer `Project` with **no** submitted `Timesheet`, `Stock Entry`, or billed rows against it | Create a new per-Job `Project` linked to `customer` and `service_site`, record the old `Task.project` (and any `parent_task`) in the rollback log, detach `parent_task` if cross-project, adjust `Project` dates if needed to cover the `Task`, and repoint `Task.project` while keeping the `Task` ID and its open `ToDo` assignments intact |
| Undated individual work-step `Task`s alongside one dated completion `Task` on the same work | Preserve every existing `Task` ID and its existing date shape under the Job `Project`; do **not** invent scheduled visits or fabricate dates on undated steps |
| Multiple distinct dated `Task`s sharing identical date ranges | Keep each `Task` as its own native record with its original ID and assignment; do **not** collapse or merge distinct tasks by date |
| Open `Task` that **already has** submitted hours, submitted stock movements, or posted billing on the old `Project` | Finish that open `Task` where it stands; schedule any remaining separate work as a new Job (`Project`) on the `Service Site` |
| `Address` of type `Shipping` linked only to a `Project` | Add a `Dynamic Link` row pointing to `Service Site` while keeping the existing `Project` link intact |
| `Customer` billing `Address` previously reused as a work location | Leave the billing `Address` untouched on `Customer`; create a separate `Address` of type `Shipping` linked only to `Service Site` (`erpnext/procedure/record-work-hours`) |
| Submitted `Sales Order Item` row with no submitted bookings/billing yet | Record its previous `project` in the rollback log and update `Sales Order Item.project` to the new per-Job `Project` (keeping `Sales Order.project` empty on multi-Job orders) |
| Existing draft `Timesheet` or draft `Stock Entry` belonging to a moved unbooked `Task` | Record its previous `project` in the rollback log and repoint the draft to the new per-Job `Project` |

Never cancel and amend submitted `Timesheet`, `Stock Entry`, `Purchase Invoice`, or
`Sales Invoice` records solely to relabel them onto a new `Project`
(`project/erpnext-ops/adr/0010-jobs-as-projects-and-visits-as-tasks`).

### 2. Record baseline permissions before mutating records

Under the `Worker` login, confirm baseline access before the cut-over:
- own hours, assignments, existing `Project`, and `Task` records are readable;
- commercial links (`Project.sales_order`, `Customer` pricing/tax/terms/CRM links,
  `Stock Entry` order/invoice links, `Timesheet.sales_invoice`) and amounts are hidden;
- creating or editing `Service Site` and `Site Equipment` is refused.

### 3. Execute cut-over one physical site at a time

1. Create the `Service Site` record (with no `customer` field) and record its ID in the
   rollback log.
2. Link or create the site's `Address` (`address_type = "Shipping"`, linked to `Service Site`,
   never linked to `Customer` unless intentionally identical and never altering the customer's
   billing address).
3. Record installed units (`Site Equipment`) at the `Service Site`, including third-party
   equipment with zero stock transactions (`erpnext/procedure/record-site-equipment`).
4. Attach private operational document references (`File` with `is_private = 1`) to
   `Service Site`, `Site Equipment`, or `Project`, and confirm commercial references and
   issued-edition references stay attached privately (`is_private = 1`) only to `Quotation`,
   `Sales Order`, or invoice records — keeping the company's own document storage mapping
   authoritative and requiring no second binary copy (`erpnext/policy/documents-convention`).
5. Apply the Step 1 cut-over table to the site's `Project`, open unbooked `Task`, draft
   `Timesheet`/`Stock Entry`, and unbilled `Sales Order Item` rows, logging every prior value
   before writing.

### 4. Verify post-cut-over behavior and permissions

After cutting over a site, verify directly from ERPNext read-backs:
- Under `Company Admin`: every migrated `Project` resolves its `Service Site`,
  `Site Equipment`, `Task`s, and `get_project_costing` totals; `Customer` billing address is
  unchanged; submitted historical records retain their original `Project` and voucher IDs.
- Under `Worker`: the crew member opens each migrated dated `Task`, follows `Task.project` to
  the Job's `Service Site`, `Site Equipment`, and private technical `File` links, submits
  hours (or drafts hours/material in test and cleans up), cannot read commercial links,
  commercial metadata, warehouse `Serial No` links, or private `File` links attached to
  commercial records, and is refused writes on `Service Site` and `Site Equipment`.
- Review `calendar_publisher_bindings` if the company grants `project_timeline`: creating
  per-Job `Project` records adds one timeline entry per open Job of a granted type, while
  `task` calendar projections keep existing `Task` identities intact.

### 5. Reversing a cut-over (reversibility boundary)

A migrated Job is **fully reversible per Job until the first submitted booking**
(`Timesheet`, `Stock Entry`, `Purchase Invoice`, `Delivery Note`, or `Sales Invoice`) is
posted against that new per-Job `Project`:

1. Read the rollback log for the target Job.
2. Confirm zero submitted vouchers reference the new `Project`.
3. Repoint any moved `Task.project` (and restore `Task.parent_task`), draft `Timesheet` /
   `Stock Entry` `project`, and `Sales Order Item.project` back to their logged prior values.
4. Remove added `Service Site` rows from existing `Address.links` (leaving original `Project`
   and `Customer` links untouched) and delete newly created site-only `Address`, empty
   per-Job `Project`, `Site Equipment`, and `Service Site` records if no remaining records
   reference them.
5. Read back the restored `Task`, `Project`, `Address`, and `Sales Order` records to confirm
   exact restoration.

Once a submitted booking exists on a new per-Job `Project`, reversing that Job by deleting the
`Project` is no longer supported; either continue forward on the new model or restore the
pre-migration full site backup (which discards all post-backup entries).

## Outputs

- Physical `Service Site` and `Site Equipment` records populated per migrated site with
  preserved record identities and distinct `Customer` billing addresses.
- Unbooked open `Task`s moved onto per-Job `Project`s without altering submitted historical
  vouchers.
- Completed private rollback log and verified pre/post `Worker` and `Company Admin`
  permission read-backs.

## Recovery

- **ERPNext refuses moving a `Task` because its dates fall outside the new `Project` or a
  parent/child `Task` belongs to another `Project`:** Adjust the new `Project`'s expected
  dates to span the `Task` or detach `parent_task` (recording the prior parent in the
  rollback log) before repointing `Task.project`.
- **A `Worker` sees a commercial link, commercial metadata, or commercial `File` after
  cut-over:** Stop the migration, check `File.is_private` and `attached_to_doctype` on
  commercial files and confirm `bench --site <site> migrate` converged `site_blueprint`
  without permission drift (`project/erpnext-ops/adr/0005-drift-aware-blueprint-apply`).
- **A `Sales Order` with multiple Jobs already has `Sales Order.project` populated:** Leave
  historical submitted orders with existing bookings intact; for new or unbooked multi-Job
  orders, allocate rows via `Sales Order Item.project` with empty header `project`.

## See Also

- [project/erpnext-ops/adr/0010-jobs-as-projects-and-visits-as-tasks](../adr/0010-jobs-as-projects-and-visits-as-tasks.md)
- [project/erpnext-ops/adr/0011-service-sites-and-site-equipment-in-site-blueprint](../adr/0011-service-sites-and-site-equipment-in-site-blueprint.md)
- [project/erpnext-ops/spec/feature/site-provisioning/field-service-history](../spec/feature/site-provisioning/field-service-history.md)
- [erpnext/procedure/plan-field-job](../../domain/erpnext/procedure/plan-field-job.md)
- [erpnext/procedure/record-site-equipment](../../domain/erpnext/procedure/record-site-equipment.md)
