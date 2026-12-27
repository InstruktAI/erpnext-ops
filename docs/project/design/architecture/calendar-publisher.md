---
description: Structural design for the external ERPNext calendar publisher — site source boundary, provider-independent projection engine, Google Calendar v3 adapter, separate administrative provisioner, encrypted offline OAuth custody, locking, minimal durable state, API call accounting, and guest package contract.
visibility: internal
delivered_by:
  - erpnext-calendar-publisher
---

# Calendar Publisher — Design

## Purpose

Establishes the architecture of the standalone external ERPNext calendar publisher outside
Frappe and the narrow server-side source boundary it reads from. The design keeps all
provider logic, reconciliation, scheduling, and credentials out of the Frappe site while
enforcing provable server-side denial of excluded ERPNext records and fields.

## Inputs/Outputs

### Inputs

- **ERPNext source projection v1:** Narrow GET-only endpoint
  `site_blueprint.calendar_source.list_approved_absences` authenticated as a dedicated
  non-Desk integration identity bound to one site, one accounting `Company`, and one
  allowlisted `Employee` display-name field.
- **Company publisher configuration:** Read-only JSON configuration file (`INSTRUKT_APP_CONFIG_FILE`)
  binding company key, site FQDN, HTTPS ERPNext origin, accounting company, expected source
  identity, expected display-name field, timezone, destination calendars (`owned` or
  `adopted`), expected reader groups, writer accounts, and disabled-by-default mapping rules.
- **Protected runtime credentials:** Separate credential slots supplied by the guest hosting
  layer (`INSTRUKT_APP_CREDENTIALS_DIR`) or standalone encrypted custody: `erp_api_token`,
  `google_oauth_grant` (renewable), and `ownership_key` (32-byte installation-scoped HMAC key).
- **Bounded invocation command:** One-shot CLI command (`check`, `preview`, `run`, `migrate`,
  `cleanup`, `rotate-key`) under exclusive run ownership (`INSTRUKT_APP_LOCK_HELD=1` or
  mandatory standalone nonblocking `flock` outside `INSTRUKT_APP_STATE_DIR`).

### Outputs

- **Google Calendar v3 event mutations:** Idempotent all-day event inserts, conditional
  `If-Match` updates, and conditional deletes on verified destinations with `sendUpdates=none`,
  empty attendees, disabled default reminders, and verified response read-back.
- **Rotated credential write-back:** Atomic write of refreshed offline grant payloads to
  `$INSTRUKT_APP_CREDENTIAL_UPDATES_DIR/google_oauth_grant` (or atomic encrypted envelope
  replacement in standalone mode); fails closed if a rotated refresh token has no writable
  destination.
- **Minimal durable state and bounded result JSON:** `state.json` inside `INSTRUKT_APP_STATE_DIR`
  stores only `schema_version` and earned `unresolved_cleanup` retirement mapping IDs (zero
  HR data, zero credentials, zero `*.lock` files or symlinks; never gates `check`, `preview`,
  or `run`). Bounded redacted per-run result JSON writes to `INSTRUKT_APP_RESULT_FILE`
  alongside bounded redacted operator alerts (`InstruktEventsAlertSink`).
- **Release bundle:** Immutable `.tar.gz` wheelhouse archive with `app-package.json`
  (`schema_version: 1`), hash-pinned `requirements.txt`, built wheels, and 64-hex SHA-256
  verification digest.

## Invariants

1. **Server-enforced source minimization:** Under `site_blueprint`'s `Leave Application`
   permission table (`apps/site_blueprint/site_blueprint/site_blueprint/custom/leave_application.json`),
   `Desk User` holds permlevel-0 `read` (covering all level-0 fields including `description`
   and `leave_type`) while `All` holds permlevel-1 `read`. Generic Frappe REST cannot enforce
   field-level exclusion of private leave fields under that permission model. Therefore
   `site_blueprint.calendar_source` enforces authentication-time confinement (`auth_hooks`)
   restricting the dedicated integration role solely to GET requests on
   `list_approved_absences` with empty body, no `cmd` override across query/form/JSON/
   `form_dict`, and allowlisted query parameters, rejecting generic routes, MCP, alternate
   companies, and writes fail-closed. Display-name selection is restricted to an explicit
   allowlist (`first_name`, `preferred_name`, `nickname`, `calendar_display_name`) returned in
   the source payload and checked against company configuration.
2. **Consistent snapshot pagination:** The source endpoint returns deterministic keyset pages
   ordered by document name alongside a snapshot generation digest and total count over the
   ordered eligible set. Any mid-scan mutation, cursor loop, duplicate record, or count
   mismatch invalidates the scan and blocks all deletions. Provider ACL and event scans
   likewise require a terminal `nextSyncToken` and valid entry shapes before permitting
   mutations or deletions.
3. **Civil-date exactness without invented hours:** All absence dates remain `datetime.date`
   values through projection. Inclusive `[from_date, to_date]` maps to exclusive
   `[from_date, to_date + 1 day)`. A `half_day` with `half_day_date` splits multi-day ranges
   into up to three deterministic segments (`full_before`, `partial`, `full_after`) without
   synthesizing clock times. Templates require `{display_name}`, a non-empty generic away
   label, and distinct full vs partial templates.
4. **Opaque authenticated ownership, full drift detection, and tombstone incarnations:** Each
   logical occurrence derives an opaque HMAC-SHA256 `logical_key` from installation key +
   tenant/mapping/source/segment identity (excluding dates and display text). Provider event
   IDs use Google-valid `base32hex` derived from `(logical_key, incarnation)`.
   `extendedProperties.private` carries an HMAC authentication tag bound to `(calendar_id,
   event_id, logical_key, content_hash)`. Drift checks inspect summary, dates, description,
   attendees, reminders, location, source links, attachments, conferencing data, visibility,
   transparency, and recurrence. Ambiguous inserts recover by deterministic ID lookup;
   confirmed deleted-event tombstones advance deterministically to `incarnation + 1` only
   after confirming calendar accessibility (never on ambiguous 404 after lost access);
   unowned or MAC-mismatched events are never mutated or deleted.
5. **Strict administrative/runtime separation:** Calendar discovery, adoption/creation,
   managed ACL inventory (`sync-acl` / `revoke-acl`), member subscription, and OAuth
   enrollment/revocation live in `calendar_publisher.google_admin` and
   `erpnext-calendar-provision` with separate OAuth credentials and file-based secret inputs.
   Runtime sync rejects administrative scopes, verifies authenticated principal writer
   capability against `dataOwner` and granted scopes (`calendar.events.owned` only when the
   runtime account itself is `dataOwner`; `calendar.events` when writing to an admin-owned
   calendar), and never reads conversational MCP tokens.
6. **Origin confinement and encrypted offline custody:** Every credential-bearing ERPNext and
   Google request is confined to its validated HTTPS origin (loopback allowed only for local
   synthetic emulators) with `allow_redirects=False`. Standalone offline OAuth envelopes use
   `cryptography` `AESGCM` with a separately supplied 256-bit key, fresh 96-bit nonce per
   write, and AAD binding envelope version, company key, app ID, account ID, and client ID;
   plaintext runtime grants are rejected outside protected guest tmpfs custody.
7. **Direct REST adapter and per-caller API cost accounting:** Per
   `project/erpnext-ops/adr/0006-direct-google-rest-adapter-over-discovery-client`, adapters
   use `requests` + `tenacity` exponential-jitter retries and expose per-caller `api_calls`
   counters (`source`, `oauth`, `calendar`, `admin`). Scaling cost per bounded run:
   - Disabled mappings: `0` external API calls.
   - Idle enabled run (1 mapping, `N_l` approved leaves, `N_e` calendar events, no changes):
     `ceil(N_l / page_size)` ERPNext GETs + `0..1` OAuth token refresh + `1` calendar
     metadata GET + `ceil(N_acl / 250)` ACL GETs + `ceil(N_e / 250)` event list GETs (~4–5
     calls for typical SME volumes).
   - Change run: idle cost + `1` Google write per created/updated/deleted occurrence (+`1`
     GET on `412` conflict re-read or ambiguous timeout/404 confirmation).

## Primary flows

1. **Pre-activation validation (`check`):** Load config and credentials once at the CLI seam;
   verify source positive projection (including `display_name_field`) + read-only negative
   access probes against excluded routes, other companies, and MCP (zero ERP writes); verify
   Google calendar metadata (`dataOwner`, ownership mode, timezone), paginated ACLs against
   expected reader groups, and authenticated runtime principal write/scope eligibility; exit
   `0` only if every check holds (`20` config/permission/ownership, `30` auth).
2. **Preview (`preview`):** Execute preflight and complete paginated source + provider scans;
   compute pure `ReconciliationPlan`; print operator preview (destination, audience, sanitized
   titles/dates for creates/updates/unchanged, and sanitized opaque IDs without raw provider
   text for deletions); write redacted result JSON with `state_dirty: false`; make zero
   provider mutations.
3. **Reconciliation (`run`):** Hold exclusive run lock (host-held or mandatory standalone
   lock outside `state_dir`); run complete source scan and per-mapping supervised provider
   reconciliation; apply idempotent creates, conditional `If-Match` updates (re-reading on
   `412`), and conditional deletes (only when source and provider scans are complete) with
   verified write read-back; write rotated grant if refreshed; emit bounded result JSON and
   redacted alerts.
4. **Retirement cleanup (`cleanup`):** Hold exclusive lock; scan provider events; delete only
   MAC-verified events belonging to the target tenant/mapping (or preview sanitized metadata
   with `--dry-run`); preserve unrelated events and adopted calendars; update `state.json`
   `unresolved_cleanup` for any mapping whose cleanup could not be verified.
5. **Release packaging:** Build deterministic wheelhouse `.tar.gz` via `uv build --wheel`
   plus locked hashed `requirements.txt` and `app-package.json`, compute SHA-256 digest, and
   verify archive safety, wheel metadata/entry points, hashes, and digest before activation.

## Failure modes

- **Source over-privilege or drift:** Read-only negative-access preflight probe fails closed
  with exit `20` (`permission_error`), blocking activation before any calendar write.
- **Incomplete or concurrently changing scan:** Source generation mismatch, truncation,
  duplicate record, cursor loop, or missing provider `nextSyncToken` aborts deletions and
  exits `10` (`transient`).
- **Provider outage or quota limit:** `tenacity` exponential-jitter backoff retries `429`,
  `5xx`, network errors, and Google `403` quota reasons; persistent failure isolates that
  mapping, leaves ERPNext and sibling mappings intact, emits a bounded redacted alert, and
  exits `10`.
- **Revoked OAuth grant (`invalid_grant`, `401`/`403`):** Single refresh attempt fails closed
  without deleting events, emits redacted `auth_error` alert, and exits `30`.
- **Uncertain ownership, ambiguous 404, or unexpected participants:** Reconciliation halts
  affected mapping without advancing tombstones or claiming completed deletion.
- **Incompatible or corrupt `state.json`:** `migrate` and `cleanup` fail closed with exit
  `40` (`state_error`) while normal `check`/`preview`/`run` remain independent of local
  diagnostic state.

## See Also

- [project/erpnext-ops/spec/domain/calendar-publisher](../../spec/domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../../spec/feature/calendar-publisher/absence-publication.md)
- [project/erpnext-ops/adr/0006-direct-google-rest-adapter-over-discovery-client](../../adr/0006-direct-google-rest-adapter-over-discovery-client.md)
- [project/erpnext-ops/spec/domain/site-provisioning](../../spec/domain/site-provisioning.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../procedure/calendar-publisher-operations.md)
- [erpnext/spec/calendar-projection](../../../domain/erpnext/spec/calendar-projection.md)
