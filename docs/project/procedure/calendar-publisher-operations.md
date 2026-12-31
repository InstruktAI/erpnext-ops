---
description: Operational runbook for provisioning, validating, rotating credentials, upgrading, rolling back, cold-recovering, and safely retiring the external ERPNext calendar publisher.
visibility: local
---

# Calendar Publisher Operations — Procedure

## Goal

Safely provision, activate, rotate, upgrade, roll back, cold-recover, and retire a company's
external ERPNext calendar publisher without mixing administrative and runtime credentials,
leaking private HR data, or disturbing unrelated calendars, events, or MCP connections.

## Preconditions

- The company's ERPNext site runs a `site_blueprint` release providing the GET-only
  calendar source endpoints and authentication confinement
  (`project/erpnext-ops/spec/domain/site-provisioning`).
- The target Linux company guest supports the verified Instrukt guest application hosting
  contract v1 and encrypted credential custody.
- The company has approved calendar audiences, ownership choices (adopt vs create), the
  permitted employee display-name field policy, and each kind of business record to publish.
- No live operation proceeds until synthetic verification and company authorization are
  complete.

## Steps

### 1. Provision dedicated read-only ERPNext source identity

1. Under site-administrator authority (`erpnext/spec/company-layout`), create a dedicated
   non-human, non-Desk API user carrying only the `Calendar Publisher Read` role (never
   `Desk User`, `Employee`, `Company Admin`, or `System Manager`).
2. Record the site-side binding in `site_config.json` under `calendar_publisher_bindings`
   keyed by that exact user login:
   - `company`: exact ERPNext accounting `Company` name;
   - `site_fqdn`: canonical site FQDN matching `host_name` / `frappe.local.site`;
   - `display_name_field`: one allowlisted `Employee` field (`first_name`, `preferred_name`,
     `nickname`, or `calendar_display_name`).
   - `sources`: one named grant for each kind of business record the company chose to publish,
     in the form `apps/site_blueprint/README.md` gives. Take every choice from the company
     (`erpnext/spec/calendar-projection`): which records, whether a listed date is a day it
     closes, what may be shown, and who may read it. The site refuses a grant that leaves a
     choice open;
   - `absences`: `false` when this identity may not read approved absences.
3. Issue an API key/secret pair for that user and store it directly into the company guest's
   protected `erp_api_token` credential slot without printing secret values to logs or chat.
4. Keep the identity isolated from human logins, `agent-admin`, and the broader site operator.

### 2. Provision Google calendars and audience groups (administrative surface)

1. Use a dedicated company-controlled administrative Google context in a separate Cloud
   project from conversational MCP clients so future revocation stays isolated.
2. Run `erpnext-calendar-provision discover` to inspect existing company calendars by
   immutable calendar ID and `dataOwner`.
3. Either run `erpnext-calendar-provision adopt --calendar-id <id> --expected-data-owner <owner>
   --expected-timezone <tz>` on an approved existing calendar, or run
   `erpnext-calendar-provision create --summary <name> --timezone <tz>` to create a new
   secondary calendar owned by the company operational account.
4. Run `erpnext-calendar-provision sync-acl --calendar-id <id> --reader-group <group>
   --writer-account <runtime-account> --inventory-file <private-inventory.json>` to grant
   `reader` access exclusively to the company-approved audience group(s) and `writer` access
   to the dedicated runtime publisher account. `sync-acl` inventories existing rules and
   validates all desired grants before issuing any write, preserves pre-existing matching
   grants untouched, and records each newly added managed grant incrementally in
   `--inventory-file` for safe retirement.
5. Verify no unintended public, domain-wide, individual, or elevated grants exist on the
   destination calendar. Member CalendarList subscription uses `erpnext-calendar-provision
   subscribe --calendar-id <id> --member-token-file <token-file>` (or member UI action) under
   the member's own `calendar.calendarlist` grant.

### 3. Establish encrypted offline runtime authorization and ownership key

1. Generate a 32-byte installation-scoped random `ownership_key` and store it in the
   protected `ownership_key` credential slot (included in encrypted guest backup/restore).
2. Run `erpnext-calendar-provision authorize-url --client-id <id> --redirect-uri <loopback>
   --mode <owned|adopted> --state-output-file <private-state.json>` (use `--mode owned` only
   when the runtime account itself is `dataOwner`; use `--mode adopted` whenever a separate
   company admin owns the calendar and grants the runtime account `writer` access). The helper
   writes PKCE verifier and CSRF state strictly to `--state-output-file` (`0600`) and never
   prints secrets to stdout.
3. Exchange the returned authorization code using `erpnext-calendar-provision exchange-code
   --client-id <id> --client-secret-file <secret-file> --code-file <code-file>
   --pkce-state-file <private-state.json> --received-state <state>
   --expected-account <runtime-account> --company-key <company> --output-file <grant-out>
   --envelope-key-file <key-file>` (or pass `--plaintext-for-host-import` solely when feeding
   an ephemeral file straight into `hosting/guest-app.sh credential set`). The command verifies
   CSRF `state`, verified `email`/`sub` identity (`openid` + `email`), and explicit granted
   scopes before writing.
4. Never reuse or read member MCP tokens, and never grant administrative scopes to the
   runtime publisher.

### 4. Stage release, configure disabled mappings, validate, preview, and activate

1. Verify the immutable publisher `.tar.gz` wheelhouse release archive against its
   operator-approved 64-hex SHA-256 digest and `app-package.json` manifest before staging.
2. Author the company publisher JSON config (`schema_version: 1`) with required fields:
   `company_key`, `site_fqdn`, `erpnext_base_url` (HTTPS bound to `site_fqdn`),
   `accounting_company`, `expected_source_user`, `expected_display_name_field` (explicitly
   required, never defaulted), `timezone`, `expected_google_account`, and `mappings[]`
   (each starting with `enabled: false`, `mapping_id`, `kind: "approved_absence"`,
   `destination` with `calendar_id`, `audience`, `ownership_mode`, `expected_data_owner`,
   `expected_reader_groups`, `expected_writer_accounts`, `allowed_owner_accounts`, plus
   allowlisted `away_label` and `partial_day_label` enums).
   A mapping of a granted source sets `kind` to the granted kind, `source` to the grant's name
   and `label` to one of the wordings `LABELS_BY_KIND` lists for that kind
   (`apps/calendar_publisher/calendar_publisher/models.py`). Its `expected_reader_groups` must
   all appear in the grant. Give financial entries and assignments a calendar of their own unless every
   reader of a shared one is authorised for them.
3. Run `erpnext-calendar-publisher check` under the guest supervisor (or standalone exclusive
   lock with encrypted envelope key) to prove:
   - ERPNext site/company/user/display-name-field binding and read-only negative-access
     denial of excluded routes, other companies, and MCP (without issuing ERP writes);
   - Google calendar ownership, expected audience ACLs, authenticated runtime principal
     writer access and required scope match, and healthy runtime credentials;
   - Valid sanitized summary policy and clean state directory.
<!-- planned-change:actionable-calendar-titles -->
4. Run `erpnext-calendar-publisher preview` and confirm destination, audience, sanitized
   titles/dates, and planned changes with the company organizer.
5. Enable the approved mapping in company configuration, run initial backfill via
   `erpnext-calendar-publisher run`, and verify effective member subscription, reader-only
   visibility on real desktop/mobile clients, and absence of private fields.
6. Add one kind at a time: grant it, add its mapping disabled, run `check` and `preview`, let the
   company confirm the entries, then enable it.
<!-- change:actionable-calendar-titles -->
4. Run `erpnext-calendar-publisher preview` and confirm with the company organizer that
   destination, audience, dates, links, and planned changes are correct, that privacy
   boundaries hold, and that every actual rendered title is immediately useful — telling a
   reader at a glance what needs attention and whom or what it concerns without opening the
   event to decode a record type or ID (`erpnext/spec/calendar-projection`).
5. Enable the approved mapping in company configuration, run initial backfill via
   `erpnext-calendar-publisher run`, and verify effective member subscription, reader-only
   visibility on real desktop/mobile clients, and absence of private fields.
6. Add one kind at a time: grant it, add its mapping disabled, run `check` and `preview`, let the
   company confirm the rendered entries for title usefulness, correctness, and privacy, then
   enable it.
<!-- /planned-change:actionable-calendar-titles -->
7. Before changing the calendar, kind or `mapping_id` of a published mapping, and after
   withdrawing its grant, remove its entries with
   `erpnext-calendar-publisher cleanup --mapping <mapping_id>`, first with `--dry-run`. The
   publisher recognises its entries by these three values, so entries left behind stay on the
   calendar. The mapping must still be in the configuration, with its old values. A mapping
   whose grant is gone leaves the configuration after that, since `check` reads disabled
   mappings too.

### 5. Credential and ownership-key rotation

1. **Google OAuth rotation:** Because Google token revocation invalidates grants for an
   account across clients in the same Cloud project:
   - **Same-project rotation (default):** Quiesce scheduled runs under the exclusive lock;
     revoke the superseded grant FIRST via `erpnext-calendar-provision revoke` and confirm
     HTTP `200` confirmation; immediately authorize the replacement grant via Step 3, store
     it in `google_oauth_grant`, and verify with `check` and `run` before resuming the timer.
   - **Zero-downtime rotation:** Authorize the replacement grant under a separate Cloud
     project or dedicated account, verify with `check` and `run`, then revoke the superseded
     grant and confirm HTTP `200`.
2. **ERPNext API token rotation:** Generate a replacement API key/secret on the dedicated
   integration user, store it in `erp_api_token`, verify with `check`, and remove the old
   secret.
3. **Standalone envelope key rotation:** Under exclusive lock, run
   `erpnext-calendar-publisher rotate-key --envelope-key-file <old> --new-envelope-key-file
   <new>` to atomically re-encrypt the offline grant under the new key before retiring the
   old key.
4. **Ownership key preservation:** Retain `ownership_key` across upgrades and restore it on
   migration; replacing it invalidates existing ownership tags and requires explicit
   re-adoption or cleanup first.

### 6. Upgrade, rollback, and cold recovery

<!-- planned-change:actionable-calendar-titles -->
1. **Upgrade:** Verify the new release SHA-256 and `min_rollback_state_version`; stage
   without activating; quiesce the running timer and acquire the exclusive lock; run `migrate`
   and `check`; switch active release and confirm one clean `run`.
2. **Rollback:** If validation or post-switch reconciliation fails and state schema version
   remains compatible (`>= min_rollback_state_version`), quiesce under exclusive lock, switch
   back to the prior verified release, and confirm `check` + `run`. A release refuses mapping
   kinds it does not know: before switching back to one, clean up those mappings (Step 4.7) and
   take them out of the configuration.
<!-- change:actionable-calendar-titles -->
1. **Upgrade:** Verify the new release SHA-256 and `min_rollback_state_version`; stage
   without activating; quiesce the running timer and acquire the exclusive lock; run `migrate`,
   `check`, and an organizer-reviewed `preview` (confirming that every actual rendered title is
   immediately useful — showing what needs attention and whom or what it concerns per
   `erpnext/spec/calendar-projection` — alongside correctness of dates, descriptions, links,
   audiences, and privacy); switch active release and confirm one clean `run` followed by a
   repeat `run` showing zero changes. When enabling newly permitted
   site-side grant details (`title`, `party`, `project` on `todo_assignment`; `assignee` on
   `task`), deploy the bench image (`site_blueprint >= 0.4.0`) and publisher (`>= 0.3.0`)
   before expanding `site_config.json` grants — the two binaries may upgrade in either order
   while existing grants stay unchanged — wait up to one minute for Frappe's site-config cache
   to refresh, preserve existing `mapping_id`, `calendar_id`, and `ownership_key` values so
   managed entries update in place without duplicates, and run `check` and `preview` (reviewing
   rendered title usefulness, correctness, and privacy) before reconciling.
2. **Rollback:** If validation or post-switch reconciliation fails and state schema version
   remains compatible (`>= min_rollback_state_version`), quiesce under exclusive lock, switch
   back to the prior verified release, and confirm `check` + `run`. Before downgrading a site
   below `site_blueprint 0.4.0`, remove any newly added grant details (`title`, `party`,
   `project` on `todo_assignment`; `assignee` on `task`) from `site_config.json`, wait up to
   one minute, and reconcile once so the prior site release accepts the grant and previously
   disclosed details are narrowed cleanly. A release refuses mapping kinds it does not know:
   before switching back to one, clean up those mappings (Step 4.7) and take them out of the
   configuration.
<!-- /planned-change:actionable-calendar-titles -->
3. **Cold recovery:** Restore config, credentials, and `ownership_key` from encrypted backup
   into a clean state directory; run `check` then `run`. Normal reconciliation does not
   depend on local `state.json`; the publisher reconstructs ownership from authenticated
   `extendedProperties.private` tags across complete provider scans before creating any event,
   producing zero duplicates and preserving unrelated events.

### 7. Safe retirement

1. Disable scheduled activation and quiesce the publisher under exclusive lock.
2. Run `erpnext-calendar-publisher cleanup --dry-run` to review owned entries scheduled for
   removal (sanitized date ranges and opaque event IDs only); confirm unrelated entries and
   adopted calendars are excluded.
3. Execute `erpnext-calendar-publisher cleanup` to delete only MAC-verified publisher-owned
   entries. If provider access was already revoked or a destination cannot be verified, the
   publisher preserves the unresolved mapping IDs in `state.json` (`unresolved_cleanup`) for
   operator follow-up rather than claiming clean removal.
4. Remove only unchanged publisher-managed ACL grants using
   `erpnext-calendar-provision revoke-acl --calendar-id <id> --inventory-file <inv.json>`,
   preserving adopted calendars, pre-existing grants, and any externally altered grants.
   `revoke-acl` fails closed if `--inventory-file` or the target calendar's record is missing
   so uncertain retirement never claims completion.
5. Revoke the runtime Google OAuth grant (`erpnext-calendar-provision revoke`, confirming
   HTTP `200`), disable/remove the dedicated ERPNext integration user's API credentials,
   retire the guest application deployment, and verify denied access alongside continued
   operation of any independent MCP connection.

## Outputs

- Verified, audience-isolated, one-way publication running under bounded exclusive
  supervision, or cleanly retired installation with preserved adopted calendars, pre-existing
  grants, and unrelated entries.

## Recovery

- **`check` exits `20` (config/permission/ownership failure):** Keep the mapping disabled;
  inspect which binding, negative-access probe, or ACL/scope invariant failed; repair site or
  Google permissions before re-running `check`.
- **`run` exits `10` (transient outage or incomplete scan):**
  - If the failure occurred during source scan or provider scan (incomplete scan / generation
    mismatch / missing terminal `nextSyncToken`), zero deletions were performed on that
    mapping (`metrics.deleted == 0` when all mappings aborted at scan).
  - If an installation runs multiple enabled mappings and an earlier mapping succeeded before
    a later mapping hit a transient outage, `status` is `partial` and `metrics` reflects
    confirmed mutations already committed on the healthy mapping; allow scheduled retry or
    trigger a manual recovery run once the affected upstream recovers.
- **`run` or `cleanup` exits `30` (revoked authorization):** Re-authorize the runtime
  publisher grant via Step 3 and verify with `check` before resuming (or complete cleanup
  under Step 7).
- **`migrate` or `cleanup` exits `40` (state schema or corruption error):** Do not delete
  `state.json` blindly when `unresolved_cleanup` may hold pending retirement work; inspect
  or restore `state.json` from backup, or run cold recovery (Step 6.3) using the intact
  `ownership_key`.

## See Also

- [project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue](../spec/feature/calendar-publisher/calendar-catalogue.md)
- [project/erpnext-ops/spec/domain/calendar-publisher](../spec/domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../spec/feature/calendar-publisher/absence-publication.md)
- [project/erpnext-ops/design/architecture/calendar-publisher](../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/spec/domain/site-provisioning](../spec/domain/site-provisioning.md)
- [erpnext/spec/company-layout](../../domain/erpnext/spec/company-layout.md)
- [erpnext/spec/calendar-projection](../../domain/erpnext/spec/calendar-projection.md)
