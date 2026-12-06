---
description: Access follows what a role's work needs on a trust basis — Company Admin for the whole business, Worker for work on site — enforced through predefined site profiles rather than per-person locks.
---

# Role-Based Access — Principle

## Principle

**Access follows what a role's work needs, on a trust basis.** Within a company, access is shaped around the work a role performs rather than locked down record by record. People who share work see what working together requires, while sensitive HR, payroll, and business financials stay with the roles that run the business.

**Two predefined profiles carry the company's roles.** Every company site ships the same two profiles: **Company Admin** (everything the business needs, including business configuration and adding staff, except acts that change access itself or run server code) and **Worker** (what doing and reporting work on site needs). Access is granted through those profiles alone, never through per-person access records (`erpnext/spec/access-profiles`).

**Composes with the business-and-system boundary.** `erpnext/principle/business-and-system` draws the line between the company and the system administrator; this principle draws the line *within* the company. The site holds the exact configuration for each profile, so ERPNext enforces the boundary on every login without relying on agent discretion.

**A permission refusal is the answer.** When ERPNext refuses a read or write under the signed-in person's login, that refusal is the outcome — never a trigger to probe around the restriction or switch identities. Any wish to change a profile or grant broader access becomes a to-do for the system administrator (`erpnext/policy/operating-disciplines`).

## Rationale

- Per-person access rules (`User Permission` records) fragment visibility across colleagues who need to coordinate on the same jobs, silently break shared views such as team hours and staff lists, and turn routine onboarding into bespoke permission debugging.
- Trust-based role profiles keep access predictable across every company site: every Company Admin and every Worker has a clear, repeatable reach without duplicating role matrices in documentation.
- Treating a permission refusal as a final answer keeps agents aligned with ERPNext's enforcement and prevents conversational pressure from turning an agent into a workaround.

## Implications

- Every company site applies the same predefined **Company Admin** and **Worker** profiles (`erpnext/spec/access-profiles`); exact DocType rules and field permission levels live in the site's configuration rather than in doctrine prose.
- Creating a worker login from a staff record never sets `Create User Permission` (`erpnext/procedure/add-a-person`).
- Agents report permission refusals plainly, write system-entry records only through their dedicated actions, and route any access-change request to the system administrator as a to-do (`erpnext/policy/operating-disciplines`).

## Tensions

- **Trust vs. least-privilege lockdown.** Showing colleagues shared job, customer, and schedule context accepts broad operational visibility among workers; locking every record to one person breaks teamwork and multiplies administrative overhead.
- **Uniform profiles vs. per-company exceptions.** Standardizing two profiles across all sites keeps every site maintainable and auditable; a company that genuinely needs a different profile shape requests a deliberate profile change from the system administrator rather than ad-hoc per-person rules.

## See Also

- [erpnext/principle/business-and-system](business-and-system.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
