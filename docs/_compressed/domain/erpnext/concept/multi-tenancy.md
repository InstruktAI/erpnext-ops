---
source_sha256: 7e5acd0bc2cc5f67bc5bf26435dbc53fc45bc7de441a9cd8901fa275d5293fea
model: claude-fable-5-2
---
- tenant = one Frappe site with dedicated FQDN and database reachable only by its connection; hosting deployment owns provisioning and hosting -- site isolation bounds permission mistakes and operator credential exposure to one tenant.
- sandbox = dedicated test tenant and site holding sandbox company, reserved for development/testing.
- NEVER use a business-site variant, copy or shared business database as sandbox.
- `Company` = legal/accounting scope.
- MAY operate several `Company` records in one site for a business group with consolidated accounting and shared masters.
- NEVER use `Company` as tenant boundary -- shared masters, reports and link searches defeat opt-in permission filtering.
- site administrator = one site's bootstrap and administrative setup including companies, users and scoped credentials.
- MUST keep bootstrap credentials with deployment hosting the site.
- MUST do administration after setup as site's dedicated administrative identity; its credentials stay on system administrator's computer (`erpnext/spec/company-layout`).
- site operator agent = site ERPNext user plus API credentials with roles needed for routine work.
- NEVER grant site operator agent administrator authority.
- human users = site ERPNext users permission-scoped to needed roles and data.
