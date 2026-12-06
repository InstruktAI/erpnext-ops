---
source_sha256: 247dc219588fe1bcbc8570ea8908e354996dbfc8e2fab82ea0067059479f619f
model: gemini-4-neon
---
- tenant = one Frappe site with dedicated FQDN and database reachable only by its connection; hosting deployment owns provisioning and hosting -- site isolation bounds permission mistakes and operator credential exposure to one tenant.
- sandbox = dedicated test tenant and site holding sandbox company, reserved for development/testing.
- NEVER use a business-site variant, copy or shared business database as sandbox.
- `Company` = legal/accounting scope.
- MAY operate several `Company` records in one site for a business group with consolidated accounting and shared masters.
- NEVER use `Company` as tenant boundary -- shared masters, reports and link searches defeat opt-in permission filtering.
- site administrator = one site's bootstrap and administrative setup including companies, users and scoped credentials.
- NEVER take administrator credentials outside site's administrative context.
- site operator agent = site ERPNext user plus API credentials with roles needed for routine work.
- NEVER grant site operator agent administrator authority.
- human users = site ERPNext users permission-scoped to needed roles and data.
