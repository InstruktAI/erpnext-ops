---
visibility: internal
number: 10
date: 2027-01-02
description: Model each independently costed field-service Job as a native ERPNext Project, each scheduled visit as a dated Task under that Project, and multi-Job commercial orders through per-row Sales Order Item project allocation.
---

# Jobs as Projects and Visits as Dated Tasks — ADR

## Context

Field service companies need two distinct operational views at once: crews schedule and
execute discrete site visits with clock times and assignees, while managers track actual
labour, consumed materials, purchases, contracted revenue, and gross margin per
independently completed Job, including cases where one accepted commercial agreement covers
several independent Jobs.

Previously, companies that grouped work under a permanent or overarching customer `Project`
and used `Task` records for Jobs hit a structural limit in ERPNext v16.64.1: `Stock Entry`,
stock ledger entries, and `Purchase Invoice Item` rows link to `Project`, not `Task`. While a
Job is a `Task`, actual material and purchase costs cannot be aggregated per Job natively,
and long-lived customer Projects accumulate unrelated interventions over years.

At the same time, ERPNext's `Project` carries date-only planned bounds whereas `Task` carries
datetime `exp_start_date` and `exp_end_date` fields, native `ToDo` assignments, and the
existing GET-only calendar projection (`site_blueprint.calendar_entries`).

One ERPNext v16.64.1 behavior complicates multi-Job orders: `Project.after_insert()`
unconditionally writes `Sales Order.project = self.name` whenever `Project.sales_order` is
populated. Creating a second `Project` against the same `Sales Order` silently overwrites
`Sales Order.project`, leaves the first `Project` with a stale stored `total_sales_amount`,
and shifts unallocated `Sales Order Item` rows onto the second `Project`. By contrast,
`ProjectCostQueries.ordered_items()` and `billed_items()` already support per-row
`Sales Order Item.project` and `Sales Invoice Item.project`, and ERPNext allows editing
`Sales Order Item.project` after submission.

## Decision

- Represent each independently costed and completed field-service **Job** as a native
  ERPNext `Project`.
- Represent each independently scheduled **visit** (or independently assigned activity) as a
  native dated `Task` under that `Project`, leaving `Task` schema, native `ToDo` assignment,
  and the calendar publisher projection unchanged.
- Bind a multi-Job accepted agreement by leaving `Sales Order.project` and
  `Project.sales_order` empty and setting `Sales Order Item.project` on each line item so
  every Job aggregates its own contracted sales, billed revenue, labour cost, material cost,
  and margin natively.
- Represent warranty or unbilled return work as its own `Project` without a `Sales Order`
  allocation so finished Jobs stay closed and actual warranty costs stay visible.
- Guard `Project` `before_insert` in `site_blueprint` to refuse a new `Project` setting
  `Project.sales_order` when that `Sales Order` is already linked to another `Project` on its
  header or rows, preventing silent double-counting in honest daily use
  (`project/erpnext-ops/policy/upstream-first`, `project/erpnext-ops/adr/0009-upstream-first-with-bounded-workarounds`).
- Restrict commercial links and accounting metadata on `Project`, `Timesheet`, `Stock Entry`,
  `Material Request`, `Customer`, `Supplier`, and `Address` to permission level 3 so `Worker`
  logins continue reading operational Job and visit context without seeing commercial links,
  pricing terms, or amounts.

## Consequences

- **Native per-Job costing without a second hierarchy:** Labour (`Timesheet Detail`),
  consumed stock (`Stock Entry`), purchases (`Purchase Invoice Item`), contracted sales
  (`Sales Order Item`), and billing (`Sales Invoice Item`) aggregate per Job natively in
  ERPNext without requiring a custom costing engine or an overarching parent Project.
- **Preserved scheduling and calendar integration:** Single-visit and repeated-visit Jobs use
  existing dated `Task` records, native assignments, automatic hours matching, and
  `calendar_entries` without touching `Task` schema or calendar contracts.
- **Upstream mapper caveats stay procedural:** ERPNext's `Sales Order` mappers to `Material
  Request` and `Purchase Order` copy `source_parent.project` onto target rows rather than
  preserving `Sales Order Item.project`, so operating procedures must re-assert per-row
  `project` values before saving mapped drafts, and `Sales Invoice.add_timesheet_data` reads
  the invoice header's `project`, so time-based billing invoices one Job at a time.
- **Current costing figures require live queries:** Because ERPNext's default
  `sales_update_frequency` updates stored `Project` sales totals daily, managers read
  `get_project_costing` when current figures are needed immediately after row updates.
- **More `Project` records in calendar timelines:** Companies granting `project_timeline`
  calendar sources will see one timeline per open Job rather than per overarching customer
  project; companies choose their calendar grants in configuration.
- **Bounded workaround upkeep:** The `Project` `before_insert` guard is a small workaround
  tracked under `project/erpnext-ops/policy/upstream-first` and reviewed at bench image
  upgrades until upstream ERPNext prevents silent `Sales Order.project` overwrites.

## Alternatives Considered

- **Keep Jobs as `Task` records under an overarching customer or epic `Project`.** Rejected:
  ERPNext stock entries and purchase rows link to `Project`, not `Task`, so per-Job material
  costing and independent Job margins are impossible without building parallel costing code.
- **Introduce a custom `Job` DocType.** Rejected: duplicates `Project` relationships across
  `Timesheet`, `Stock Entry`, `Material Request`, `Sales Order`, `Purchase Order`, and
  `Sales Invoice`, losing ERPNext's native costing queries and dashboards.
- **Add a mandatory parent-Project hierarchy above Jobs.** Rejected: adds administrative
  overhead for routine single-Job repairs and duplicates the commercial grouping that
  `Sales Order` already provides when one accepted agreement spans multiple Jobs.
- **Leave `Project.sales_order` unguarded and rely solely on procedure discipline.** Rejected:
  creating two Jobs from one `Sales Order` via standard UI or MCP calls silently corrupts
  contract totals in honest daily use, meeting the harm threshold of
  `project/erpnext-ops/policy/upstream-first`.
