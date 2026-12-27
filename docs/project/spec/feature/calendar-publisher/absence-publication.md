---
description: External approved-absence calendar publication — pre-activation checks, preview, sanitized projection, paginated reconciliation, idempotent recovery, outage isolation, administrative provisioning, retirement cleanup, multi-company isolation, and audience lifecycle acceptance.
visibility: internal
delivered_by:
  - erpnext-calendar-publisher
---

# Absence Publication — Spec

## What it is

Defines the externally observable behavior of the standalone ERPNext calendar publisher for
its approved-absence mapping. It specifies what operators, company administrators, and
calendar readers experience across validation, preview, ongoing reconciliation, failure
handling, administrative calendar provisioning, credential rotation, safe retirement,
multi-company reuse, and audience access lifecycle.

Server-side ERPNext source confinement is specified in
`project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`; domain
absence semantics live in `erpnext/spec/calendar-projection`.

## Canonical fields

### Activation, validation, and preview

- **Disabled by default:** New mappings start disabled and perform zero provider writes until
  explicitly enabled after passing pre-activation checks.
- **Pre-activation gate:** Validation proves site and accounting-company binding, dedicated
  read-only source identity, negative-access denial of excluded ERPNext records and fields,
  destination calendar ownership, expected audience group permissions without overbroad
  grants, valid sanitized summary policy, and healthy offline provider credentials.
- **Non-mutating preview:** Preview reports destination calendar, audience, sanitized event
  titles and dates, and planned creates, updates, deletions, and unchanged entries without
  mutating the calendar provider or advancing durable state.

### Sanitized projection and reconciliation

- **Approved absences only:** Projects submitted, approved leave applications for the bound
  accounting company with approved display name, generic away wording, exclusive provider end
  dates for inclusive civil days, and distinct partial-day entries without invented hours;
  excludes reasons, leave types, participants, reminders, links, invitations, open/rejected
  leave, and fallback public events while leaving hours workflows untouched.
- **Safe paginated reconciliation:** Completes paginated source and provider inventories
  before mutating; reconciles backfill, rescheduling, amendments, cancellation, and lost
  approval; never infers deletion when any scan is incomplete, truncated, or invalidated by
  concurrent source changes.
- **Idempotent recovery and drift repair:** Recovers from ambiguous insert failures without
  duplicates, advances deterministically past provider deleted-event tombstones, repairs
  managed-field drift using conditional writes, reconstructs ownership on cold state loss,
  stops on uncertain ownership, and preserves all unrelated calendar entries.

### Isolation, administration, and retirement

- **Failure isolation and redacted reporting:** Provider outages, revoked grants, and lock
  contention leave ERPNext untouched, isolate unaffected mappings, persist rotated refresh
  grants safely, and emit redacted results/alerts free of HR details, event titles, raw
  provider payloads, and secrets.
- **Administrative separation:** Calendar discovery, adoption or creation, audience group ACL
  management, and OAuth/key rotation operate through a separate administrative boundary from
  unattended runtime publication and optional conversational MCP access.
- **Safe retirement:** Authorized cleanup removes only publisher-owned entries, preserves
  unrelated events and adopted calendars, and records unresolved cleanup backlog when provider
  access is already revoked.
- **Multi-company reuse and audience lifecycle:** One unchanged integrity-verified release
  serves multiple isolated companies with distinct mappings, identities, calendars, audiences,
  and timezones; synthetic audience acceptance verifies enrollment/subscription, reader-only
  visibility of sanitized desktop/mobile all-day payloads, role changes, and offboarding.

## Use cases

### UC-CP1:

```gherkin
Scenario: Operator validates bindings, negative source access, calendar ownership, and audience permissions before activation
  Given a company publisher configuration with its absence mapping disabled by default
  And a dedicated read-only ERPNext integration identity and a Google Calendar destination with configured audience permissions
  When the operator runs pre-activation validation against valid bindings and also against misconfigured, over-privileged, or overbroad-audience setups
  Then validation passes only when site binding, company binding, negative source-access denial, calendar ownership, audience permissions, and sanitized summary policy all hold
  And validation stops with a non-retryable configuration or authorization failure on any uncertainty without mutating the destination calendar
```

### UC-CP2:

```gherkin
Scenario: Operator previews destination, audience, sanitized absence content, and planned calendar changes without mutating the provider
  Given a validated company publisher configuration with approved absences in ERPNext and existing entries in the destination calendar
  When the operator runs preview
  Then the preview shows the destination calendar, audience, sanitized absence titles and dates, and exact planned creates, updates, deletions, and unchanged entries
  And no calendar event is created, modified, or deleted and durable state does not advance
```

### UC-CP3:

```gherkin
Scenario: Company organizer sees submitted approved full-day and partial-day absences with exclusive end dates while private fields and fallback events stay excluded
  Given submitted approved single-day, multi-day, leap-day, daylight-saving-spanning, and partial-day leave applications carrying private reasons and leave types alongside open leave, rejected leave, and fallback public events
  When the operator reconciles the enabled absence mapping
  Then only submitted approved leave applications appear as ordinary all-day entries with approved display names, generic away wording, exclusive end dates, and split partial-day markers without invented hours
  And reasons, leave types, participants, default reminders, links, invitations, open or rejected leave, and fallback events are excluded while ERPNext records remain untouched
```

### UC-CP4:

```gherkin
Scenario: Company organizer sees rescheduled, amended, cancelled, and unapproved absences reconciled across paginated scans without deletions on incomplete scans
  Given approved absences spanning multiple source and provider pages alongside an existing projected absence that is rescheduled, amended, cancelled, or loses approval
  When the operator runs complete paginated reconciliation and later encounters an incomplete or concurrently changing source scan
  Then complete scans backfill new absences, update rescheduled entries, replace amended entries, and remove cancelled or unapproved absences
  And an incomplete or invalidated scan refuses all deletions and reports a retryable incomplete-scan failure
```

### UC-CP5:

```gherkin
Scenario: Operator recovers from an ambiguous event insert failure without creating duplicate calendar entries
  Given an enabled absence mapping whose destination calendar holds unrelated manual events
  When an event insert fails ambiguously after the provider already stored the entry and reconciliation retries
  Then the retry locates the stored occurrence by deterministic ID and verified ownership metadata without creating duplicates
  And every unrelated calendar entry remains unmodified
```

### UC-CP6:

```gherkin
Scenario: Operator observes redacted failure alerts and sibling-mapping isolation when a destination calendar suffers a provider outage
  Given an active company publisher installation with a failing destination mapping configured ahead of a healthy sibling mapping
  When the operator runs bounded reconciliation and also exercises a failing external alert command
  Then the transient outage isolates the failing mapping while the healthy sibling mapping completes reconciliation and ERPNext remains untouched
  And the operator observes redacted per-mapping alert metadata, per-caller API counts, and explicit alert-delivery failure counts without exposing names, titles, payloads, or credentials
```

### UC-CP7:

```gherkin
Scenario: Operator manages calendar discovery, adoption or creation, audience group access, credential rotation, and key re-encryption separately from runtime publication
  Given an administrative Google Calendar context distinct from the runtime publisher grant and any conversational MCP token
  When the operator discovers calendars, adopts an existing calendar or creates a company-owned calendar, synchronizes audience group reader grants, rotates credentials, and re-encrypts offline grants under a new key
  Then administrative operations establish exact calendar ownership and audience permissions without granting administrative authority to runtime publication or touching independent MCP tokens
  And rotated grants and re-encrypted envelopes authenticate subsequent runtime runs cleanly
```

### UC-CP8:

```gherkin
Scenario: Operator safely retires a mapping or installation by removing only publisher-owned entries and preserving adopted calendars
  Given an adopted destination calendar holding both publisher-owned absence entries and unrelated company events
  When the operator runs authorized retirement cleanup both while provider access is active and when provider access has already been revoked
  Then active cleanup deletes only publisher-owned entries while preserving all unrelated events and the adopted calendar itself
  And revoked-access cleanup records an explicit unresolved cleanup backlog without claiming completion
```

### UC-CP9:

```gherkin
Scenario: Unchanged integrity-verified publisher release operates across two isolated synthetic companies with distinct configurations
  Given one immutable SHA-256-verified publisher release archive installed into two isolated synthetic companies with different sites, accounting companies, identities, destination calendars, audiences, summary policies, and timezones
  When both companies validate, preview, and reconcile their own approved absences using the same unchanged release
  Then each company publishes only its own sanitized absences to its own audience-controlled calendar with isolated state, locks, and credentials
  And neither company can observe, overwrite, or leak into the other company's calendars or state
```

### UC-CP10:

```gherkin
Scenario: Synthetic audience lifecycle verifies member enrollment, reader-only sanitized visibility, role changes, and effective offboarding
  Given two audience-controlled calendars backed by distinct directory groups with sanitized all-day absence entries
  When a synthetic member enrolls in an audience group and subscribes to the calendar, checks desktop and mobile reader payloads and attempts a write, changes roles to another audience, and is later offboarded
  Then enrolled members read sanitized all-day payloads without private fields and are refused calendar writes
  And role changes and offboarding immediately reflect in effective reader access across the respective audience calendars
```

### UC-CP11:

```gherkin
Scenario: Operator performs cold recovery after losing local state without duplicating published absences or modifying unrelated entries
  Given a destination calendar already holding published managed absences alongside unrelated company events and an empty or corrupt local state directory
  When the operator runs bounded reconciliation with the intact installation ownership key
  Then the publisher reconstructs ownership from authenticated provider metadata without creating duplicates or altering unrelated events
```

### UC-CP12:

```gherkin
Scenario: Operator retains uninterrupted access across rotated refresh grants under encrypted standalone custody
  Given a company publisher installation operating under encrypted standalone custody with its separate decryption key
  When Google rotates the offline refresh token during a bounded run
  Then standalone custody atomically re-encrypts the replacement grant in place without writing plaintext so subsequent runs authenticate cleanly with the rotated grant
```

### UC-CP13:

```gherkin
Scenario: Operator's concurrent invocation stops cleanly when another run already holds the exclusive lock
  Given a company publisher installation with qualifying approved absences, a rotating refresh token, durable state, and an active run holding the default standalone exclusive lock outside state_dir
  When the operator starts a second overlapping invocation
  Then the overlapping run exits immediately with retryable contention status without performing ERP or Google calls or mutating credentials, state, or destination calendars
```

### UC-CP14:

```gherkin
Scenario: Operator repairs external managed-event drift including injected forbidden fields across conditional write conflicts
  Given a destination calendar containing unrelated manual events alongside a published managed absence entry
  When an external editor injects disallowed links, attachments, or conferencing data and updates the entry concurrently during repair
  Then reconciliation re-reads after the conditional HTTP 412 conflict, strips all forbidden fields, confirms clean content on read-back, and preserves every unrelated event
```

### UC-CP15:

```gherkin
Scenario: Operator republishes a reappearing absence cleanly past a provider deleted-event tombstone
  Given an approved absence whose earlier managed event was cancelled and left a provider deleted-event tombstone
  When the same logical absence reappears as approved in ERPNext and reconciliation runs
  Then the publisher deterministically advances past the tombstone incarnation and publishes a clean entry without touching unrelated events
```

### UC-CP16:

```gherkin
Scenario: Operator receives a non-retryable authorization failure when the runtime Google OAuth grant is revoked
  Given a company publisher installation whose runtime Google OAuth grant has been revoked
  When the operator runs bounded reconciliation
  Then reconciliation stops with non-retryable exit status 30 and redacted auth_error output without mutating ERPNext or destination calendars
```

### UC-CP17:

```gherkin
Scenario: Operator persists rotated renewable Google OAuth grants to the protected hosted update slot without writing to durable state
  Given a company publisher installation running under a guest supervisor with host-held lock and a writable tmpfs credential updates directory
  When Google rotates the offline refresh token during a bounded run
  Then the publisher atomically writes the rotated renewable grant payload to the protected credential updates directory without leaking credentials into state or result output
```

## Known caveats

- Synthetic acceptance verifies reader-visible Google Calendar v3 all-day payload structure
  and effective group ACL access; actual Google Calendar desktop/mobile client rendering and
  push propagation require real-client verification during later authorized company rollout.

## See Also

- [project/erpnext-ops/spec/domain/calendar-publisher](../../domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning](../site-provisioning/access-profile-provisioning.md)
- [project/erpnext-ops/design/architecture/calendar-publisher](../../../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../../procedure/calendar-publisher-operations.md)
- [erpnext/spec/calendar-projection](../../../../domain/erpnext/spec/calendar-projection.md)
