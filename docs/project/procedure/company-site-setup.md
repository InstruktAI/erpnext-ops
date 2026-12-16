---
description: Set a company up on its newly created ERPNext site — the setup wizard and Company record, outgoing mail, system settings, posting defaults, access profiles, Frappe MCP and OAuth discovery, instrukt MCP server registration, and the dedicated agent-admin identity.
---

# Company Site Setup — Procedure

## Goal

A company is operable on its own ERPNext site: the Company record, outgoing mail, system
settings, posting defaults, and Frappe MCP/OAuth discovery settings are configured on the
site; the site's MCP server (`https://<company>.erpnext.instrukt.ai/api/v2/mcp`) is
registered in `instrukt` for per-person canonical-email sign-in (`speaker_login: sign-in`);
and a dedicated `agent-admin` identity performs explicit site administration without
exposing the bootstrap `Administrator` identity.

## Preconditions

- The company's site exists and answers at its FQDN (for instrukt-hosted sites,
  `<company>.erpnext.instrukt.ai`), and its bootstrap `Administrator` credentials are
  reachable through the approved secret channel (`project/erpnext-ops/procedure/create-site`).
- The company key (`<company>`) and required company details are known, and the company's
  home exists in `instrukt` (`company/procedure/onboarding/overview`). Deployment
  state and bootstrap `Administrator` credentials live in itsUP; the company's MCP server
  declaration and the company's own machine-local secrets live in the company's `instrukt`
  home, never in the company's repository; the `agent-admin` token and its declaration live
  on the system administrator's computer (`erpnext/spec/company-layout`).
- Steps 9 and 10 are carried out on the system administrator's computer.

## Steps

### 1. Initialize the site and create the Company record

A fresh site refuses company creation until ERPNext's native setup wizard has run: the
wizard seeds the masters (warehouse types, fiscal year, chart of accounts) and creates the
first company. Complete it as the site administrator with the company's grounded payload —
name, abbreviation, country, currency, fiscal year, chart of accounts, timezone, no demo
data. Resolve the chart of accounts through the site's native
`get_charts_for_country` method and pass the exact returned identifier; a translated display
fragment is not a template identifier. Treat the wizard as complete only after reading back
the Company, fiscal year, and seeded masters. The step is repeatable: a completed and
verified wizard is skipped, and additional companies on a site are created as ordinary
`Company` documents under administrator authority.

### 2. Configure the outgoing email account

Confirm the site inherits the bench-wide outgoing sender and prove it with a received test
message. ERPNext delivers person invitations, password resets, and business correspondence
through this path, so the setup does not continue on configuration presence alone. A
company that supplies its own sender follows `project/erpnext-ops/procedure/email-account`; its
site-local Email Account overrides the bench-wide fallback. Re-running either verification
or an already-matching override changes nothing.

### 3. Review system settings

Review the site's system settings — time zone, date and number formats, session expiry, and
password policy — against the company's operating reality. The setup wizard seeds them from
its country and currency answers; this step confirms them rather than assuming them.

### 4. Set the company's posting defaults

Set the company's default income account, and confirm its expense and receivable defaults.
The setup wizard seeds a chart of accounts without binding revenue to it, so every invoice
fails until an income account exists. Re-running the step against a configured company
changes nothing.

### 5. Apply the site blueprint app

Install and migrate the `site_blueprint` Frappe app on the site (`bench --site <site> install-app site_blueprint` and `bench --site <site> migrate`; requires `erpnext` and `hrms` on the site) so it carries the uniform `Company Admin` and `Worker` Role Profiles, their DocType and field permission rules, automatic `Worker` profile assignment on staff-login creation, and the `User.allow_rename = 0` property setter (`project/erpnext-ops/adr/0003-site-blueprint-app`, `project/erpnext-ops/design/architecture/site-blueprint-packaging`, `erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`). Verify both Role Profiles exist and `User.allow_rename` is `0`. Re-running migration against an already installed site is idempotent.

### 6. Enable Frappe MCP and OAuth metadata discovery

Enable Frappe's built-in Streamable HTTP MCP server (`System Settings > AI Agents > Enable
MCP`) and OAuth metadata discovery in `OAuth Settings` (`Show Auth Server Metadata` and
`Show Protected Resource Metadata`) so the site serves `/api/v2/mcp` and exposes RFC 9728 /
RFC 8414 metadata (`company/procedure/onboarding/services/erpnext`). No separate per-site
switch is required: every site on the bench image serves canonical authorization-response
issuers and MCP-endpoint resource metadata once those Frappe settings are on and the site's
configured HTTPS `host_name` matches the served address
(`project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`). Verify live
discovery against `https://<company>.erpnext.instrukt.ai/api/v2/mcp` (or
`https://<site-fqdn>/api/v2/mcp`) with `instrukt mcp discover`, confirming that discovery
identifies the `/api/v2/mcp` endpoint as the protected resource under the site's canonical
HTTPS issuer and advertises authorization-response issuer support.

### 7. Register the site's MCP server in `instrukt`

Register the tenant site in the company's `instrukt` `mcp` declarations through
`company/procedure/onboarding/services/erpnext` and
`company/procedure/onboarding/service-connection`: use the site's `/api/v2/mcp`
endpoint (`https://<company>.erpnext.instrukt.ai/api/v2/mcp` or
`https://<site-fqdn>/api/v2/mcp`), per-site OAuth issuer scope (`https://<site-fqdn>`), and
`speaker_login: sign-in`, then validate the company home (`instrukt config validate
--company <company>`) and confirm the server appears in `instrukt mcp list --company
<company>`.

Every person operates ERPNext under their own ERPNext `User` matching the canonical email
address their messaging workspace shows — never first names or display names, and never a
shared operator credential as a workaround for human callers. People receive their ERPNext
logins in customer onboarding (`project/erpnext-ops/procedure/customer-onboarding`), through
`erpnext/procedure/person-onboarding`, which grants each person the role-level access
their company role carries; per-person sign-in proof completes once those logins exist. This
setup is complete when its outputs are read back; the site's own Getting Started checklist
also lists those logins, which this setup leaves to customer onboarding.

### 8. Create the dedicated `agent-admin` user

Use the infrastructure-held bootstrap `Administrator` identity once to create a distinct
system user for explicit agent administration, identified by its own canonical email
address. Grant `System Manager` and the business-manager roles required by the company's
declared capabilities. Do not use this identity for routine human business work; human
callers always authenticate through their own ERPNext logins (`speaker_login: sign-in`).

### 9. Mint and store the `agent-admin` API credentials

Generate the dedicated `agent-admin` user's API key and one-time API secret. Store them only
on the system administrator's computer, as one entry in that computer's own `instrukt`
secrets (`instrukt secrets set` without `--company`), passed from the generating step to
the store without being printed. The entry is the complete `Authorization` header the site
accepts for an API token, `token <api_key>:<api_secret>`, because a stored login is sent as
that header unchanged (`project/instrukt/spec/feature/runner/mcp-access`).

Declare the site's MCP endpoint for that computer as a whole (`instrukt config patch
--global`), under a name of its own for this site that says it is the administrative
access, with `login` referring to that entry. One site has one such declaration; the
company's own declaration of the same endpoint stays as step 7 made it.

Never store the token in the company's home or repository, and never copy the bootstrap
`Administrator` credential out of itsUP. Re-generation is rotation and replaces only that
secret entry. This uses Frappe's native per-user token and role model; the setup introduces
no parallel authentication or credential-brokering mechanism.

### 10. Verify the `agent-admin` identity and MCP declaration

Through the administrative declaration, in a session in which no company member speaks,
read the live authenticated user, its roles, and the company it reaches. Require the
authenticated identity to be the dedicated `agent-admin` user and never bootstrap
`Administrator`; on mismatch, missing credentials, or bootstrap `Administrator`
authentication, fail closed before administrative work begins. Confirm `instrukt config
validate --global` is clean and `instrukt mcp list` names the administrative declaration as
declared for this computer. Confirm `instrukt config validate --company <company>` is clean
and `instrukt mcp list --company <company>` lists the site's MCP server declared with
`speaker_login: sign-in` and does not list the administrative declaration.

## Outputs

- The outgoing email account is configured, posting defaults are set, and system settings
  are reviewed.
- The company is operable end to end: a quotation converts to an order, an invoice posts,
  and a payment records without further configuration.
- ERPNext `Company` record inside the site.
- Frappe MCP (`/api/v2/mcp`) and OAuth discovery metadata enabled on the site and verified
  live with `instrukt mcp discover` (confirming `/api/v2/mcp` resource metadata, canonical
  HTTPS issuer, and advertised authorization-response issuer support).
- Site MCP server (`https://<company>.erpnext.instrukt.ai/api/v2/mcp`, or
  `https://<site-fqdn>/api/v2/mcp`) declared in `instrukt` with `speaker_login: sign-in`,
  validated, and listed by `instrukt mcp list --company <company>`.
- Dedicated `agent-admin` user with API credentials stored in the `instrukt` secrets of the
  system administrator's computer, declared for that computer, absent from what the
  company's sessions are offered, and verified distinct from bootstrap `Administrator`.

## Recovery

- If key generation is repeated, treat it as rotation and replace the `agent-admin` secret
  on the system administrator's computer in the same pass.
- If the setup endpoint reports success but the Company or seeded masters are absent, inspect
  the site's setup error before continuing. Correct the grounded payload, clear only the
  inconsistent setup-completion markers, and replay the native wizard; do not hand-build the
  missing ERP records.
- If the available chart list contains a qualified name such as
  `Netherlands - Grootboekschema`, use that full identifier rather than its display fragment.
- If invitation mail is not present in the outgoing queue or recipient inbox, the email step
  is incomplete even when user creation succeeded; repair the sender and resend the native
  password-reset message.
- If `/api/v2/mcp` returns 404 or `instrukt mcp discover` finds no OAuth metadata, follow
  the recovery steps in `company/procedure/onboarding/services/erpnext` (confirm
  Frappe v16+, `Enable MCP`, and `OAuth Settings` metadata flags) before retrying.
- If `instrukt mcp discover` reports site-root resource metadata or omits
  authorization-response issuer support, or OAuth sign-in is refused directly, verify the
  site's `host_name` matches its served lowercase HTTPS address and that neither `hostname`
  nor a `frappe` Social Login Key `base_url` disagrees with it
  (`project/erpnext-ops/design/architecture/sign-in-provider`).
- If an existing API secret cannot decrypt, inspect the site's encryption key before treating
  the credential as wrong.
- If the site does not answer at its FQDN, follow `itsup/procedure/gitops-workflow` (and
  the recovery steps in `project/erpnext-ops/procedure/create-site`) — site availability is deployment
  infrastructure, not ERP work.
- If the configured `agent-admin` authenticates as another user or as bootstrap
  `Administrator`, stop before mutation, revoke the suspect credential, and repeat the
  dedicated-user provisioning and verification steps.

## Discipline

This procedure crosses the strongest privilege boundary in ERP operations. Bootstrap
`Administrator` authority exists only in infrastructure custody (itsUP); explicit
administrative work uses the dedicated `agent-admin` identity; and people's business work
uses each person's own canonical-email login over MCP (`speaker_login: sign-in`, never a
shared-agent workaround). State lives where it belongs: site deployment and bootstrap
recovery in itsUP, the company's MCP server declaration and the company's own machine-local
secrets in the company's `instrukt` home, the `agent-admin` token and its declaration on
the system administrator's computer, and company facts in the company repository. Never
echo secrets into chat, logs, or shell history.

## See Also

- [project/erpnext-ops/adr/0003-site-blueprint-app](../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in](../spec/feature/site-provisioning/mcp-client-sign-in.md)
- [project/erpnext-ops/design/architecture/sign-in-provider](../design/architecture/sign-in-provider.md)
- [project/erpnext-ops/procedure/customer-onboarding](customer-onboarding.md)
- [project/erpnext-ops/procedure/create-site](create-site.md)
- [project/erpnext-ops/procedure/email-account](email-account.md)
- company/procedure/onboarding/overview
- company/procedure/onboarding/service-connection
- company/procedure/onboarding/services/erpnext
- [erpnext/concept/multi-tenancy](../../domain/erpnext/concept/multi-tenancy.md)
- [erpnext/spec/access-profiles](../../domain/erpnext/spec/access-profiles.md)
- [erpnext/spec/company-layout](../../domain/erpnext/spec/company-layout.md)
- [erpnext/procedure/person-onboarding](../../domain/erpnext/procedure/person-onboarding.md)
- https://docs.frappe.io/framework/guides-integration/mcp
- https://docs.frappe.io/framework/oauth2
- https://docs.frappe.io/framework/user/en/api/rest
- https://docs.frappe.io/erpnext/administrator
- https://docs.aws.amazon.com/IAM/latest/UserGuide/root-user-best-practices.html
