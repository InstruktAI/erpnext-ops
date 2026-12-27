---
description: Domain model, ownership boundary, and invariants for the calendar-publisher bounded context delivering the standalone external ERPNext calendar publisher and Google Calendar adapter.
visibility: internal
---

# Calendar Publisher — Spec

## What it is

Owns the independently versioned, integrity-verifiable external company application
(`apps/calendar_publisher/`) that projects authoritative ERPNext records one way to
audience-controlled external calendars outside Frappe. It delivers provider-independent
projection and reconciliation rules, the dedicated ERPNext read-only source client, the
Google Calendar v3 runtime adapter, a separate administrative calendar provisioning and OAuth
helper, encrypted-at-rest offline credential custody, bounded exclusive execution, atomic
redacted health state, redacted alert emission, and platform-compatible release bundle
packaging.

It does not own tenant site access provisioning (`project/erpnext-ops/spec/domain/site-provisioning`),
domain-level absence recording rules (`erpnext/procedure/record-absence`), or platform guest
installation, OS-level scheduling, backup/restore infrastructure, and shared company
onboarding (`ops/` and `company/` procedures in Instrukt).

## Canonical fields

### Publisher Installation (Aggregate)

- **Root entity:** Company-scoped publisher configuration and release bundle.
- **Contained entities and value objects:**
  - Release manifest declaring package identity, semantic version, SHA-256 artifact integrity,
    supported Python runtime, command surface, state schema compatibility, and declared
    credential slots.
  - Tenant binding linking company key, canonical ERPNext site FQDN, accounting `Company`,
    expected dedicated read-only integration identity, IANA timezone, and expected Google
    publisher account.
<!-- planned-change:erpnext-calendar-catalogue -->
  - Audience-controlled calendar bindings (`owned` or `adopted` calendar ID, logical audience,
    expected reader groups) and disabled-by-default projection mappings with allowlisted
    sanitized summary templates.
<!-- change:erpnext-calendar-catalogue -->
  - Audience-controlled calendar bindings (`owned` or `adopted` calendar ID, logical audience,
    expected reader groups) and disabled-by-default projection mappings, each naming one source
    (approved absences or a source the company granted on its site) and one allowlisted label.
<!-- /planned-change:erpnext-calendar-catalogue -->
  - Installation-scoped ownership HMAC key and encrypted offline provider authorization.
  - Minimal earned durable state (`state.json` storing only schema version and unresolved
    retirement cleanup mappings) alongside bounded redacted per-run results
    (`INSTRUKT_APP_RESULT_FILE`) and redacted operator alerts without business identifiers or
    secrets.
- **Identifier:** Company key paired with mapping and destination calendar binding.
- **Invariants:**
  - **One-way ERPNext authority:** Publication never writes to ERPNext and never creates
    intermediate Frappe `Event` records (`erpnext/spec/calendar-projection`).
  - **Disabled by default and fail-closed:** Every mapping defaults to disabled; any
    uncertainty in binding, source completeness, calendar ownership, audience ACLs, or event
    ownership halts affected publication without deleting or overwriting uncertain entries.
<!-- planned:erpnext-calendar-catalogue -->
  - **The site grants, the publisher follows:** Which records, details and links leave ERPNext,
    and for which reader groups, is decided by the grant on the site. A mapping can only narrow
    it, and a destination read by anyone the grant does not name is refused.
  - **Failure stays with its source:** A source that is refused or changes while it is read
    concerns only the mappings that publish it. An unreachable site or a rejected login stops
    the whole run before any calendar is touched.
<!-- /planned:erpnext-calendar-catalogue -->
  - **Strict administrative/runtime separation:** Calendar discovery, adoption/creation, and
    group ACL mutation live in a separate administrative entry point and credential context,
    isolated from unattended runtime event publication and independently authorized MCP
    connections.
  - **No deletion from incomplete scans:** Obsolete managed events are deleted only after
    complete, generation-consistent paginated source and provider inventories confirm absence.
  - **Unrelated resource preservation:** Events lacking valid authenticated ownership metadata
    for the current installation and mapping, as well as adopted calendars and pre-existing
    external grants, remain untouched during reconciliation and retirement cleanup.
- **Lifecycle:** Packaged as an integrity-verifiable release bundle, validated and previewed
  before activation, invoked as bounded exclusive one-shot runs, migrated/rolled back within
  declared state schema compatibility, and retired via owned-entry cleanup and revocation
  (`project/erpnext-ops/design/architecture/calendar-publisher`).

### Domain events emitted

- Redacted operator health/failure alerts emitted through the configured alert sink (or
  bounded result JSON consumed by the platform guest supervisor), carrying failure class,
  logical integration scope, freshness, retryability, and recovery guidance with zero HR
  details, event titles, raw provider payloads, or credentials.

### Domain events consumed

- Bounded one-shot invocation commands (`check`, `preview`, `run`, `migrate`, `cleanup`) from
  the platform guest supervisor or operator CLI.

## Ubiquitous language

- **Calendar publisher:** The standalone external application outside Frappe that reconciles
  authoritative ERPNext projections to configured external calendars without an AI agent.
- **Audience-controlled calendar:** A dedicated external calendar whose provider ACL restricts
  visibility to an explicitly configured reader group for one audience.
- **Adopted calendar:** A pre-existing company calendar selected by immutable provider ID
  whose unrelated events and calendar container are preserved across publication and
  retirement.
- **Managed occurrence:** A single projected calendar entry derived deterministically from an
  authoritative source record and segment role, carrying opaque installation-bound identity
  and authenticated ownership metadata.
- **Incarnation:** A deterministic provider event ID sequence derived for one logical
  occurrence when a previously deleted provider event leaves a permanent tombstone ID.
<!-- planned:erpnext-calendar-catalogue -->
- **Source grant:** The company's permission, recorded in the publisher identity's binding on the
  site, to publish one selection of one kind of business record to named reader groups.
<!-- /planned:erpnext-calendar-catalogue -->
- **Pre-activation check:** The read-only verification proving source identity/company
  binding, negative-access denial of excluded records and fields, calendar ownership,
  audience ACLs, and credential health before enabling publication.

## Ownership boundary

<!-- planned-change:erpnext-calendar-catalogue -->
- **Owns:** `apps/calendar_publisher/` runtime and administrative CLI packages, release bundle
  and integrity verification tooling, ERPNext source projection client, provider-independent
  absence projection and reconciliation engine, Google Calendar v3 runtime and administrative
  adapters, encrypted offline OAuth envelope and PKCE flow helpers, bounded atomic health
  checkpoint, redacted alert formatting, and synthetic acceptance test suites.
<!-- change:erpnext-calendar-catalogue -->
- **Owns:** `apps/calendar_publisher/` runtime and administrative CLI packages, release bundle
  and integrity verification tooling, ERPNext source projection client, provider-independent
  projection and reconciliation engine, Google Calendar v3 runtime and administrative
  adapters, encrypted offline OAuth envelope and PKCE flow helpers, bounded atomic health
  checkpoint, redacted alert formatting, and synthetic acceptance test suites.
<!-- /planned-change:erpnext-calendar-catalogue -->
- **Does not own:** Server-side Frappe authentication hooks and the `site_blueprint`
  projection endpoint (`project/erpnext-ops/spec/domain/site-provisioning`); ERPNext absence
  recording doctrine (`erpnext/procedure/record-absence`); guest VM OS supervision, `age`/host
  credential encryption, guest backup/restore, fleet stale-run monitoring, or shared company
  onboarding (owned by the Instrukt guest application hosting contract v1).
- **Published contracts:**
  - Versioned `app-package.json` (`schema_version: 1`) wheelhouse archive verified by SHA-256
    digest, implementing the guest application command, exit-code, credential-update, state,
    and bounded result-file contract.
<!-- planned-change:erpnext-calendar-catalogue -->
  - Behavioral guarantees specified in
    `project/erpnext-ops/spec/feature/calendar-publisher/absence-publication`.
<!-- change:erpnext-calendar-catalogue -->
  - Behavioral guarantees specified in
    `project/erpnext-ops/spec/feature/calendar-publisher/absence-publication` and
    `project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue`.
<!-- /planned-change:erpnext-calendar-catalogue -->
  - Operational runbook in `project/erpnext-ops/procedure/calendar-publisher-operations`.
- **Allowed dependencies:**
<!-- planned-change:erpnext-calendar-catalogue -->
  - `project/erpnext-ops/spec/domain/site-provisioning` GET-only approved-absence source
    contract v1 (`customer-supplier`).
<!-- change:erpnext-calendar-catalogue -->
  - `project/erpnext-ops/spec/domain/site-provisioning` GET-only calendar source contract v1
    (`customer-supplier`).
<!-- /planned-change:erpnext-calendar-catalogue -->
  - `erpnext/spec/calendar-projection` provider-independent projection rules
    (`customer-supplier`).
  - Google Calendar API v3 and Google OAuth 2.0 HTTPS endpoints (`conformist`).
  - Instrukt guest application hosting contract v1 (`open-host-service`).
- **Implementation roots:** `apps/calendar_publisher/`, `tests/calendar_publisher/`,
  `tools/tasks.py`.

## Event subjects and origins

This context emits no domain events into Frappe and consumes no agent subscriptions. It
exchanges bounded invocation results and redacted failure classifications across the guest
application execution boundary.

## Use cases

- `project/erpnext-ops/spec/feature/calendar-publisher/absence-publication`: Pre-activation
  validation, preview, sanitized approved-absence projection, paginated reconciliation,
  idempotent recovery and drift repair, outage isolation and observable redacted alerts,
  separate administrative provisioning and rotation, safe retirement cleanup, multi-company
  isolation on an unchanged release, synthetic audience lifecycle acceptance, cold state
  recovery, grant rotation/revocation custody, and concurrent lock contention (`UC-CP1`
  through `UC-CP13`).
<!-- planned:erpnext-calendar-catalogue -->
- `project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue`: Closures, project
  timelines, tasks, to-dos, appointments, maintenance visits, expected deliveries, receivables
  and payables from company-granted sources, their authorised audiences, isolation between
  sources, cleanup of one mapping, and two companies on an unchanged release (`UC-CC1` through
  `UC-CC13`).
<!-- /planned:erpnext-calendar-catalogue -->

## Governing designs and decisions

- `project/erpnext-ops/design/architecture/calendar-publisher`: Package layout, source/provider
  adapters (`google-api-python-client`, `google-auth`, `google-auth-oauthlib`, `tenacity`),
  civil-date and half-day splitting, HMAC-SHA256 logical identity and tombstone incarnations,
  `AESGCM` encrypted offline OAuth envelope, locking, minimal state, observable redacted
  alerts and per-caller API counts, and guest interface integration.
- `project/erpnext-ops/procedure/calendar-publisher-operations`: Provisioning, rotation,
  rollback, cold recovery, and retirement operational runbook.

## Context map position

<!-- planned-change:erpnext-calendar-catalogue -->
- `project/erpnext-ops/spec/domain/site-provisioning` — `customer-supplier`: supplies the
  server-enforced GET-only minimized approved-absence source boundary on the tenant site.
<!-- change:erpnext-calendar-catalogue -->
- `project/erpnext-ops/spec/domain/site-provisioning` — `customer-supplier`: supplies the
  server-enforced GET-only minimized source boundary on the tenant site, for approved absences
  and for the business records a company grants.
<!-- /planned-change:erpnext-calendar-catalogue -->
- `erpnext` domain doctrine (`erpnext/spec/calendar-projection`,
  `erpnext/spec/company-layout`, `erpnext/procedure/record-absence`) — `customer-supplier`:
  defines authoritative business semantics and privacy exclusions realized by the publisher.
- Instrukt guest application hosting contract v1 — `customer-supplier`: supplies guest
  installation, exclusive host locking, `age` credential custody/write-back, backup/restore,
  and supervisor alerting; the publisher remains independently testable and runnable via the
  exact same CLI and environment seam.

## See Also

- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../feature/calendar-publisher/absence-publication.md)
<!-- planned:erpnext-calendar-catalogue -->
- [project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue](../feature/calendar-publisher/calendar-catalogue.md)
<!-- /planned:erpnext-calendar-catalogue -->
- [project/erpnext-ops/design/architecture/calendar-publisher](../../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../procedure/calendar-publisher-operations.md)
- [project/erpnext-ops/spec/domain/site-provisioning](site-provisioning.md)
- [erpnext/spec/calendar-projection](../../../domain/erpnext/spec/calendar-projection.md)
- [erpnext/spec/company-layout](../../../domain/erpnext/spec/company-layout.md)
