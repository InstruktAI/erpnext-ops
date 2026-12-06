---
description: Access follows what a role's work needs on a trust basis — Company Admin for the whole business, Worker for work on site — rather than per-person record locks.
---

# Role-Based Access — Principle

## Principle

**Access follows what a role's work needs, on a trust basis.** Within a company, access is shaped around what a role needs to do its work rather than locked down record by record. People working together see what sharing the work requires, while payroll, private HR details, and business financials stay with the roles that run the business.

**Composes with the business-and-system boundary.** `erpnext/principle/business-and-system` separates the company's business from the system administrator; this principle separates roles *within* the company through uniform site-defined profiles (`erpnext/spec/access-profiles`) enforced by ERPNext on every login rather than by agent discretion (`erpnext/policy/operating-disciplines`).

## Rationale

- Per-person access records fragment visibility across colleagues who coordinate on the same jobs, silently break shared operational views such as team hours and staff lists, and turn routine onboarding into bespoke permission debugging.
- Trust-based role profiles keep access predictable across every company site while keeping exact DocType and field rules on the site rather than duplicated in doctrine prose.

## Implications

- Exact role assignments, DocType permissions, and field permission levels belong on the site configuration; domain doctrine owns only the role-level contract (`erpnext/spec/access-profiles`) and agent conduct (`erpnext/policy/operating-disciplines`).
- Changes to access profiles or grants are deliberate system-administrator actions, never ad-hoc per-person workarounds.

## Tensions

- **Trust vs. least-privilege lockdown.** Showing colleagues shared job, customer, and schedule context accepts broad operational visibility among workers; locking every record to one person breaks teamwork and multiplies administrative overhead.
- **Uniform profiles vs. per-company exceptions.** Standardizing two profiles across all sites keeps sites maintainable and auditable; a company needing a different profile shape requests a deliberate profile change from the system administrator rather than ad-hoc per-person rules.

## See Also

- [erpnext/principle/business-and-system](business-and-system.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
