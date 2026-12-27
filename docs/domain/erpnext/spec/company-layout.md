---
description: Site, company identity, and instrukt MCP connection layout for operating per-tenant ERPNext sites.
---

# ERP Site & Company Layout — Spec

## What it is

Defines the identity, tenancy, and MCP connection contract agents use when operating
ERPNext. The Frappe site is the tenant and authentication boundary; ERPNext `Company`
documents exist inside a site as legal and accounting scopes. A company's ERPNext site is
registered as an MCP server at its Streamable HTTP `/api/v2/mcp` endpoint, and every person
operates under their own ERPNext login matching their canonical email address
(`speaker_login: sign-in`).

## Canonical fields

- **site FQDN** — the site's fully qualified domain name; resolves the tenant, its database,
  and its per-site OAuth authorization server (`<company>.erpnext.instrukt.ai` for
  hosted sites, or `<site-fqdn>` for self-hosted and custom-domain sites).
- **MCP endpoint** — `https://<company>.erpnext.instrukt.ai/api/v2/mcp` (or
  `https://<site-fqdn>/api/v2/mcp`), registered in the company's MCP declarations with
  `speaker_login: sign-in`.
- **company key** — stable lowercase kebab-case identity for a company; scopes the company
  home and its `mcp` configuration, and is distinct from its repository name
  (`company-<key>`) and from ERPNext `Company` names inside the site.
- **Company record** — ERPNext `Company` document inside the site; a legal and accounting
  scope, not a tenancy boundary.
- **Person login (canonical email)** — each person's enabled ERPNext `User` on the site,
  identified by the canonical email address their messaging workspace shows — never first
  names or display names. Interactive calls authenticate per person via
  `speaker_login: sign-in`, and the site's MCP server enforces that user's ERPNext roles on
  every tool call.
- **Administrative identity (`agent-admin`)** — a dedicated non-human ERPNext user on the
  site carrying `System Manager`: the system administrator's own agent identity on that
  site, for administration the system administrator directs
  (`erpnext/principle/business-and-system`): reading a site's change history, inspecting or
  changing access rules and other parts of the system, maintenance. Its API token is held
  on the system administrator's computer, in that computer's own `instrukt` secrets, behind
  a declaration of the site's MCP endpoint made for that computer as a whole under a name of
  its own. A session assigned to a company, and a session in which a company member speaks,
  are not offered that declaration. The token is never stored in the company's home or
  repository.
- **Unattended identity (site operator)** — a dedicated non-human ERPNext user on the site
  with the roles routine work needs and never `System Manager`, for work no person asked
  for. Its API token is the company's own login on the company's declaration of the site,
  held in the company home's machine-local `instrukt` secrets and never in the company's
  repository.
<!-- planned-change:erpnext-calendar-catalogue -->
- **Dedicated integration identity** — a non-human, non-Desk ERPNext API user provisioned for
  one narrow outward read-only projection contract, explicitly bound to the site and one
  accounting `Company`. Server-side authentication confinement limits the identity solely to
  its declared projection endpoint and denies Desk access, `System Manager`, generic record or
  MCP routes, alternate dispatch overrides, other accounting companies, and all writes. Its
  credentials stay isolated to the consuming external application and never substitute for a
  person's login or the broader site operator identity.
<!-- change:erpnext-calendar-catalogue -->
- **Dedicated integration identity** — a non-human, non-Desk ERPNext API user provisioned for
  one narrow outward read-only projection contract, explicitly bound to the site and one
  accounting `Company`. Server-side authentication confinement limits the identity solely to
  that contract's endpoints and the sources its binding grants, and denies Desk access, `System Manager`, generic record or
  MCP routes, alternate dispatch overrides, other accounting companies, and all writes. Its
  credentials stay isolated to the consuming external application and never substitute for a
  person's login or the broader site operator identity.
<!-- /planned-change:erpnext-calendar-catalogue -->
- Both are distinct from human users and from the bootstrap `Administrator` identity, and
  neither is a shared-agent workaround for a person's requests.
- **Business knowledge** — company-specific operating context (purpose, people and area
  ownership by canonical email, services used, products, price lists, proposal templates,
  pipeline meaning, and tone) stored in the company's repository documents without endpoint
  URLs, OAuth client IDs, or secrets.

## Allowed values

- `site FQDN`: lower-case DNS name routed to the site.
- `MCP endpoint`: `https://<company>.erpnext.instrukt.ai/api/v2/mcp` (or
  `https://<site-fqdn>/api/v2/mcp`), declared in the company's MCP configuration with
  `speaker_login: sign-in`.
- `company key`: lower-case kebab-case (`a-z`, `0-9`, `-`), unique among company homes in
  `instrukt`.
- `Person login`: canonical email address matching the person's messaging workspace account.
- Administrative or unattended credentials (when provisioned): scoped API key and secret in
  machine-local `instrukt` secrets, the system administrator's computer's for `agent-admin`
  and the company home's for the site operator; selecting a privilege whose credentials are
  absent fails closed and credentials never fall back across identities.

## Known caveats

- `instrukt` company home membership, messaging workspace membership, ERP site, accounting
  `Company`, and ERP `User` are separate identities. A matching name or key alone does not
  establish their association or decide a consuming operation's authority.
- Email is the universal canonical identifier across messaging, company knowledge, and
  ERPNext `User` accounts — never first names or display names.
- Every person uses their own email login (`speaker_login: sign-in`) for ERPNext; shared
  operator or administrative credentials are never used as workarounds for human callers.
- Bootstrap `Administrator` credentials never belong in `instrukt` configuration or secrets,
  a company's or a computer's; they remain secrets of the deployment that hosts the site.
- On the system administrator's computer, every session that is assigned to no company and
  in which no company member speaks can act as `agent-admin` on each site declared there.
  What protects a site is that computer and the absence of the declaration from company
  sessions; nothing checks the single request.
- A computer that administers several sites holds each site's administrative token. Its
  compromise reaches all of them, where a leaked site operator token reaches one site.
- For work done as `agent-admin` the site's change history names `agent-admin`, not the
  person who asked for it.
- Each Frappe site acts as its own OAuth authorization server (`https://<site-fqdn>`), so
  OAuth discovery and any pre-registered OAuth client are scoped to that single site.
- Companies sharing one site belong to the same business group and share that site's MCP
  endpoint and OAuth issuer.

## See Also

- [erpnext/concept/multi-tenancy](../concept/multi-tenancy.md)
- [erpnext/spec/agent-surface](agent-surface.md)
