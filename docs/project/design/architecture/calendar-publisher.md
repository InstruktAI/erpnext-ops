---
description: Structural design for the external ERPNext calendar publisher — site source boundary, provider-independent projection engine, Google Calendar v3 adapter, separate administrative provisioner, encrypted offline OAuth custody, locking, state, and guest package contract.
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
  non-Desk integration identity bound to one site and one accounting `Company`.
- **Company publisher configuration:** Read-only JSON configuration file (`INSTRUKT_APP_CONFIG_FILE`)
  binding company key, site FQDN, accounting company, expected source identity, timezone,
  destination calendars (`owned` or `adopted`), expected reader groups, and disabled-by-default
  mapping rules.
- **Protected runtime credentials:** Separate credential slots supplied by the guest hosting
  layer (`INSTRUKT_APP_CREDENTIALS_DIR`) or standalone encrypted custody: `erp_api_token`,
  `google_oauth_grant` (renewable), and `ownership_key` (32-byte installation-scoped HMAC key).
- **Bounded invocation command:** One-shot CLI command (`check`, `preview`, `run`, `migrate`,
  `cleanup`) under exclusive run ownership (`INSTRUKT_APP_LOCK_HELD` or standalone nonblocking
  `flock` outside `INSTRUKT_APP_STATE_DIR`).

### Outputs

- **Google Calendar v3 event mutations:** Idempotent all-day event inserts, conditional
  `If-Match` updates, and conditional deletes on verified destinations with `sendUpdates=none`,
  empty attendees, and disabled default reminders.
- **Rotated credential write-back:** Atomic write of refreshed offline grant payloads to
  `$INSTRUKT_APP_CREDENTIAL_UPDATES_DIR/google_oauth_grant` (or atomic encrypted envelope
  replacement in standalone mode).
- **Bounded atomic state and result JSON:** `state.json` inside `INSTRUKT_APP_STATE_DIR`
  (zero HR data, zero credentials, zero `*.lock` files or symlinks) and bounded redacted
  result JSON at `INSTRUKT_APP_RESULT_FILE` plus redacted alert emission.
- **Release bundle:** Immutable `.tar.gz` wheelhouse archive with `app-package.json`
  (`schema_version: 1`) and 64-hex SHA-256 verification digest.

## Invariants

1. **Server-enforced source minimization:** Generic Frappe REST cannot deny level-0
   `Leave Application` fields because Frappe grants `Desk User` to System Users while HRMS
   places `status` at permlevel 1. Therefore `site_blueprint.calendar_source` enforces
   authentication-time confinement (`auth_hooks`) restricting the dedicated integration role
   solely to GET requests on `list_approved_absences` with allowlisted parameters, rejecting
   `cmd` overrides, generic routes, MCP, other companies, and writes fail-closed.
2. **Consistent snapshot pagination:** The source endpoint returns deterministic keyset pages
   ordered by document name alongside a snapshot generation digest and total count over the
   ordered eligible set. Any mid-scan mutation, cursor loop, duplicate record, or count
   mismatch invalidates the scan and blocks all deletions.
3. **Civil-date exactness without invented hours:** All absence dates remain `datetime.date`
   values through projection. Inclusive `[from_date, to_date]` maps to exclusive
   `[from_date, to_date + 1 day)`. A `half_day` with `half_day_date` splits multi-day ranges
   into up to three deterministic segments (`full_before`, `partial`, `full_after`) without
   synthesizing clock times.
4. **Opaque authenticated ownership and tombstone incarnations:** Each logical occurrence
   derives an opaque HMAC-SHA256 `logical_key` from installation key + tenant/mapping/source/
   segment identity (excluding dates and display text). Provider event IDs use Google-valid
   `base32hex` derived from `(logical_key, incarnation)`. `extendedProperties.private` carries
   an HMAC authentication tag bound to `(calendar_id, event_id, logical_key, content_hash)`.
   Ambiguous inserts recover by deterministic ID lookup; confirmed deleted-event tombstones
   advance deterministically to `incarnation + 1`; unowned or MAC-mismatched events are never
   mutated or deleted.
5. **Strict administrative/runtime separation:** Calendar discovery, adoption/creation, and
   group ACL mutation live in `calendar_publisher.google_admin` and `erpnext-calendar-provision`
   with separate OAuth credentials. Runtime sync never holds administrative ACL-write scopes
   and never reads conversational MCP tokens.
6. **Encrypted offline custody:** Standalone offline OAuth envelopes use `cryptography`
   `AESGCM` with a separately supplied 256-bit key, fresh 96-bit nonce per write, and AAD
   binding envelope version, company key, app ID, account ID, and client ID. Under Linux guest
   hosting, `age` + host-bound keys wrap persisted slots while the runtime reads ephemeral
   `0400` tmpfs files and writes rotated grants to `INSTRUKT_APP_CREDENTIAL_UPDATES_DIR`.

## Primary flows

1. **Pre-activation validation (`check`):** Load config and credentials once at the CLI seam;
   verify source positive projection + negative-access denial probes against excluded routes,
   companies, and writes; verify Google calendar metadata (`dataOwner`, ownership mode,
   timezone) and paginated ACLs against expected reader groups; exit `0` only if every check
   holds (exit `20` on config/policy/ownership/ACL error, `30` on auth error).
2. **Preview (`preview`):** Execute preflight and complete paginated source + provider scans;
   compute pure `ReconciliationPlan`; print operator preview (destination, audience, sanitized
   titles/dates, planned actions); write redacted result JSON with `state_dirty: false`; make
   zero provider mutations.
3. **Reconciliation (`run`):** Hold exclusive run lock; run preflight + complete source and
   provider scans; apply idempotent creates (with ambiguous-write lookup and tombstone
   incarnation advance), conditional `If-Match` updates (re-reading on `412`), and conditional
   deletes (only when source scan is complete); read back material effects; atomically update
   `state.json`, write rotated grant if refreshed, emit redacted result JSON and alerts.
4. **Retirement cleanup (`cleanup`):** Hold exclusive lock; scan provider events; delete only
   MAC-verified events belonging to the target tenant/mapping (or preview with `--dry-run`);
   preserve unrelated events and adopted calendars; record unresolved `cleanup_backlog` if
   provider access is revoked.
5. **Release packaging:** Build deterministic wheelhouse `.tar.gz` with locked hashed
   `requirements.txt` and `app-package.json`, compute SHA-256 digest, and verify archive
   safety (no symlinks, absolute paths, or traversal) and digest match before activation.

## Failure modes

- **Source over-privilege or drift:** Negative-access preflight probe fails closed with exit
  `20` (`permission_error`), blocking activation before any calendar write.
- **Incomplete or concurrently changing source scan:** Source client detects generation
  mismatch, truncation, duplicate records, or cursor loop, aborts deletions, and exits `10`
  (`transient`).
- **Provider outage or rate limit:** Bounded exponential backoff with injectable clock retries
  transient `429`/`5xx`/network errors; persistent failure isolates that mapping, leaves
  ERPNext untouched, records redacted alert, and exits `10`.
- **Revoked OAuth grant (`invalid_grant`, `401`/`403`):** Single refresh attempt fails closed
  without deleting state or events, emits redacted `auth_error` alert, and exits `30`.
- **Uncertain ownership or unexpected participants on managed event:** Reconciliation halts
  affected mapping (`provider_error` / `permission_error`) without overwriting or deleting the
  ambiguous entry.
- **Corrupt or incompatible state schema:** `migrate` and `run` fail closed with exit `40`
  (`state_error`) rather than silently resetting state or performing blind cleanup.

## See Also

- [project/erpnext-ops/spec/domain/calendar-publisher](../../spec/domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../../spec/feature/calendar-publisher/absence-publication.md)
- [project/erpnext-ops/spec/domain/site-provisioning](../../spec/domain/site-provisioning.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../procedure/calendar-publisher-operations.md)
- [erpnext/spec/calendar-projection](../../../domain/erpnext/spec/calendar-projection.md)
