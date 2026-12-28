# Upgrading

Steps required when upgrading running ERPNext installations to a new image release where
`bench --site all migrate` alone cannot prepare or repair the site.

## Image `v16.55.0-hrms16.53.2-blueprint0.2.8-signin1`

The mail that welcomes a new person can tell people on the company's own mail domain to join
the team chat by themselves, instead of having them wait for an invitation. Migration adds the
two settings for it without values, and every person keeps getting the mail as it was until
they are filled in.

After the migration, take this step only for a company whose team chat lets everyone at its
mail domain join without an invitation. Whoever administers the team chat can tell. On that
company's site, fill in `Welcome Mail Settings` as a system administrator: the mail domain, and
the web address where people join the team chat. The mail uses them once the names of the team
chat and the assistant are filled in too, as the section on `blueprint0.2.6` below describes.

## Image `v16.55.0-hrms16.53.2-blueprint0.2.6-signin1`

The mail that welcomes a new person can tell them what happens after their password: an
invitation to the company's team chat, where the company's assistant writes to them. Migration
adds the setting for it without values, and the mail stays as it was until they are filled in.

After the migration, on each site whose company has both a team chat and an assistant in it,
fill in `Welcome Mail Settings` as a system administrator: the app the team chat runs on, and
the name people address the assistant by.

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
