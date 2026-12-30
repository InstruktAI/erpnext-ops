---
source_sha256: 2fdd574af1826b160dc7776af1d40143801c547c0594613a9ca40b73b916e1a2
model: claude-opus-5-6
---
- business = company's people record, organize and configure their customers, suppliers, materials and variants, prices, projects, hours, stock, staffing, tax and payment setup, business area settings and accounts.
- company's own knowledge = what the company is, how it works and what it has agreed, kept by its people.
- system = administrator builds and maintains company statement telling agents how this company uses the system, access kinds and rights, administrator role, forms and fields, workflows, print layouts, integrations, system-wide settings and agent skill.
- MUST assign record types and settings by ownership, even for costly mistakes -- company corrects its tax rates and accounts; administrator advises.
- MUST have company decide system needs and statement content.
- MUST have administrator implement system needs and write company statement.
- MUST have company choose who receives which existing access kind.
- MUST have administrator define access kinds and adjust ERPNext rights to expose business acts bundled behind administrator role.
- MUST enforce boundary through each person's own ERPNext login -- conversational judgment cannot enforce access.
- MUST record system-change wish under company login for administrator.
- MUST have company people change business configuration with ordinary write care (`erpnext/policy/operating-disciplines`).
