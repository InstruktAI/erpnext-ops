---
description: Domain model, ownership boundary, and access-provisioning invariants for the site-provisioning bounded context delivering the Frappe site blueprint app.
delivered_by:
  - site-blueprint-app
---

# Site Provisioning — Spec

## What it is

Owns repeatable, company-agnostic provisioning of uniform role-based access configuration on company ERPNext sites through the `site_blueprint` Frappe application and its inclusion in the bench container image. It manages blueprint Role Profiles, per-DocType custom permission sets, Property Setters (field permission levels and login-rename protection), and scoped automatic `Worker` profile assignment on staff-linked login creation. It does not own business-domain access semantics (`erpnext/spec/access-profiles`), per-company onboarding customizations (`project/erpnext-ops/procedure/customer-onboarding`), or fleet and site lifecycle operations (`project/erpnext-ops/procedure/create-site`).

## Canonical fields

### Site Blueprint Configuration (Aggregate)

- **Root entity:** `site_blueprint` application package.
- **Contained entities and value objects:**
  - Predefined `Role Profile` definitions (`Company Admin`, `Worker`).
  - Per-DocType access customization sets (`Custom DocPerm` full permission tables and `Property Setter` overrides for field permission levels and `User.allow_rename = 0`).
  - Scoped automatic `Worker` profile assignment policy for newly created staff-linked logins.
- **Identifier:** Frappe application name `site_blueprint`.
- **Invariants:**
  - **Company-agnostic payload:** Zero company-specific data, tenant references, user accounts, or per-person `User Permission` records exist in the package or are created by installing or migrating it.
  - **Idempotent convergence:** Installing or migrating `site_blueprint` converges blueprint-owned Role Profiles, per-DocType `Custom DocPerm` tables, and blueprint `Property Setter` values (including re-asserting `User.allow_rename = 0`) with zero duplicate rules and without modifying existing company records, user logins, unrelated `Property Setter`s, or company-specific `Custom Field`s.
  - **Whole-DocType permission completeness:** Every blueprint-governed DocType carries a complete `Custom DocPerm` table that preserves full expected `System Administrator` reach across all assignable enabled roles (`project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`).
  - **Scoped automatic `Worker` assignment:** Only a newly created staff-linked login carrying no explicit Role Profile and no explicit non-Employee roles receives the `Worker` Role Profile automatically; existing users, standalone logins, and explicitly assigned `Company Admin` or administrative logins are never modified or downgraded.
- **Lifecycle:** Built into the bench container image, installed on a site on setup, and converged on subsequent site migrations (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).

### Domain events emitted

None.

### Domain events consumed

- **Site app installation and migration sync:** Converges blueprint `Role Profile`, `Custom DocPerm`, and `Property Setter` state against the tenant site database.
- **New `User` creation lifecycle:** Evaluates automatic `Worker` assignment for staff-linked logins prior to role expansion (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).

## Ubiquitous language

- **Site blueprint (`site_blueprint`):** The versioned, company-agnostic Frappe application that delivers uniform access configuration and staff-login onboarding behavior to every company ERPNext site.
- **Blueprint-governed DocType:** A Frappe, ERPNext, or HRMS DocType whose `Custom DocPerm` set or `Property Setter` overrides are declared and converged by `site_blueprint`.
- **Staff-linked login:** A newly created ERPNext `User` record created from an `Employee` record (which links `Employee.user_id` before inserting the `User`), with `Create User Permission` off.
- **Dedicated sandbox site:** An isolated ERPNext v16 + HRMS v16 site used exclusively to verify blueprint installation, repeated migration, and the closing access acceptance matrix before delivery or fleet rollout, distinct from all live company sites.

## Ownership boundary

- **Owns:** The `site_blueprint` Frappe application package, its exact Role Profile, `Custom DocPerm`, and `Property Setter` manifests, the scoped automatic `Worker` profile assignment rule on staff-linked login creation, install/migrate convergence invariants, and inclusion of `site_blueprint` in the bench container image.
- **Does not own:** Role-level business meaning, profile boundaries, and operating invariants (`erpnext/spec/access-profiles`, `erpnext/principle/role-based-access`, `erpnext/principle/business-and-system`); per-company onboarding choices, company statements, charts of accounts, and company-specific custom fields (`project/erpnext-ops/procedure/customer-onboarding`); tenant site creation, desired state, and live fleet rollout (`project/erpnext-ops/procedure/create-site`, itsUP); or the `erpnext` Claude plugin build (`tools/`, `skill/`).
- **Published contracts:**
  - Installable Frappe application `site_blueprint` bundled in the bench container image built by `.github/workflows/image.yml`.
  - Idempotent install and migrate convergence for `site_blueprint` (`project/erpnext-ops/design/architecture/site-blueprint-packaging`).
  - Runtime access-provisioning behavior specified in `project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`.
- **Allowed dependencies:**
  - Frappe, ERPNext, and HRMS v16 framework and application primitives (`conformist`).
  - `erpnext` domain access doctrine (`customer-supplier`).
- **Implementation roots:** `apps/site_blueprint/`, `image/`, `.github/workflows/image.yml`.

## Event subjects and origins

This context emits no platform or domain events; it consumes only in-process Frappe framework hooks on the tenant site.

## Use cases

- `project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning`: Repeatable provisioning, idempotent migration, scoped automatic `Worker` assignment, login-rename protection, and runtime enforcement of `Company Admin`, `Worker`, and `System Administrator` access boundaries (`UC-APP1` through `UC-APP7`).

## Governing designs and decisions

- `project/erpnext-ops/design/architecture/site-blueprint-packaging`: App layout, Frappe fixture and customization sync split, `User` `before_validate` hook flow, and Docker BuildKit bench image packaging.
- `project/erpnext-ops/adr/0003-site-blueprint-app`: Decision to deliver uniform site access configuration through a dedicated Frappe site blueprint app.

## Context map position

- `erpnext` domain access doctrine (`erpnext/spec/access-profiles`, `erpnext/principle/role-based-access`) — `customer-supplier`: `site-provisioning` realizes the two-profile access contract in executable Frappe configuration without duplicating exact permission tables into doctrine.
- Frappe / ERPNext / HRMS v16 bench stack — `conformist`: `site_blueprint` adopts native Frappe `sync_fixtures`, `sync_customizations`, `doc_events`, and `Employee.create_user` lifecycles directly.
- itsUP site and fleet operations (`project/erpnext-ops/procedure/create-site`) — `open-host-service`: `site-provisioning` publishes the bench image containing `site_blueprint`; itsUP independently manages site declarations, image promotion, and live site rollouts.

## See Also

- [project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning](../feature/site-provisioning/access-profile-provisioning.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../design/architecture/site-blueprint-packaging.md)
- [project/erpnext-ops/adr/0003-site-blueprint-app](../../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/procedure/company-site-setup](../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/create-site](../../procedure/create-site.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../procedure/customer-onboarding.md)
- [erpnext/spec/access-profiles](../../../domain/erpnext/spec/access-profiles.md)
- [erpnext/principle/role-based-access](../../../domain/erpnext/principle/role-based-access.md)
- [erpnext/principle/business-and-system](../../../domain/erpnext/principle/business-and-system.md)
