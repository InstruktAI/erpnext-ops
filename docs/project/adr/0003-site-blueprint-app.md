---
date: 2026-12-06
number: 3
description: Deliver uniform Company Admin and Worker role profiles, permissions, and User property setters to every company ERPNext site through a Frappe site blueprint app with fixtures.
---

# Site Blueprint App with Fixtures — ADR

## Context

Every company ERPNext site needs the same role-based access foundation: the `Company Admin` and `Worker` Role Profiles, their Custom DocPerm rules, field permission-level Property Setters hiding payroll/private HR/financial fields from workers, and the `User.allow_rename = 0` Property Setter protecting canonical email login identity (`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`).

Previously, exact role lists, DocType permission matrices, and dozens of field names were maintained in documentation tables and applied manually during customer onboarding. That duplicated configuration into prose, drifted across Frappe and ERPNext upgrades, and made onboarding new sites error-prone and slow to verify.

## Decision

Package the canonical site access configuration — the `Company Admin` and `Worker` Role Profiles, their Custom DocPerm rules, field permission-level Property Setters, and `User.allow_rename = 0` — as Frappe fixtures inside a dedicated **site blueprint app** installed on every company site during `project/erpnext-ops/procedure/company-site-setup`.

- The blueprint app owns the exact site configuration (roles, DocPerms, Property Setters) as versioned fixtures applied cleanly by Frappe app installation and migration.
- Domain doctrine (`erpnext/principle/role-based-access`, `erpnext/spec/access-profiles`) holds only the durable role-level contract — what each profile is for, how a person receives it, and how profile changes are requested — with no duplicated role lists or field tables.
- Per-company facts (what the company does, what ERPNext areas are ready) live in each company's site statement and knowledge repository, never duplicating generic access rules.
- Every blueprint change is verified on a sandbox site before rollout to company sites.

## Consequences

- **Uniformity and repeatability:** Every company site receives identical `Company Admin` and `Worker` profiles and `User.allow_rename = 0` automatically during site setup, removing manual table-application and property-setter steps from `project/erpnext-ops/procedure/customer-onboarding`.
- **Single source of truth:** Exact permissions live once in versioned fixtures rather than copied into documentation; upgrades and profile adjustments roll out uniformly through app release and `bench migrate`.
- **Operational dependency:** Site provisioning and `project/erpnext-ops/procedure/company-site-setup` must include installing and migrating the blueprint app on each company site, and Frappe/ERPNext version upgrades verify the blueprint fixtures in sandbox before promoting to live sites.
- **No ad-hoc per-site drift:** Requests to change profile permissions go through the blueprint app rather than untracked hand edits on individual sites.

## Status

Superseded in part by ADR-0005: how the configuration is applied to a site that no longer holds what the blueprint last applied.
