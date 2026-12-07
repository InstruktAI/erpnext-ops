# Upgrading

Steps required when upgrading running ERPNext installations to a new image release where
`bench --site all migrate` alone cannot prepare or repair the site.

## Image `v16.55.0-hrms16.53.2-blueprint0.1.0-signin1`

Every site served by this image enforces canonical HTTPS issuer verification on all OAuth
authorization requests and serves MCP endpoint-specific protected-resource discovery. Site
migration (`bench --site all migrate`) neither configures nor repairs a site's public
address.

Perform these steps in order before switching the stack to this image:

1. **Verify every site's `host_name` before rollout.** On each site the bench serves, confirm
   `host_name` in `site_config.json` is set to the site's exact canonical lowercase `https`
   origin (no trailing slash, path, query, fragment, userinfo, or default `:443` port),
   matching the address the reverse proxy forwards (`project/erpnext-ops/procedure/create-site`).
2. **Clear conflicting issuer sources.** On each site, confirm the legacy `hostname` key in
   `site_config.json` and the `base_url` field of any `frappe` Social Login Key are either
   absent/empty or identical to `host_name`. Any site failing steps 1 or 2 will fail closed
   and refuse all OAuth sign-ins after rollout until corrected.
3. **Roll out and run standard migration.** Switch the stack to
   `v16.55.0-hrms16.53.2-blueprint0.1.0-signin1` and run the standard `bench --site all migrate`
   step (idempotent; changes no sign-in state). To roll back, restart the stack on the
   previous image tag (`v16.55.0-hrms16.53.2-blueprint0.1.0`).

For the full provider contract, failure modes, and post-rollout verification checks, see
`project/erpnext-ops/design/architecture/sign-in-provider` and
`project/erpnext-ops/procedure/company-site-setup`.
