---
source_sha256: 5922a8d4aceea57c238b5295d74eed4a4b67640220a822a004e9853dad5bb5e4
model: gpt-6.2-astra
---
- business = company's people record, organize and configure their customers, suppliers, materials and variants, prices, projects, hours, stock, staffing, tax and payment setup, business area settings and accounts.
- system = administrator builds and maintains company statement, access kinds and rights, administrator role, forms and fields, workflows, print layouts, integrations, system-wide settings and agent skill.
- MUST assign record types and settings by ownership, even for costly mistakes -- company corrects its tax rates and accounts; administrator advises.
- MUST have company decide system needs and statement content; administrator implements needs and writes statement.
- MUST have company choose who receives which existing access kind; administrator defines kinds and adjusts ERPNext rights to expose business acts bundled behind administrator role.
- MUST enforce boundary through each person's own ERPNext login -- conversational judgment cannot enforce access.
- MUST record system-change wish under company login for administrator; company people change business configuration with ordinary write care (`erpnext/policy/operating-disciplines`).
