---
description: Operational runbook for provisioning, validating, rotating credentials, upgrading, rolling back, cold-recovering, and safely retiring the external ERPNext calendar publisher.
visibility: local
delivered_by:
  - erpnext-calendar-publisher
---

# Calendar Publisher Operations — Procedure

## Goal

Safely provision, activate, rotate, upgrade, roll back, cold-recover, and retire a company's
external ERPNext calendar publisher without mixing administrative and runtime credentials,
leaking private HR data, or disturbing unrelated calendars, events, or MCP connections.

## Preconditions

- The company's ERPNext site runs a `site_blueprint` release providing the GET-only
  approved-absence projection endpoint and authentication confinement
  (`project/erpnext-ops/spec/domain/site-provisioning`).
- The target Linux company guest supports the verified guest application lifecycle contract
  and encrypted credential custody (`company-guest-application-lifecycle` in Instrukt).
- The company has approved calendar audiences, ownership choices (adopt vs create), and the
  permitted employee display-name field policy.
- No live operation proceeds until synthetic verification and company authorization are
  complete.

## Steps

### 1. Provision dedicated read-only ERPNext source identity

1. Under site-administrator authority (`erpnext/spec/company-layout`), create a dedicated
   non-human, non-Desk API user carrying only the `Calendar Publisher Read` role (never
   `Desk User`, `Employee`, `Company Admin`, or `System Manager`).
2. Record the site-side binding pairing that integration user with the exact accounting
   `Company` and the company-approved `Employee` display-name field policy.
3. Issue an API key/secret pair for that user and store it directly into the company guest's
   protected `erp_api_token` credential slot without printing secret values to logs or chat.
4. Keep the identity isolated from human logins, `agent-admin`, and the broader site operator.

### 2. Provision Google calendars and audience groups (administrative surface)

1. Use a dedicated company-controlled administrative Google context in a separate Cloud
   project from conversational MCP clients so future revocation stays isolated.
2. Run `erpnext-calendar-provision discover` to inspect existing company calendars by
   immutable calendar ID and `dataOwner`.
3. Either `adopt` an approved existing calendar by exact immutable ID or `create` a new
   secondary calendar owned by the company operational account.
4. Run `erpnext-calendar-provision sync-acl` to grant `reader` access exclusively to the
   company-approved audience group(s) and `writer` access to the dedicated runtime publisher
   account, recording managed grants for later retirement.
5. Verify no unintended public, domain-wide, individual, or elevated grants exist on the
   destination calendar.

### 3. Establish encrypted offline runtime authorization and ownership key

1. Generate a 32-byte installation-scoped random `ownership_key` and store it in the
   protected `ownership_key` credential slot (included in encrypted guest backup/restore).
2. Run the interactive loopback PKCE authorization-code helper (`erpnext-calendar-provision
   authorize-url` / `exchange-code`) using the dedicated runtime publisher OAuth client
   requesting offline access, verify the authenticated Google account subject/email matches
   the configured operational publisher identity, and confirm a refresh token was issued.
3. Deliver the resulting offline grant directly into the protected renewable
   `google_oauth_grant` credential slot (encrypted via guest `age` custody or standalone
   `AESGCM` envelope with separately held key). Never reuse or read member MCP tokens.

### 4. Stage release, validate, preview, and activate

1. Verify the immutable publisher `.tar.gz` release archive against its operator-approved
   64-hex SHA-256 digest and `app-package.json` manifest before staging.
2. Place the company configuration with all mappings set to `enabled: false` initially.
3. Run `erpnext-calendar-publisher check` under the guest supervisor to prove:
   - ERPNext site/company/user binding and negative-access denial of excluded records,
     excluded fields, alternate companies, MCP, and writes;
   - Google calendar ownership, expected audience ACLs, and healthy runtime credentials;
   - Valid sanitized summary policy and state compatibility.
4. Run `erpnext-calendar-publisher preview` and confirm destination, audience, sanitized
   titles/dates, and planned changes with the company organizer.
5. Enable the approved mapping in company configuration, run initial backfill via
   `erpnext-calendar-publisher run`, and verify effective member subscription, reader-only
   visibility on desktop/mobile, and absence of private fields.

### 5. Credential and ownership-key rotation

1. **Google OAuth rotation:** Pause scheduled runs under exclusive lock; authorize a
   replacement grant for the verified runtime account; store it in `google_oauth_grant`; run
   `check` and `run`; then revoke the superseded grant via `erpnext-calendar-provision revoke`.
2. **ERPNext API token rotation:** Generate a replacement API key/secret on the dedicated
   integration user, store it in `erp_api_token`, verify with `check`, and remove the old
   secret.
3. **Standalone envelope key rotation:** Under exclusive lock, run
   `erpnext-calendar-publisher rotate-key` to atomically re-encrypt the offline grant under
   the new key before retiring the old key.
4. **Ownership key preservation:** Retain `ownership_key` across upgrades and restore it on
   migration; replacing it invalidates existing ownership tags and requires explicit
   re-adoption or cleanup first.

### 6. Upgrade, rollback, and cold recovery

1. **Upgrade:** Verify the new release SHA-256 and `min_rollback_state_version`; stage
   without activating; quiesce the running timer and acquire the exclusive lock; run `migrate`
   and `check`; switch active release and confirm one clean `run`.
2. **Rollback:** If validation or post-switch reconciliation fails and state schema version
   remains compatible (`>= min_rollback_state_version`), quiesce under exclusive lock, switch
   back to the prior verified release, and confirm `check` + `run`.
3. **Cold recovery:** Restore config, credentials, and `ownership_key` from encrypted backup
   into a clean state directory; run `check` then `run`. The publisher reconstructs ownership
   from authenticated `extendedProperties.private` tags across complete provider scans before
   creating any event, producing zero duplicates and preserving unrelated events.

### 7. Safe retirement

1. Disable scheduled activation and quiesce the publisher under exclusive lock.
2. Run `erpnext-calendar-publisher cleanup --dry-run` to review owned entries scheduled for
   removal; confirm unrelated entries and adopted calendars are excluded.
3. Execute `erpnext-calendar-publisher cleanup` to delete only MAC-verified publisher-owned
   entries. If provider access was already revoked, preserve the reported unresolved
   `cleanup_backlog` evidence for operator follow-up rather than claiming clean removal.
4. Remove managed ACL grants using the administrative context while preserving adopted
   calendars and pre-existing grants.
5. Revoke the runtime Google OAuth grant, disable/remove the dedicated ERPNext integration
   user's API credentials, retire the guest application deployment, and verify denied access
   alongside continued operation of any independent MCP connection.

## Outputs

- Verified, audience-isolated, one-way absence publication running under bounded exclusive
  supervision, or cleanly retired installation with preserved adopted calendars and unrelated
  entries.

## Recovery

- **`check` exits `20` (config/permission/ownership failure):** Keep the mapping disabled;
  inspect which binding, negative-access probe, or ACL invariant failed; repair site or
  Google permissions before re-running `check`.
- **`run` exits `10` (transient outage or incomplete scan):** Zero deletions were performed;
  inspect redacted health state and alert class; allow scheduled retry or trigger manual
  recovery run once upstream recovers.
- **`run` exits `30` (revoked authorization):** Re-authorize the runtime publisher grant via
  Step 3 and verify with `check` before resuming.
- **`run` or `migrate` exits `40` (state schema or corruption error):** Do not clear state
  blindly; restore `state.json` from backup or run cold recovery (Step 6.3) using the intact
  `ownership_key`.

## See Also

- [project/erpnext-ops/spec/domain/calendar-publisher](../spec/domain/calendar-publisher.md)
- [project/erpnext-ops/spec/feature/calendar-publisher/absence-publication](../spec/feature/calendar-publisher/absence-publication.md)
- [project/erpnext-ops/design/architecture/calendar-publisher](../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/spec/domain/site-provisioning](../spec/domain/site-provisioning.md)
- [erpnext/spec/company-layout](../../domain/erpnext/spec/company-layout.md)
- [erpnext/spec/calendar-projection](../../domain/erpnext/spec/calendar-projection.md)
