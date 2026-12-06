---
source_sha256: 16aa219d7668c64baa00d1493547cc898557a580b68a9d8062e4b0a76bd34171
model: antigravity
---
- access = follows what a role's work needs on a trust basis, not per-record lockdown -- colleagues see shared work context while sensitive HR, payroll and business financials stay with business-running roles.
- predefined profiles = every company site ships `Company Admin` (full business ops, business config and staff onboarding except access changes or server code) and `Worker` (reading shared site/job/colleague context and writing own entries); granted via profiles only (`erpnext/spec/access-profiles`).
- NEVER create per-person `User Permission` records or set `Create User Permission` when creating a worker login (`erpnext/procedure/add-a-person`) -- fragments colleague visibility and breaks shared views.
- composition = `erpnext/principle/business-and-system` separates company from system administrator; this principle separates roles within company, enforced by site configuration on every login.
- exact permissions = owned by site configuration, not duplicated in doctrine prose.
- MUST treat an ERPNext permission refusal as the final answer -- NEVER probe around restriction or switch identities.
- MUST write system-entry records (notes, communications) only through dedicated actions and record any access/profile change wish as a to-do for the system administrator (`erpnext/policy/operating-disciplines`).
- tensions = trust vs least-privilege lockdown (broad operational visibility serves teamwork); uniform profiles vs per-company exceptions (deliberate profile change via system administrator over ad-hoc per-person rules).
