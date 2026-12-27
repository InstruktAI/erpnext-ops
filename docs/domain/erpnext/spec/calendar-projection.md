---
description: Provider-independent ERPNext calendar projection contract — authoritative one-way outward publication of approved absences, disabled-by-default mappings, audience isolation, civil-date semantics, and privacy exclusions.
visibility: internal
delivered_by:
  - erpnext-calendar-publisher
---

# Calendar Projection — Spec

## What it is

Defines the provider-independent ERPNext rules for projecting authoritative business records
one way to audience-controlled external calendars outside the tenant site. ERPNext remains
the sole system of record; external calendars are read-only projections for their audiences
and never write back into ERPNext (`erpnext/policy/operating-disciplines`).

Mappings default to disabled and require explicit company configuration, audience selection,
and verified access before activation. The initial projection covers submitted, approved
leave requests (`erpnext/procedure/record-absence`) while preserving existing absence
recording and automatic-hours workflows unchanged.

## Canonical fields

### Authority and direction

- **One-way outward projection:** Code outside the tenant site reads minimized authoritative
  records from ERPNext and reconciles them to configured external calendars without involving
  an AI agent. Optional conversational MCP calendar access remains separately authorized.
- **Disabled by default:** Every mapping starts disabled and activates only after the company
  confirms destination calendar ownership, audience permissions, approved display-name policy,
  and sanitized preview output.
- **Audience-controlled destinations:** Distinct visibility audiences map to separate
  calendars whose provider permissions enforce who may read each calendar. Sensitive records
  never enter a broader audience's calendar.
- **Fail closed on uncertainty:** Missing display names, invalid date ranges, identity or
  company mismatches, uncertain calendar ownership, unexpected audience permissions, or
  incomplete source scans halt affected publication rather than publishing partial data or
  inferring deletions.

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

### Civil-date and partial-day semantics

- **Inclusive to exclusive conversion:** ERPNext stores inclusive civil start and end dates.
  External all-day projections preserve inclusive days through exclusive provider end dates
  (one calendar day after the final inclusive day) using civil dates without UTC midnight
  conversion, preserving single-day, multi-day, leap-day, and daylight-saving boundaries.
- **Partial days without invented hours:** When an approved leave marks a half day on a date
  within its range, that date projects as a distinct generic partial-day all-day entry
  without inventing morning, afternoon, or clock hours. A multi-day leave containing a half
  day splits around that date into contiguous full-day and partial-day segments.
- **Lifecycle reflection:** Rescheduling, amendments (which create a new leave record while
  cancelling the prior one), cancellation, and loss of approval propagate to the destination
  calendar after a complete authoritative scan, removing obsolete entries while preserving
  unrelated entries on the destination calendar.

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
- [erpnext/spec/access-profiles](access-profiles.md)
