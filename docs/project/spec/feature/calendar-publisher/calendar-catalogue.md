---
description: External calendar publication of company closures, project timelines, tasks, to-dos, appointments, maintenance visits, expected deliveries, receivables and payables — company-granted sources, authorised audiences, sanitized entries, reconciliation and single-mapping cleanup.
visibility: internal
---

# Calendar Catalogue — Spec

## What it is

Defines what a company's calendar readers and operators experience when the ERPNext calendar
publisher projects business records other than absences. Nine record kinds are available. Each
is a separate mapping that starts disabled and publishes only what the company granted on its
own site.

The rules that decide which ERPNext record becomes an entry are in
`erpnext/spec/calendar-projection`. Validation, reconciliation, recovery, credentials and
provisioning are shared with absence publication
(`project/erpnext-ops/spec/feature/calendar-publisher/absence-publication`).

## Canonical fields

### Grant and mapping

- **Source grant:** An entry in the publisher identity's binding on the company's site. It
  names the record kind, the records the company selected, the details and links it permits,
  and the reader groups it authorises. Without a grant the site returns nothing.
- **Mapping:** An entry in the publisher configuration. It names one grant, one label from the
  closed list for that kind, and one destination calendar. It starts disabled.
- **Audience rule:** A mapping publishes only to a calendar whose reader groups all appear in
  the grant. The provider's own permissions prove who the readers are.

### Record kinds

<!-- planned-change:actionable-calendar-titles -->
| Kind | Entry | Company selects | Permitted details |
|---|---|---|---|
| `company_closure` | closed day, or half day | holiday lists, and every listed date or named dates | title |
| `project_timeline` | expected start to expected end | project types | title, party |
| `task` | planned work, deadline, or both | task types and which parts | title, project |
| `todo_assignment` | due date | types of record the to-do belongs to | assignee, reference |
| `event_appointment` | appointment, each repetition separately | event categories, and whether appointments without a company record count | title |
| `maintenance_visit` | scheduled visit | granting the source selects all submitted schedules | party, item, assignee |
| `expected_delivery` | goods still to arrive, per order and date | what to do without a confirmed date | party, reference |
| `receivable` | unpaid instalment of a sales invoice | granting the source selects all open invoices | party, reference, amount |
| `payable` | unpaid instalment of a purchase invoice | granting the source selects all open invoices | party, reference, amount |
<!-- change:actionable-calendar-titles -->
| Kind | Entry | Company selects | Permitted details |
|---|---|---|---|
| `company_closure` | closed day, or half day | holiday lists, and every listed date or named dates | title |
| `project_timeline` | expected start to expected end | project types | title, party |
| `task` | planned work, deadline, or both | task types and which parts | title, project, assignee |
| `todo_assignment` | due date | types of record the to-do belongs to | title, party, project, assignee, reference |
| `event_appointment` | appointment, each repetition separately | event categories, and whether appointments without a company record count | title |
| `maintenance_visit` | scheduled visit | granting the source selects all submitted schedules | party, item, assignee |
| `expected_delivery` | goods still to arrive, per order and date | what to do without a confirmed date | party, reference |
| `receivable` | unpaid instalment of a sales invoice | granting the source selects all open invoices | party, reference, amount |
| `payable` | unpaid instalment of a purchase invoice | granting the source selects all open invoices | party, reference, amount |
<!-- /planned-change:actionable-calendar-titles -->

### Entry content

<!-- planned-change:actionable-calendar-titles -->
- **Summary:** The mapping's label, followed by the title when permitted, otherwise the party
  when permitted.
- **Description:** The other permitted details, one per line, and the ERPNext link when the
  grant permits links. It is empty when nothing is permitted.
- **Dates:** A civil date stays that date in every timezone. A clock time is read in the site's
  timezone and published as that instant.
<!-- change:actionable-calendar-titles -->
- **Summary:** Composed deterministically from the mapping's label, segment wording, and
  permitted details so each entry communicates what needs attention and whom or what it
  concerns without inventing actions or names:
  - **To-do assignments (`todo_assignment`):** Uses the permitted linked task, issue, or
    material-request title directly when present; otherwise `Project assignment: <project>` for
    a permitted linked project; otherwise `Lead follow-up: <party>` for a lead or
    `<record type>: <party>` when the permitted reference identifies the record type (falling
    back to `<label>: <party>` when reference is withheld); otherwise a truthful fallback using
    the permitted reference (`Lead follow-up: <id>`, `Project assignment: <id>`, or
    `<label>: <reference>`). Appends ` — <assignee>` whenever the assignee's approved display
    name is permitted and available (`<label> — <assignee>` when only the assignee is
    permitted, or bare `<label>` when no detail is permitted). Colliding assignment summaries
    within a mapping are distinguished using the permitted reference identifier when it
    separates them, or a deterministic ordinal ordered by opaque logical identity when no
    permitted field distinguishes same-date entries — never exposing raw to-do IDs or
    collapsing separate assignments.
  - **Tasks (`task`):** `<label>[ deadline]: <title>` (falling back to
    `<label>[ deadline] (project: <project>)` when title is withheld and project is permitted so
    the project stays recognisable as a project, or `<label>[ deadline]`), appending
    ` — <assignee>` when task assignees are permitted and resolved through the company's
    approved employee display-name policy.
  - **Other kinds:** Preserve concise `<label>[ <segment>]: <headline>` summaries using the
    first permitted detail in truthful fallback order (`title` then `party` for closures,
    projects, and appointments; `party`, `item`, then `assignee` for maintenance visits;
    `party` then `reference` for expected deliveries; `party`, `reference`, then `amount` for
    receivables and payables), falling back to `<label>[ <segment>]` when no detail is
    permitted.
- **Description:** The remaining permitted details not promoted into the summary, one per line,
  followed by the ERPNext link when the grant permits links. It is empty when nothing remains.
- **Dates:** A civil date stays that date in every timezone. A clock time is read in the site's
  timezone and published as that instant.
<!-- /planned-change:actionable-calendar-titles -->

### Lifecycle

- A moved record moves its entry. A record that is finished, cancelled, settled or no longer
  selected loses its entry after a complete scan.
- An amended document replaces the entries of the document it amends.
- A withdrawn grant stops publication and raises an alert. Entries already published stay until
  an operator cleans up that mapping, because a refused read is not evidence that records ended.

## Use cases

### UC-CC1:

```gherkin
Scenario: Employees see only the days the company chose to close
  Given a company granted named dates of one holiday list as its closures
  And that list also holds weekly days off and a public holiday on which the company works
  When the publisher reconciles the closure calendar
  Then readers see an all-day closed entry for each chosen date and none for the public holiday or the weekly days off
  And a chosen date removed from the list disappears from the calendar at the next run
```

### UC-CC2:

```gherkin
Scenario: Planners see the timeline of the project types the company selected
  Given open projects of a selected type, of another type, of another accounting company and for an employee's onboarding
  When the publisher reconciles the project calendar
  Then planners see one entry from expected start through expected end for each selected project and nothing about the others
  And a rescheduled project keeps its entry on the new dates, and a completed project loses it
```

<!-- planned-change:actionable-calendar-titles -->
### UC-CC3:

```gherkin
Scenario: Planners see planned work and deadlines of selected tasks as separate entries
  Given selected tasks planned with clock times, planned with dates only, and carrying only a deadline
  When the publisher reconciles the task calendar
  Then planners see planned work at its clock times or as whole days as it was recorded, and each deadline appears on its own date
  And completing a task removes both of its entries
```
<!-- change:actionable-calendar-titles -->
### UC-CC3:

```gherkin
Scenario: Planners see planned work and deadlines of selected tasks with actionable titles and permitted assignees
  Given selected tasks planned with clock times, planned with dates only, and carrying only a deadline, including tasks with open assignees and one without a resolved display name
  When the publisher reconciles the task calendar
  Then planners see each task's subject and permitted assignee in the rendered title, with planned work at its clock times or as whole days and each deadline on its own date
  And when task titles are withheld while projects remain permitted, each linked project stays recognisable as a project rather than appearing as a task title
  And changing a task's subject or assignee updates the existing managed entries in place without duplicates, and completing a task removes both of its entries
```
<!-- /planned-change:actionable-calendar-titles -->

<!-- planned-change:actionable-calendar-titles -->
### UC-CC4:

```gherkin
Scenario: The authorised team sees due assignments without their private text
  Given open to-dos with a due date on selected business records, and to-dos on personnel records or on no record
  When the publisher reconciles the assignment calendar
  Then the team sees each selected assignment on its due date with only the permitted details and never the to-do text
  And a closed or no longer assigned to-do loses its entry
```
<!-- change:actionable-calendar-titles -->
### UC-CC4:

```gherkin
Scenario: The authorised team sees actionable, distinguishable due assignments without private text or contact details
  Given open to-dos with a due date on differently named tasks, leads, projects, and sales orders — including an email-only lead, an assignee without an approved display name, restricted fields, same-day assignments, and to-dos on personnel records or no record
  When the publisher previews and reconciles the assignment calendar
  Then the preview and calendar show the task subject, lead follow-up name, project name, permitted assignee, or a truthful permitted fallback in each title, distinguishing every separate assignment and never exposing to-do text, private notes, email addresses, or personnel records
  And changing a linked title, reassigning, or rescheduling updates the existing managed entry in place without duplicates, repeating reconciliation changes nothing, and a closed or no longer assigned to-do loses its entry
```
<!-- /planned-change:actionable-calendar-titles -->

### UC-CC5:

```gherkin
Scenario: Readers see company appointments, each repetition on its own date, and never an absence
  Given public appointments with clock times, one of them repeating monthly on the last day of the month across a clock change
  And private events, cancelled events, events exchanged with an outside calendar, and an absence recorded as a public event
  When the publisher reconciles the appointment calendar
  Then readers see every appointment and repetition at the site's local time and none of the other events
  And moving one appointment moves only its own entry
```

### UC-CC6:

```gherkin
Scenario: Planners see each outstanding maintenance visit
  Given a submitted maintenance schedule with several visits, one of them fully completed
  When the publisher reconciles the visit calendar
  Then planners see one entry for each visit that is not fully completed
  And amending the schedule replaces its entries with the visits of the amended schedule
```

### UC-CC7:

```gherkin
Scenario: The warehouse sees goods still to arrive on the date the supplier confirmed
  Given submitted purchase orders with rows that are confirmed for different dates, partly received, fully received, or without a confirmed date
  When the publisher reconciles the delivery calendar
  Then the warehouse sees one entry per order and confirmed date while anything on that date is still to arrive
  And a moved delivery keeps its entry on the new date, and receiving or closing the order removes it
```

### UC-CC8:

```gherkin
Scenario: The finance team sees each unpaid customer instalment
  Given a submitted sales invoice in three instalments and a payment recorded without naming an instalment
  When the publisher reconciles the receivables calendar
  Then the finance team sees only the instalments the payment did not settle, each on its own due date
  And repeating the run changes nothing, and settling or cancelling the invoice removes the remaining entries
```

### UC-CC9:

```gherkin
Scenario: The finance team sees each unpaid supplier instalment and which of them are on hold
  Given submitted purchase invoices that are unpaid, held, returned and fully paid
  When the publisher reconciles the payables calendar
  Then the finance team sees the unpaid instalments, with those of the held invoice worded as on hold
  And releasing the invoice changes the wording of the same entries
```

### UC-CC10:

```gherkin
Scenario: Restricted entries reach only the readers the company authorised
  Given a receivables grant that authorises only the finance reader group
  When a mapping directs that grant to a calendar read by a wider group
  Then the publisher refuses the mapping and writes nothing to that calendar
  And narrowing the permitted details of a published grant removes those details from the existing entries at the next run
  And withdrawing the grant stops publication with an alert and leaves the other mappings running
```

### UC-CC11:

```gherkin
Scenario: An incomplete reading of one source removes nothing and does not stop the others
  Given published deliveries and projects on separate calendars
  When the site's delivery records change while the publisher is still reading them
  Then the delivery calendar keeps all its entries and the operator is alerted for that mapping only
  And the project calendar is reconciled in the same run
```

### UC-CC12:

```gherkin
Scenario: An operator retires one mapping without touching the rest
  Given one calendar holding entries of two mappings and an unrelated entry made by hand
  When the operator previews and then runs cleanup for one mapping
  Then only that mapping's entries are listed and removed
  And the entries of the other mapping and the unrelated entry remain
```

### UC-CC13:

```gherkin
Scenario: Two companies use the same release with different catalogues
  Given two companies with different sites, identities, timezones, calendars, reader groups and selected record kinds
  When each company's configuration is previewed and run with the same unchanged release
  Then the preview of each company shows exactly the entries its run then publishes
  And neither company's calendars hold anything of the other company
```

## Known caveats

- Only appointments inside a window around the current date on the site are published. Older and
  later repetitions are not on the calendar. `_EVENT_DAYS_BACK` and `_EVENT_DAYS_AHEAD` in
  `apps/site_blueprint/site_blueprint/calendar_entries.py` own the window.
- ERPNext does not record which individual reader belongs to a provider group. The company keeps
  group membership correct.
- An appointment without an end time is published with a short fixed length, which
  `_OPEN_ENDED_EVENT` in the same module owns.

## See Also

- [erpnext/spec/calendar-projection](../../../../domain/erpnext/spec/calendar-projection.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](absence-publication.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../../procedure/calendar-publisher-operations.md)
