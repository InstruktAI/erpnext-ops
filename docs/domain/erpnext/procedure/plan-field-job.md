---
description: Create and schedule field-service Jobs as ERPNext Projects with dated visit Tasks, link them to a physical Service Site and Site Equipment, allocate multiple Jobs under one Sales Order, record warranty Jobs, handle changes of customer, and attach private technical and commercial document references.
activation_trigger: Use when creating or scheduling a field-service job or visit, linking a job to a physical site or installed equipment, splitting one accepted order across several jobs, recording warranty work, continuing work at a site under a new customer, or attaching technical or commercial documents to a site or job.
delivered_by:
  - field-sites-and-job-history
---

# Plan a Field Job — Procedure

## Required reads

- [erpnext/policy/documents-convention](../policy/documents-convention.md)
- [erpnext/procedure/record-site-equipment](record-site-equipment.md)

## Goal

Every independently completed field-service Job is one ERPNext `Project` connected to its
physical `Service Site` and `Site Equipment`, with independently scheduled visits as dated
`Task` records, accurate native per-Job costing (including across multi-Job orders and
warranty work), clean separation of technical and commercial documents, and durable site
history across changes of customer.

## Preconditions

- The agent is connected to the company's site under a login authorized to manage sites,
  projects, and tasks (`Company Admin` roles; `Worker` logins read only).
- The `Customer`, physical `Service Site` (or its name and location details), and scope of
  work are known or captured as open loops.
- Company-specific deployment choices (project types, task types, calendar grants, external
  storage mapping, and folder layout) are read from the company's knowledge rather than
  assumed.

## Steps

### 1. Resolve or create the physical Service Site

Search existing `Service Site` records by `site_name`, ID, or linked `Address` before
creating a new one (`erpnext/procedure/resume-from-native-state`). A `Service Site` carries
no `customer` field because the physical site outlives changes of customer.

- Create a `Service Site` with its recognizable `site_name` and non-secret `technical_notes`
  (physical layout, access notes without passwords or gate codes, and zero commercial terms).
- Attach the site's physical location as an `Address` of type `Shipping` linked via
  `Dynamic Link` to `Service Site` (not to `Customer`), so ERPNext keeps the customer's
  distinct billing address separate on invoices (`erpnext/procedure/record-work-hours`).
- Attach site-specific contacts via `Contact` linked to `Service Site` when distinct from
  the customer's billing contact.

### 2. Resolve or record the site's equipment

Read existing `Site Equipment` filtered by `service_site`. For newly installed, pre-existing,
or third-party equipment, compose `erpnext/procedure/record-site-equipment` without creating
fictitious stock entries.

### 3. Create or resolve the Job (`Project`)

Each independently completed and costed piece of work is one native `Project` (Job), never
bundled under an overarching permanent customer `Project`:

- Set `project_name`, `company`, `customer`, `project_type` (per company configuration),
  expected dates, `service_site`, and the `site_equipment` rows relevant to this Job.
- **Change of customer at an existing site:** Leave prior customers' `Project`, `Sales Order`,
  `Sales Invoice`, and billing `Address` records untouched. Create the new `Project` with the
  new `Customer` and the existing `Service Site` (and existing `Site Equipment` rows) so the
  crew inherits full technical history while commercial history stays separate.
- **Warranty or unbilled return work:** Create a separate `Project` linked to the same
  `Service Site` and `Site Equipment` with no `Sales Order` allocation and non-billable
  hours, leaving the original completed installation `Project` closed so actual warranty cost
  remains visible on its own Job.

### 4. Bind the Job to an accepted order without header collision

- **Single-Job `Sales Order`:** Either header `Sales Order.project` or per-row
  `Sales Order Item.project` links the order to the Job cleanly.
- **Multiple Jobs under one `Sales Order`:** Leave `Sales Order.project` and
  `Project.sales_order` empty. Allocate each Job on its own `Sales Order Item.project`
  row(s) (splitting lump-sum lines before submitting the order when multiple Jobs share an
  agreement). ERPNext allows updating `Sales Order Item.project` after submission and
  aggregates contracted sales per Job through `ProjectCostQueries.ordered_items()`.
- Never set `Project.sales_order` on a second Job for an order already linked to another
  Job; the site blueprint refuses duplicate header claims so stored contract totals are never
  overwritten.
- **Procurement mapped from a multi-Job `Sales Order`:** ERPNext's mappers from `Sales Order`
  to `Material Request` and `Purchase Order` copy the order header's `project` (empty on
  multi-Job orders) onto every mapped row instead of preserving `Sales Order Item.project`.
  Read the mapped draft back and set each row's `project` from its source `Sales Order Item`
  before saving or submitting.
- Read live per-Job contract, labour, material, purchase, billing, and margin figures through
  `get_project_costing` when immediate figures are needed after row edits, because stored
  `Project` sales totals refresh on ERPNext's configured frequency.

### 5. Schedule visits as dated `Task` records

For each independently scheduled visit (one visit or repeated visits over time):

- Create a native `Task` with `project` set to the Job's `Project`, `type` set per company
  configuration, `exp_start_date` and `exp_end_date` carrying dates and clock times when
  planned, and a concise, action-oriented, calendar-safe `subject` without private notes,
  contact details, or commercial text (`erpnext/policy/operating-disciplines`,
  `erpnext/spec/calendar-projection`).
- Assign crew members through native `ToDo` assignments on the `Task` so existing calendar
  projection, crew discovery, and end-of-day handover keep working unchanged.
- Do not add custom visit records or bypass `Task`: a crew member opens the scheduled
  `Task`, follows `Task.project` to the Job's `Service Site`, `Site Equipment`, and technical
  documents, and reports hours (`erpnext/procedure/record-work-hours`) and materials taken
  (`erpnext/procedure/record-material-taken`) against that Job.

### 6. Attach external document and issued-edition references privately

Follow the company's own document storage mapping first whenever one is recorded
(`erpnext/policy/documents-convention`). Use native Frappe `File` records with
**`is_private = 1` on every attachment** (Frappe marks external URL `File` records public by
default, which exposes them to all logged-in users regardless of attachment target):

- **Original external working documents by stable reference:** Store the external storage
  provider's stable file or folder URL as a private `File` (`is_private = 1`) without manual
  filename version numbers and without copying binaries into ERPNext:
  - model manuals on `Item`;
  - unit-specific documentation on `Site Equipment`;
  - site drawings, photos, and layouts on `Service Site`;
  - job-specific operational instructions on `Project`.
- **Commercial documents and exact issued editions:** Where the company's own document
  storage preserves originals and exact issued editions (such as issued quotes, accepted
  agreements, delivery/handover editions, or invoices), attach a permission-appropriate
  private `File` (`is_private = 1`) **reference** to that exact edition without requiring a
  second binary copy or manual filename versioning. Upload exact bytes as a private `File`
  only when no external store holds the issued edition. Attach commercial references and
  issued commercial editions **only** on commercial records (`Quotation`, `Sales Order`,
  `Sales Invoice`, `Purchase Invoice`) — never on `Customer`, `Service Site`,
  `Site Equipment`, or `Project`, which `Worker` logins read. A newly issued edition is
  recorded as an additional private `File` reference rather than renaming earlier files with
  manual version suffixes.

### 7. Read back and verify

Read back the created/updated `Service Site`, `Site Equipment`, `Project`, `Task`,
`Sales Order` rows, and `File` attachments to confirm IDs, dates, row-level `project`
allocations, and `is_private = 1` flags before reporting completion.

## Outputs

- One `Project` per independent Job linked to its physical `Service Site` and `Site Equipment`.
- Dated, natively assigned `Task` visits under that `Project`.
- Row-level `Sales Order Item.project` allocations on multi-Job orders and separate unbilled
  `Project` records for warranty work.
- Private `File` references separated cleanly by attachment target into technical (crew-readable)
  and commercial (restricted) records.

## Recovery

- **Site blueprint refuses `Project.sales_order` because another Job already claims the order:**
  Create the `Project` with `sales_order` left empty, then assign its rows on
  `Sales Order Item.project` (after ensuring `Sales Order.project` is empty for multi-Job
  orders).
- **A `Worker` cannot find site equipment or technical files from a visit:** Confirm
  `Task.project` points to the Job `Project`, `Project.service_site` and `Project.site_equipment`
  are populated, and technical `File` links are attached to `Service Site`, `Site Equipment`,
  `Project`, or `Item` with `is_private = 1`.
- **A `Company Admin` asks to convert existing Jobs stored as `Task`s under one customer
  `Project`:** Never cancel and amend submitted `Timesheet`, `Stock Entry`, or invoice
  vouchers just to relabel them onto new `Project` records
  (`erpnext/policy/operating-disciplines`). Leave submitted historical records intact, create
  the physical `Service Site` and `Site Equipment`, open new per-Job `Project` records for
  new or unbooked work (preserving native `Task` IDs, undated work steps, and distinct
  same-date tasks without inventing visits or collapsing tasks by date), and assign a to-do
  to the system administrator when a coordinated site-wide cut-over with backup and
  permission checks is requested.

## See Also

- [erpnext/procedure/record-site-equipment](record-site-equipment.md)
- [erpnext/procedure/record-work-hours](record-work-hours.md)
- [erpnext/procedure/record-material-taken](record-material-taken.md)
- [erpnext/procedure/project-work-to-invoice](project-work-to-invoice.md)
- [erpnext/policy/documents-convention](../policy/documents-convention.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
