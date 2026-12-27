---
description: Structural design for the external ERPNext calendar publisher — site source boundary, provider-independent projection engine, maintained Google Calendar v3 and OAuth SDK adapters, separate administrative provisioner, encrypted offline custody, locking, minimal durable state, API call accounting, and guest package contract.
visibility: internal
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
<!-- planned:erpnext-calendar-catalogue -->
- **ERPNext granted sources v1:** The sibling endpoint
  `site_blueprint.calendar_entries.list_calendar_entries` returns the entries of one source the
  binding grants to that identity. The site applies the selection, company scope, details and
  links of the grant; the publisher receives finished entries (stable key, dates or site-local
  clock times, permitted details) with the granted kind, reader groups and site timezone.
<!-- /planned:erpnext-calendar-catalogue -->
<!-- planned-change:erpnext-calendar-catalogue -->
- **Company publisher configuration:** Read-only JSON configuration file (`INSTRUKT_APP_CONFIG_FILE`)
  binding company key, site FQDN, HTTPS ERPNext origin, accounting company, expected source
  identity, explicit required `expected_display_name_field`, timezone, destination calendars
  (`owned` or `adopted`), expected reader groups, writer accounts, closed `away_label` /
  `partial_day_label` enums, and disabled-by-default mapping rules.
<!-- change:erpnext-calendar-catalogue -->
- **Company publisher configuration:** Read-only JSON configuration file (`INSTRUKT_APP_CONFIG_FILE`)
  binding company key, site FQDN, HTTPS ERPNext origin, accounting company, expected source
  identity, explicit required `expected_display_name_field`, timezone, destination calendars
  (`owned` or `adopted`), expected reader groups, writer accounts, closed label enums,
  and disabled-by-default mapping rules. A mapping of a granted source names the source and a
  label; selection, details and links are not publisher settings.
<!-- /planned-change:erpnext-calendar-catalogue -->
- **Protected runtime credentials:** Separate credential slots supplied by the guest hosting
  layer (`INSTRUKT_APP_CREDENTIALS_DIR`) or standalone encrypted custody: `erp_api_token`,
  `google_oauth_grant` (renewable), and `ownership_key` (32-byte installation-scoped HMAC key).
- **Bounded invocation command:** One-shot CLI command (`check`, `preview`, `run`, `migrate`,
  `cleanup`, `rotate-key`) under exclusive run ownership (`INSTRUKT_APP_LOCK_HELD=1` or
  mandatory standalone nonblocking `flock` outside `INSTRUKT_APP_STATE_DIR`).

### Outputs

<!-- planned-change:erpnext-calendar-catalogue -->
- **Google Calendar v3 event mutations:** Idempotent all-day event inserts, conditional
  `If-Match` updates (`sendUpdates=none`, `conferenceDataVersion=1`,
  `supportsAttachments=true`), and conditional deletes via `google-api-python-client` with
  empty attendees, disabled default reminders, and full clean-content read-back verification.
<!-- change:erpnext-calendar-catalogue -->
- **Google Calendar v3 event mutations:** Idempotent all-day or clock-time event inserts, conditional
  `If-Match` updates (`sendUpdates=none`, `conferenceDataVersion=1`,
  `supportsAttachments=true`), and conditional deletes via `google-api-python-client` with
  empty attendees, disabled default reminders, and full clean-content read-back verification.
<!-- /planned-change:erpnext-calendar-catalogue -->
- **Rotated credential write-back:** Hosted mode (`INSTRUKT_APP_LOCK_HELD=1`) atomically
  writes refreshed grant payloads to `$INSTRUKT_APP_CREDENTIAL_UPDATES_DIR/google_oauth_grant`;
  standalone mode (`INSTRUKT_APP_LOCK_HELD!=1`) atomically re-encrypts the active encrypted
  grant envelope in place (never writing plaintext to updates dir). Persistence occurs BEFORE
  caching the transient access token and fails closed if no writable destination exists.
- **Minimal durable state, bounded result JSON, and observable alerts:** `state.json` inside
  `INSTRUKT_APP_STATE_DIR` stores only `schema_version` and earned `unresolved_cleanup`
  retirement mapping IDs (never gating `check`, `preview`, or `run`). Bounded redacted
  per-run result JSON writes to `INSTRUKT_APP_RESULT_FILE`; non-preview CLI stdout emits the
  redacted operational summary (`result`, `alerts`, `alert_delivery_errors`, `api_calls`,
  `auth_health`), and alerts write structured redacted logfmt to stderr or `instrukt events
  alert` (with stderr fallback marking `alert_delivery_failed=true` on failure).
- **Release bundle:** Cache-independent deterministic `.tar.gz` wheelhouse archive built
  from `pyproject.toml` with `app-package.json` (`schema_version: 1`), hash-pinned
  `requirements.txt`, complete transitive runtime dependency wheels, and 64-hex SHA-256
  verification digest.

## Invariants

1. **Server-enforced source minimization and framework-faithful confinement:** Under
   `site_blueprint`'s `Leave Application` permission table
   (`apps/site_blueprint/site_blueprint/site_blueprint/custom/leave_application.json`),
   `Desk User` holds permlevel-0 `read` (covering level-0 fields including `description` and
   `leave_type`) while `All` holds permlevel-1 `read`. Generic Frappe REST cannot enforce
   field-level exclusion under that permission table. `site_blueprint.calendar_source`
   therefore enforces authentication-time confinement (`auth_hooks`) restricting the
   dedicated integration role solely to GET requests on `list_approved_absences` with empty
   body, zero client-supplied `cmd` overrides across query/form/JSON/`form_dict`, and
   allowlisted query parameters. Inside the whitelisted endpoint itself, Frappe's RPC
   dispatcher has populated `form_dict['cmd'] = PROJECTION_METHOD`, which the post-dispatch
   guard admits solely when `cmd` is absent from client query args and equals
   `PROJECTION_METHOD`. Display-name selection is restricted to an explicit allowlist
   (`first_name`, `preferred_name`, `nickname`, `calendar_display_name`) returned in the
   source payload and matched against explicit company configuration.
2. **Consistent snapshot pagination:** The source endpoint returns deterministic keyset pages
   ordered by document name alongside a snapshot generation digest and total count over the
   ordered eligible set. Any mid-scan mutation, cursor loop, duplicate record, or count
   mismatch invalidates the scan and blocks all deletions. Provider ACL and event scans
   likewise require a terminal `nextSyncToken` and valid entry shapes before permitting
   mutations or deletions.
3. **Civil-date exactness and closed label vocabulary:** All absence dates remain
   `datetime.date` values through projection. Inclusive `[from_date, to_date]` maps to
   exclusive `[from_date, to_date + 1 day)`. A `half_day` with `half_day_date` splits
   multi-day ranges into up to three deterministic segments (`full_before`, `partial`,
   `full_after`) without synthesizing clock times. Summaries compose `{display_name}` with
   closed `AwayLabel` and `PartialDayLabel` enums, guaranteeing generic away wording and
   unambiguous partial-day distinction without free-text heuristics.
4. **Opaque authenticated ownership, full drift repair, and tombstone incarnations:** Each
   logical occurrence derives an opaque HMAC-SHA256 `logical_key` from installation key +
   tenant/mapping/source/segment identity (excluding dates and display text). Provider event
   IDs use Google-valid `base32hex` derived from `(logical_key, incarnation)`.
   `extendedProperties.private` carries an HMAC authentication tag bound to `(calendar_id,
   event_id, logical_key, content_hash)`. Drift checks and write read-back verification
   confirm summary, dates, description, attendees, reminders, location, source links,
   attachments, conferencing data, visibility (`default`), transparency (`opaque`), and
   recurrence. Updates pass `conferenceDataVersion=1` and `supportsAttachments=true` so
   Google clears injected attachments and conferencing data; any remaining forbidden field
   in write read-back or conflict recovery halts the mapping with `ProviderUncertaintyError`.
5. **Strict administrative/runtime separation:** Calendar discovery, adoption/creation,
   pre-validated incremental managed ACL inventory (`sync-acl` / `revoke-acl`), member
   subscription, and OAuth enrollment/revocation live in `calendar_publisher.google_admin`
   and `erpnext-calendar-provision` with separate OAuth credentials and file-based secret
   inputs. Runtime sync rejects administrative scopes, verifies authenticated principal
   writer capability against `dataOwner` and granted scopes (`calendar.events.owned` only
   when the runtime account itself is `dataOwner`; `calendar.events` for writer access on
   admin-owned or adopted calendars), and never reads conversational MCP tokens.
6. **Per-endpoint origin confinement and encrypted offline custody:** Every credential-bearing
   ERPNext request is bound to its HTTPS `site_fqdn`, and every Google request is bound to
   its exact endpoint HTTPS host (`www.googleapis.com`, `oauth2.googleapis.com`,
   `accounts.google.com`, `openidconnect.googleapis.com`) with redirects disabled. Loopback
   HTTP is forbidden in production and enabled only with explicit
   `ERPNEXT_CALENDAR_PUBLISHER_SYNTHETIC_LOOPBACK=1` for RFC 2606 `.invalid`/`.test`
   synthetic runs.
   Standalone offline OAuth envelopes use `cryptography` `AESGCM` with a separately supplied
   256-bit key, fresh 96-bit nonce per write, and AAD binding envelope version, company key,
   app ID, account ID, and client ID.
7. **Maintained Google SDKs, retry policy, and observable per-caller API costs:** Google
   OAuth uses `google-auth` (`Credentials`) and `google-auth-oauthlib` (`Flow` PKCE S256);
   Google Calendar v3 runtime and administrative adapters use `google-api-python-client`
   (`static_discovery=True`) over an authorized `httplib2` transport with
   `follow_redirects=False`; transient retries use `tenacity` exponential-jitter backoff.
   Every CLI invocation (including `preview` and failed administrative commands) surfaces
   measured per-caller `api_calls` (`source`, `oauth`, `calendar`, `admin`). Full-page
   lower-bound scaling estimates per bounded run (actual provider page counts may be higher
   because Google Calendar pagination may return short or empty intermediate pages, so
   operators inspect measured `api_calls`):
   - Disabled mappings: `0` external API calls.
<!-- planned-change:erpnext-calendar-catalogue -->
   - Idle enabled run (1 mapping, `N_l` approved leaves, `N_acl` ACL rules, `N_e` calendar
     events, no changes): `max(1, ceil(N_l / page_size))` ERPNext GETs + `0..1` OAuth token
     refresh + `1` calendar metadata GET + `>= max(1, ceil(N_acl / 250))` ACL GETs +
     `>= max(1, ceil(N_e / 250))` event list GETs (~4–5 calls for typical SME volumes,
     including empty inventories, when Google returns full pages).
<!-- change:erpnext-calendar-catalogue -->
   - Idle enabled run (1 mapping, `N_l` approved leaves, `N_acl` ACL rules, `N_e` calendar
     events, no changes): `max(1, ceil(N_l / page_size))` ERPNext GETs + `0..1` OAuth token
     refresh + `1` calendar metadata GET + `>= max(1, ceil(N_acl / 250))` ACL GETs +
     `>= max(1, ceil(N_e / 250))` event list GETs (~4–5 calls for typical SME volumes,
     including empty inventories, when Google returns full pages).
   - Each further enabled mapping of a granted source adds `max(1, ceil(entries / page_size))`
     ERPNext GETs and its own calendar metadata, ACL and event reads. All approved-absence
     mappings share one absence read.
<!-- /planned-change:erpnext-calendar-catalogue -->
   - Change run: idle cost + `1` Google write per created/updated/deleted occurrence (+`1`
     GET on `412` conflict re-read or ambiguous timeout/404 confirmation).
<!-- planned:erpnext-calendar-catalogue -->
8. **Selection on the site, presentation in the publisher:** The rules that decide which record
   becomes an entry (`erpnext/spec/calendar-projection`) run beside the records, because
   filtering outside the site would first have to export what must stay in. Labels, wording,
   identity, timezone conversion and destinations stay in the publisher, so a second calendar
   provider reuses the same source unchanged. The generation digest of a granted source also
   covers its kind, reader groups and timezone, so a grant changed during a scan invalidates
   that scan.
<!-- /planned:erpnext-calendar-catalogue -->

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
   full clean-content read-back verification; persist rotated grant safely before caching
   access tokens; emit bounded result JSON, observable CLI summary, and redacted alerts.
4. **Retirement cleanup (`cleanup`):** Hold exclusive lock; scan provider events; delete only
   MAC-verified events belonging to the target tenant/mapping (or preview sanitized metadata
   with `--dry-run`); preserve unrelated events and adopted calendars; update `state.json`
   `unresolved_cleanup` for any mapping whose cleanup could not be verified.
5. **Release packaging:** Build deterministic PEP 427 wheel directly from `pyproject.toml`
   plus complete transitive dependency wheelhouse, locked hashed `requirements.txt`, and
   `app-package.json`; compute SHA-256 digest; verify archive safety, primary wheel version
   and entry points, hashes, complete transitive `Requires-Dist` closure, and digest before
   activation.

## Failure modes

- **Source over-privilege or drift:** Read-only negative-access preflight probe fails closed
  with exit `20` (`permission_error`), blocking activation before any calendar write.
- **Incomplete or concurrently changing scan:** Source generation mismatch, truncation,
  duplicate record, cursor loop, or missing provider `nextSyncToken` aborts deletions and
  exits `10` (`transient`).
<!-- planned:erpnext-calendar-catalogue -->
- **Refused or withdrawn source:** The mappings that publish it fail with an alert and keep their
  entries, since a refusal does not show that records ended; the others are reconciled in the
  same run. An operator removes the remaining entries with a cleanup of that mapping.
<!-- /planned:erpnext-calendar-catalogue -->
- **Provider outage or quota limit:** `tenacity` exponential-jitter backoff retries `429`,
  `5xx`, network errors, and Google `403` quota reasons; persistent failure isolates that
  mapping, leaves ERPNext and sibling mappings intact, emits an observable redacted alert,
  and exits `10`.
- **Revoked OAuth grant (`invalid_grant`, `401`/`403`):** Single refresh attempt fails closed
  without deleting events, emits redacted `auth_error` alert, and exits `30`.
- **Uncertain ownership, lingering forbidden fields, or ambiguous 404:** Reconciliation halts
  affected mapping without advancing tombstones or claiming completed repair/deletion.
- **Incompatible or corrupt `state.json`:** `migrate` and `cleanup` fail closed with exit
  `40` (`state_error`) while normal `check`/`preview`/`run` remain independent of local
  diagnostic state.

## See Also

- [project/erpnext-ops/adr/0007-official-google-python-sdk-for-calendar-publisher](../../adr/0007-official-google-python-sdk-for-calendar-publisher.md)
- [project/erpnext-ops/spec/domain/calendar-publisher](../../spec/domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../../spec/feature/calendar-publisher/absence-publication.md)
<!-- planned:erpnext-calendar-catalogue -->
- [project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue](../../spec/feature/calendar-publisher/calendar-catalogue.md)
<!-- /planned:erpnext-calendar-catalogue -->
- [project/erpnext-ops/spec/domain/site-provisioning](../../spec/domain/site-provisioning.md)
- [project/erpnext-ops/procedure/calendar-publisher-operations](../../procedure/calendar-publisher-operations.md)
- [erpnext/spec/calendar-projection](../../../domain/erpnext/spec/calendar-projection.md)
