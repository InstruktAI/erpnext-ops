---
description: Domain model, ownership boundary, and invariants for the site-provisioning bounded context delivering the bench container image — the Frappe site blueprint app and the image's version-bound sign-in provider.
---

# Site Provisioning — Spec

## What it is

Owns repeatable, company-agnostic provisioning of uniform role-based access configuration on company ERPNext sites through the `site_blueprint` Frappe application and its inclusion in the bench container image. It manages blueprint Role Profiles, per-DocType custom permission sets, Property Setters (field permission levels and login-rename protection), scoped automatic `Worker` profile assignment on staff-linked login creation, the look of every mail a site sends and the text that welcomes a new person, and whitelisted-method access guards (`Material Request` status, pricing helpers, and stock-entry mapping, plus permlevel-protected stock valuation, stock-value, item-detail, customer party-detail, timesheet rate and billing, and employee contact helpers).

<!-- planned-change:refresh-erpnext-stack-image -->
It also owns the bench image's version-bound Frappe patch set applied at image build time: the sign-in provider every site on the bench image serves (`project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`), and query, filter-lookup, and form-navigation permission enforcement across Frappe `QueryEngine`, `frappe.client.get`, and `frappe.desk.form.utils.get_next` so permlevel-hidden child fields and `if_owner`-restricted records remain protected across all query and lookup routes on every site the image serves.
<!-- change:refresh-erpnext-stack-image -->
It also owns the bench image's version-bound Frappe patch set applied at image build time: the sign-in provider every site on the bench image serves (`project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`), and query and filter-lookup permission enforcement across Frappe `QueryEngine` and `frappe.client.get` so permlevel-hidden child fields and `if_owner`-restricted records remain protected across all query and lookup routes on every site the image serves.
<!-- /planned-change:refresh-erpnext-stack-image -->

In addition, `site_blueprint` owns the GET-only calendar source: the approved-absence projection, the projection of the business records a company grants, and the authentication-time confinement hook for a site's dedicated non-Desk calendar-publisher integration identity (`erpnext/spec/company-layout`). It enforces server-side site and accounting-company binding, per-source grants, record and field minimization (`erpnext/spec/calendar-projection`), deterministic keyset pagination with snapshot generation validation, and denial of all other routes, methods, dispatch overrides, and writes.

It does not own business-domain access semantics (`erpnext/spec/access-profiles`), per-company onboarding customizations (`project/erpnext-ops/procedure/customer-onboarding`), or fleet and site lifecycle operations (`project/erpnext-ops/procedure/create-site`).

## Canonical fields

### Site Blueprint Configuration (Aggregate)

- **Root entity:** `site_blueprint` application package.
- **Contained entities and value objects:**
  - Predefined `Role Profile` definitions (`Company Admin`, `Worker`).
  - Per-DocType access customization sets (`Custom DocPerm` full permission tables and `Property Setter` overrides for field permission levels and `User.allow_rename = 0`).
  - Scoped automatic `Worker` profile assignment policy for newly created staff-linked logins.
  - The mail templates: the frame around every mail a site sends, which carries the company's name (`project/erpnext-ops/spec/feature/site-provisioning/company-mail`), and the welcome with the link to choose a password. Password links work for one day.
  - The welcome mail settings: the names of the company's team chat and of its assistant, and the mail domain and web address with which people on a company address join the team chat by themselves. The welcome uses them to say what happens next (`project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome`). The package ships them empty.
- **Identifier:** Frappe application name `site_blueprint`.
- **Invariants:**
  - **Company-agnostic payload:** Zero company-specific data, tenant references, user accounts, or per-person `User Permission` records exist in the package or are created by installing or migrating it.
  - **Idempotent convergence:** Installing or migrating `site_blueprint` converges blueprint-owned Role Profiles, per-DocType `Custom DocPerm` tables, and blueprint `Property Setter` values (including re-asserting `User.allow_rename = 0`) with zero duplicate rules and without modifying existing company records, user logins, unrelated `Property Setter`s, or company-specific `Custom Field`s.
  - **Whole-DocType permission completeness:** Every blueprint-governed DocType carries a complete `Custom DocPerm` table that preserves full expected `System Administrator` reach across all assignable enabled roles (`project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`).
  - **Scoped automatic `Worker` assignment:** Only a newly created staff-linked login carrying no explicit Role Profile and no explicit non-Employee roles receives the `Worker` Role Profile automatically; existing users, standalone logins, and explicitly assigned `Company Admin` or administrative logins are never modified or downgraded.
- **Lifecycle:** Built into the bench container image, installed on a site on setup, and converged on subsequent site migrations (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).

### Sign-In Provider Patch Set (Aggregate)

- **Root entity:** The patch set kept for one Frappe version in the image build.
- **Contained entities and value objects:**
  - The canonical issuer resolution for a request.
  - The changes to Frappe's authorization responses, consent denial target, authorization-server and OpenID discovery documents, MCP endpoint resource metadata, and MCP endpoint authentication challenge.
- **Identifier:** The pinned Frappe version it was reviewed against.
- **Invariants:**
  - **Version-bound:** The image build applies only the patch set for the Frappe version the image pins, and refuses to build when none exists for that version, when the installed Frappe reports another version, or when the set does not apply cleanly.
  - **Image-wide and stateless:** Every site the image serves carries the behavior, whether or not `site_blueprint` is installed; no per-site setting, site record, fixture, or migration patch exists for it.
  - **Single issuer source:** The canonical issuer comes only from the site's operator-configured public address; every other issuer-bearing configuration is checked against it, never used as a second source.
- **Lifecycle:** Derived and reviewed for a Frappe version, applied by the image build, and re-derived on every change of the pinned Frappe version (`project/erpnext-ops/design/architecture/sign-in-provider`).

<!-- planned:refresh-erpnext-stack-image -->
### Bench Image Release (Aggregate)

- **Root entity:** The definition of the bench image, `image/docker-bake.hcl`.
- **Contained entities and value objects:** The pinned versions of everything the image is made of, and the labels that name them on the published image.
- **Identifier:** The release number, `major.minor.patch`, which is the image's tag.
- **Invariants:**
  - **Advances with every change:** A change to the image or the blueprint has a higher number than the release on `main`, and its upgrade is tried from that release.
  - **Published once:** A published number keeps its contents. Publishing stops when the number exists with another image.
  - **Traceable:** The labels name this repository, the exact commit, the release number, the versions inside and the base image. The publisher reads them back by digest and compares the commit with the one the builder recorded in the provenance.
- **Lifecycle:** Built and tried on every pull request that changes it, published from `main`, and promoted by the deployment that runs it (`project/erpnext-ops/procedure/upgrade-bench-image`).
<!-- /planned:refresh-erpnext-stack-image -->
### Domain events emitted

None.

### Domain events consumed

- **Site app installation and migration sync:** Converges blueprint `Role Profile`, `Custom DocPerm`, and `Property Setter` state against the tenant site database.
- **New `User` creation lifecycle:** Evaluates automatic `Worker` assignment for staff-linked logins prior to role expansion (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).

## Ubiquitous language

- **Site blueprint (`site_blueprint`):** The versioned, company-agnostic Frappe application that delivers uniform access configuration and staff-login onboarding behavior to every company ERPNext site.
- **Blueprint-governed DocType:** A Frappe, ERPNext, or HRMS DocType whose `Custom DocPerm` set or `Property Setter` overrides are declared and converged by `site_blueprint`.
- **Staff-linked login:** A newly created ERPNext `User` record created from an `Employee` record (which links `Employee.user_id` before inserting the `User`), with `Create User Permission` off.
- **Dedicated sandbox site:** An isolated ERPNext v16 + HRMS v16 site on an image built from the change, used exclusively to verify blueprint installation, repeated migration, the closing access acceptance matrix, and sign-in before delivery or fleet rollout, distinct from all live company sites.
<!-- planned-change:refresh-erpnext-stack-image -->
- **Pinned Frappe version:** The single Frappe release the bench image build installs, declared once for the image build.
<!-- change:refresh-erpnext-stack-image -->
- **Pinned Frappe version:** The single Frappe release the bench image build installs, declared once for the image build.
- **Image release:** One published bench image, named by its own number and never by the versions inside it.
<!-- /planned-change:refresh-erpnext-stack-image -->
- **Sign-in provider patch set:** The reviewed changes to Frappe's OAuth provider and authentication challenge kept for one pinned Frappe version and applied by the image build.
- **Canonical issuer:** A site's operator-configured HTTPS public address acting as its OAuth issuer (`project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`).

## Ownership boundary

<!-- planned-change:refresh-erpnext-stack-image -->
- **Owns:** The `site_blueprint` Frappe application package, its exact Role Profile, `Custom DocPerm`, and `Property Setter` manifests, the scoped automatic `Worker` profile assignment rule on staff-linked login creation, whitelisted-method access guards (`Material Request` status, pricing helpers, and stock-entry mapping, plus permlevel-protected stock valuation, stock-value, item-detail, customer party-detail, timesheet rate and billing, and employee contact helpers), install/migrate convergence invariants, and inclusion of `site_blueprint` in the bench container image; the version-bound Frappe patch set (sign-in provider and query, filter-lookup, and form-navigation permission enforcement), its canonical issuer resolution, and the image build step that binds it to the pinned Frappe version.
<!-- change:refresh-erpnext-stack-image -->
- **Owns:** The `site_blueprint` Frappe application package, its exact Role Profile, `Custom DocPerm`, and `Property Setter` manifests, the scoped automatic `Worker` profile assignment rule on staff-linked login creation, whitelisted-method access guards (`Material Request` status, pricing helpers, and stock-entry mapping, plus permlevel-protected stock valuation, stock-value, item-detail, customer party-detail, timesheet rate and billing, employee contact, project costing, goal-graph, and employee profile helpers), install/migrate convergence invariants, and inclusion of `site_blueprint` in the bench container image; the version-bound Frappe patch set (sign-in provider and query and filter-lookup permission enforcement), its canonical issuer resolution, and the image build step that binds it to the pinned Frappe version; and the releases of the bench image.
<!-- /planned-change:refresh-erpnext-stack-image -->
- **Does not own:** Role-level business meaning, profile boundaries, and operating invariants (`erpnext/spec/access-profiles`, `erpnext/principle/role-based-access`, `erpnext/principle/business-and-system`); what a signed-in person may do through the MCP server (`erpnext/spec/agent-surface`); per-company onboarding choices, company statements, charts of accounts, and company-specific custom fields (`project/erpnext-ops/procedure/customer-onboarding`); tenant site creation, each site's configured public address, desired state, image promotion, and live fleet rollout (`project/erpnext-ops/procedure/create-site`, itsUP); or the `erpnext` skill rendered from `docs/domain/erpnext/`.
- **Published contracts:**
  - Installable Frappe application `site_blueprint` bundled in the bench container image built by `.github/workflows/image.yml`.
  - Idempotent install and migrate convergence for `site_blueprint` (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).
  - Runtime access-provisioning behavior specified in `project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`.
  - MCP client sign-in behavior of every site on the image specified in `project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`.
  - A bench image build that refuses any Frappe version other than the one its sign-in provider patch set was reviewed against (`project/erpnext-ops/design/architecture/sign-in-provider`).
  - The GET-only calendar source contract v1 in `apps/site_blueprint/site_blueprint/calendar_source.py` and `calendar_entries.py`: approved absences, and the entries of one granted source per request.
<!-- planned:refresh-erpnext-stack-image -->
  - Published bench images: one tag per release, `major.minor.patch`, where a new major number means the deployment changes with the image (`UPGRADING.md`).
<!-- /planned:refresh-erpnext-stack-image -->
- **Allowed dependencies:**
  - Frappe, ERPNext, and HRMS v16 framework and application primitives (`conformist`, with Frappe's OAuth provider carrying the version-bound sign-in provider patch set).
  - `erpnext` domain access doctrine (`customer-supplier`).
- **Implementation roots:** `apps/site_blueprint/`, `image/`, `.github/workflows/image.yml`.

## Event subjects and origins

This context emits no platform or domain events; it consumes only in-process Frappe framework hooks on the tenant site.

## Use cases

<!-- planned-change:refresh-erpnext-stack-image -->
- `project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`: Repeatable provisioning, idempotent migration, scoped automatic `Worker` assignment, login-rename protection, and runtime enforcement of `Company Admin`, `Worker`, and `System Administrator` access boundaries and of the calendar-publisher identity (`UC-APP1` through `UC-APP12`).
<!-- change:refresh-erpnext-stack-image -->
- `project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`: Repeatable provisioning, idempotent migration, scoped automatic `Worker` assignment, login-rename protection, and runtime enforcement of `Company Admin`, `Worker`, and `System Administrator` access boundaries, of the calendar-publisher identity, and of what a Worker reaches after an upgrade (`UC-APP1` through `UC-APP13`).
<!-- /planned-change:refresh-erpnext-stack-image -->
- `project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in`: Issuer-verified sign-in from a person's own MCP client discovered from the site's MCP endpoint, consent denial, and refusal when the site's public address cannot be trusted (`UC-MCS1`, `UC-MCS2`, `UC-MCS4`).
- `project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome`: The mail that gives a new person the link to choose their password and tells them what happens next. It has no use case of its own.
- `project/erpnext-ops/spec/feature/site-provisioning/company-mail`: The one look of every mail a site sends, with the company's name at the top, and a document mailed to a customer (`UC-CM1`).

## Governing designs and decisions

- `project/erpnext-ops/design/architecture/site-blueprint-packaging`: App layout, Frappe fixture and customization sync split, `User` `before_validate` hook flow, and Docker BuildKit bench image packaging.
- `project/erpnext-ops/design/architecture/sign-in-provider`: Version-bound Frappe patch set in the image build, canonical issuer resolution, the changed authorization-response, discovery and challenge points, and the effect of image rollout and site migration.
- `project/erpnext-ops/adr/0003-site-blueprint-app`: Decision to deliver uniform site access configuration through a dedicated Frappe site blueprint app.
- `project/erpnext-ops/adr/0004-sign-in-provider-as-version-bound-frappe-patch`: Decision to carry the sign-in provider as a patch set bound to the pinned Frappe version instead of a site app extension.
<!-- planned-change:refresh-erpnext-stack-image -->
- `project/erpnext-ops/adr/0005-drift-aware-blueprint-apply`: Decision to apply the blueprint only over what it last applied on a site, leaving a changed object as found and reporting it to the system administrator.
<!-- change:refresh-erpnext-stack-image -->
- `project/erpnext-ops/adr/0005-drift-aware-blueprint-apply`: Decision to apply the blueprint only over what it last applied on a site, leaving a changed object as found and reporting it to the system administrator.
- `project/erpnext-ops/adr/0008-the-bench-image-has-its-own-release-number`: Decision to number the bench image as a product of its own instead of by the versions inside it.
<!-- /planned-change:refresh-erpnext-stack-image -->

## Context map position

- `erpnext` domain access doctrine (`erpnext/spec/access-profiles`, `erpnext/principle/role-based-access`) — `customer-supplier`: `site-provisioning` realizes the two-profile access contract in executable Frappe configuration without duplicating exact permission tables into doctrine.
- `erpnext` agent surface (`erpnext/spec/agent-surface`) — `customer-supplier`: `site-provisioning` establishes the signed-in ERPNext user every MCP call runs under; the agent surface owns what that user does there.
<!-- planned-change:refresh-erpnext-stack-image -->
- Frappe / ERPNext / HRMS v16 bench stack — `conformist`: `site_blueprint` adopts native Frappe `sync_fixtures`, `sync_customizations`, `doc_events`, `override_whitelisted_methods`, and `Employee.create_user` lifecycles directly. Departures where Frappe exposes no supported app extension — the OAuth sign-in provider and query, filter-lookup, and form-navigation permission enforcement — are carried as version-bound Frappe patches reviewed against the pinned Frappe version.
<!-- change:refresh-erpnext-stack-image -->
- Frappe / ERPNext / HRMS v16 bench stack — `conformist`: `site_blueprint` adopts native Frappe `sync_fixtures`, `sync_customizations`, `doc_events`, `override_whitelisted_methods`, and `Employee.create_user` lifecycles directly. Departures where Frappe exposes no supported app extension — the OAuth sign-in provider and query and filter-lookup permission enforcement — are carried as version-bound Frappe patches reviewed against the pinned Frappe version.
<!-- /planned-change:refresh-erpnext-stack-image -->
- itsUP site and fleet operations (`project/erpnext-ops/procedure/create-site`) — `open-host-service`: `site-provisioning` publishes the bench image containing `site_blueprint` and the sign-in provider; itsUP independently manages site declarations, each site's configured public address, image promotion, and live site rollouts.

## See Also

- [project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning](../feature/site-provisioning/access-profile-provisioning.md)
- [project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in](../feature/site-provisioning/mcp-client-sign-in.md)
- [project/erpnext-ops/spec/feature/site-provisioning/new-person-welcome](../feature/site-provisioning/new-person-welcome.md)
- [project/erpnext-ops/spec/feature/site-provisioning/company-mail](../feature/site-provisioning/company-mail.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../design/architecture/site-blueprint-packaging.md)
- [project/erpnext-ops/design/architecture/sign-in-provider](../../design/architecture/sign-in-provider.md)
- [project/erpnext-ops/adr/0003-site-blueprint-app](../../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/adr/0004-sign-in-provider-as-version-bound-frappe-patch](../../adr/0004-sign-in-provider-as-version-bound-frappe-patch.md)
<!-- planned-change:refresh-erpnext-stack-image -->
- [project/erpnext-ops/adr/0005-drift-aware-blueprint-apply](../../adr/0005-drift-aware-blueprint-apply.md)
<!-- change:refresh-erpnext-stack-image -->
- [project/erpnext-ops/adr/0005-drift-aware-blueprint-apply](../../adr/0005-drift-aware-blueprint-apply.md)
- [project/erpnext-ops/adr/0008-the-bench-image-has-its-own-release-number](../../adr/0008-the-bench-image-has-its-own-release-number.md)
- [project/erpnext-ops/procedure/upgrade-bench-image](../../procedure/upgrade-bench-image.md)
<!-- /planned-change:refresh-erpnext-stack-image -->
- [erpnext/spec/agent-surface](../../../domain/erpnext/spec/agent-surface.md)
- [project/erpnext-ops/procedure/company-site-setup](../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/create-site](../../procedure/create-site.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../procedure/customer-onboarding.md)
- [erpnext/spec/access-profiles](../../../domain/erpnext/spec/access-profiles.md)
- [erpnext/principle/role-based-access](../../../domain/erpnext/principle/role-based-access.md)
- [erpnext/principle/business-and-system](../../../domain/erpnext/principle/business-and-system.md)
