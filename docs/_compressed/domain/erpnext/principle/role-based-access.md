---
source_sha256: cc9c30b438a110008650e1ade9e0b1646f56c636d0caa6fe89a0ba6b23a4ebd5
model: antigravity
---
- access = follows what a role's work needs on a trust basis, not per-record lockdown -- colleagues see shared work context while payroll, private HR details and business financials stay with business-running roles.
- composition = `erpnext/principle/business-and-system` separates company from system administrator; this principle separates roles within company via uniform site-defined profiles (`erpnext/spec/access-profiles`) enforced by ERPNext on every login, not agent discretion (`erpnext/policy/operating-disciplines`).
- exact permissions = owned by site configuration (roles, DocPerms, field permission levels), not duplicated in doctrine prose.
- changes to access profiles or grants = deliberate system-administrator actions, never ad-hoc per-person workarounds -- per-person records fragment visibility and break shared operational views.
- tensions = trust vs least-privilege lockdown (broad operational visibility serves teamwork); uniform profiles vs per-company exceptions (deliberate profile change via system administrator over ad-hoc per-person rules).
