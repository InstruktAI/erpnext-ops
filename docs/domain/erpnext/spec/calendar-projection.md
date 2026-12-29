---
description: Provider-independent ERPNext calendar projection contract — which approved absences and which granted closures, projects, tasks, to-dos, appointments, visits, deliveries and invoices leave ERPNext for an outside calendar, on which dates, for whom, and what never does.
visibility: internal
---

# Calendar Projection — Spec

## What it is

Defines the provider-independent ERPNext rules for projecting authoritative business records
one way to audience-controlled external calendars outside the tenant site. ERPNext remains
the sole system of record; external calendars are read-only projections for their audiences
and never write back into ERPNext (`erpnext/policy/operating-disciplines`).

Mappings default to disabled and require explicit company configuration, audience selection,
and verified access before activation. The projection covers submitted, approved leave
requests (`erpnext/procedure/record-absence`) and nine kinds of business records a company can
grant. Recording absences and automatic hours work the same with or without it.

## Canonical fields

### Authority and direction

- **One-way outward projection:** Code outside the tenant site reads minimized authoritative
  records from ERPNext and reconciles them to configured external calendars without involving
  an AI agent. Optional conversational MCP calendar access remains separately authorized.
- **Disabled by default:** Every mapping starts disabled and activates only after the company
  confirms destination calendar ownership, audience permissions, approved display-name policy,
  the granted sources, and sanitized preview output.
- **Audience-controlled destinations:** Distinct visibility audiences map to separate
  calendars whose provider permissions enforce who may read each calendar. Sensitive records
  never enter a broader audience's calendar.
- **Fail closed on uncertainty:** Missing display names, invalid date ranges, identity or
  company mismatches, uncertain calendar ownership, unexpected audience permissions, or
  incomplete source scans halt affected publication rather than publishing partial data or
  inferring deletions.
- **Refusal is not an ending:** A source the site refuses to read says nothing about its
  records. Its published entries stay until an operator removes them.

### Approved absence source contract

- **Qualifying records:** Only submitted (`docstatus = 1`) and approved (`status = Approved`)
  `Leave Application` records belonging to the bound accounting `Company` with a linked
  `Employee` in the same accounting `Company`.
- **Excluded records:** Draft, open, submitted-rejected, and cancelled leave requests, records
  from other accounting companies, and fallback public `Event` entries created when leave
  tracking is unavailable (`erpnext/procedure/record-absence`).
- **Permitted published content:** Only the employee's approved display name (resolved through
  the company's explicitly configured display-name policy, never silently defaulting to a
  private field), a generic away label, and dates.
- **Excluded content:** Leave type, absence reason, description, attachments, contact details,
  attendees or participants, calendar invitations, reminders, conferencing data, and ERPNext
  links.

### Granted business records

A company grants each kind separately. A grant names the selected records, the details and the
link that may leave ERPNext, and the reader groups they may reach. Without a grant nothing of
that kind is readable. Where ERPNext leaves a convention open, the grant must state the
company's choice; there is no silent default.

| Kind | Published while | On |
|---|---|---|
| Closure | the date is on a holiday list the company selected, and the company closes on it | that date, or half of it |
| Project timeline | the project is open and active, of a selected type | expected start through expected end |
| Task | the task is unfinished, of a selected type, and not a group or template | its planned work, its deadline, or both |
| To-do | it is open, has a due date and an assignee, and belongs to a selected type of record | its due date |
| Appointment | the event is public and open, of a selected category | each repetition on its own date |
| Maintenance visit | its schedule is submitted and the visit is not fully completed | the scheduled date |
| Expected delivery | the submitted order is still open and goods for that date are still to arrive | the date the supplier confirmed |
| Receivable | the submitted sales invoice has an unpaid instalment | that instalment's due date |
| Payable | the submitted purchase invoice has an unpaid instalment; on hold is said so | that instalment's due date |

- **A holiday is not a closure:** A date on a holiday list tells that a day off exists, not that
  the company closes. The company names its closing dates, or states that it closes on every
  date of the list. Weekly days off are never closures.
- **Required is not confirmed:** The date an order is required by is the company's wish. It is
  published only when the company chose so, and then worded as required.
- **Company scope:** A record counts only when it, or the business record it is linked to,
  belongs to the bound accounting `Company`. An appointment without such a link counts only
  when the company chose so on a site with one accounting `Company`.
- **Personnel stays inside:** Projects and tasks made for a person who joins or leaves, whatever
  is linked to them, and appointments linked to an `Employee` are never published. An absence
  recorded as an event (`erpnext/procedure/record-absence`) is not an appointment.
- **Events owned elsewhere:** Private events and events exchanged with an outside calendar stay
  out, so a calendar never receives its own entries back.
- **Unpaid is what ERPNext still shows open:** A payment that names an instalment settles that
  one. Any other settlement counts towards the oldest instalments first.
<!-- planned-change:calendar-task-crew-and-work-site -->
- **Permitted content:** A generic label for the kind, plus only the details and link the grant
  permits. To-do text, event descriptions, notes, contact details and hold reasons never leave
  ERPNext.
<!-- change:calendar-task-crew-and-work-site -->
- **Permitted content:** A generic label for the kind, plus only the details and link the grant
  permits. To-do text, event descriptions, notes, contact details, street addresses and hold
  reasons never leave ERPNext.
- **Who is expected where:** Planned work can show the crew and the work site recorded on its
  task (`erpnext/procedure/schedule-work`), each only when the grant permits it. The crew is
  shown by the company's approved display names and the work site by the town of its address.
  A deadline shows neither, because it says nothing about attendance. The person responsible
  for a task, the assignee of a to-do, the members of a project, the customer's address and
  recorded hours or locations are never shown as crew or work site. Work whose crew or work
  site is not recorded is shown without it.
- **A crew is shown whole or not at all:** A crew member without an approved display name, or
  on the staff of another accounting `Company`, halts that source, so that an incomplete crew
  is never read as the full one.
<!-- /planned-change:calendar-task-crew-and-work-site -->
- **Restricted readers:** Financial entries and assignments reach only a calendar whose readers
  are all authorised by the grant.
- **Identity follows the record:** Moving a record moves its entry. An amended document is a new
  record, so its entries replace those of the document it amends.

### Civil-date and partial-day semantics

- **Inclusive to exclusive conversion:** ERPNext stores inclusive civil start and end dates.
  External all-day projections preserve inclusive days through exclusive provider end dates
  (one calendar day after the final inclusive day) using civil dates without UTC midnight
  conversion, preserving single-day, multi-day, leap-day, and daylight-saving boundaries.
<!-- planned-change:calendar-task-crew-and-work-site -->
- **Clock times only where both were planned:** Planned work or an appointment with a start and
  an end time is published as those instants in the site's timezone. A date alone stays a whole
  day. An instalment, delivery, deadline or due date is always a whole day.
<!-- change:calendar-task-crew-and-work-site -->
- **Clock times only where both were planned:** Planned work or an appointment with a start and
  an end time is published as those instants in the site's timezone. A date alone stays a whole
  day. An instalment, delivery, deadline or due date is always a whole day.
- **One interval, one entry:** A task is one interval from its start to its end. Work with a
  pause, another crew or another place in between is recorded as several tasks, and each has
  an entry of its own that moves, changes and ends by itself.
<!-- /planned-change:calendar-task-crew-and-work-site -->
- **Partial days without invented hours:** When an approved leave marks a half day on a date
  within its range, that date projects as a distinct generic partial-day all-day entry
  without inventing morning, afternoon, or clock hours. A multi-day leave containing a half
  day splits around that date into contiguous full-day and partial-day segments.
- **Lifecycle reflection:** Rescheduling, amendments (which create a new record while cancelling
  the prior one), completion, settlement, cancellation, and loss of approval or selection
  propagate to the destination calendar after a complete authoritative scan, removing obsolete
  entries while preserving unrelated entries on the destination calendar.

## Known caveats

- External calendar reminders are controlled per reader in some calendar providers; disabling
  default reminders on created events does not override a reader's own calendar notification
  settings.
- Automatic hours recognition continues reading native ERPNext records and fallback public
  `Event` entries untouched; external calendar projection neither creates nor modifies
  Frappe `Event` records.

## See Also

- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
- [erpnext/procedure/record-absence](../procedure/record-absence.md)
<!-- planned:calendar-task-crew-and-work-site -->
- [erpnext/procedure/schedule-work](../procedure/schedule-work.md)
<!-- /planned:calendar-task-crew-and-work-site -->
- [erpnext/spec/access-profiles](access-profiles.md)
