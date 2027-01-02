# Upgrading

Steps required when upgrading running ERPNext installations to a new image release where
`bench --site all migrate` alone cannot prepare or repair the site.

## Image `1.5.0`

Frappe `16.69.1` (up from `16.68.0`), ERPNext `16.64.2`, Frappe HR `16.62.0`, and `site_blueprint` `0.6.2`. No container settings or manual pre-migration steps change. Take a full pre-migration backup before running `bench --site all migrate`: the migration converts encrypted `User.api_secret` records in `__Auth` to one-way HMAC-SHA256 hashes (`frappe/frappe#50035`).

### What changes for people

- Existing `User` API keys and secrets keep working after migration (`frappe/frappe#50035`). Newly generated or regenerated API secrets are 64 hexadecimal characters (up from 15) and can no longer be read back via `user.get_password("api_secret")` or `get_decrypted_password("User", name, "api_secret")`; record the secret when `generate_keys` returns it. If an existing secret cannot be decrypted during migration, the migration leaves it encrypted, continues, and alerts System Managers with the affected users so new secrets can be generated.
- Print formats and PDF/HTML previews now load images and files through Frappe instead of making outbound network connections unless `allow_internal_print_urls` is enabled (`frappe/frappe#50036`).
- Document `Version` history timelines now omit field changes above the viewer's readable permission levels, and `Automation Flow` runs under its author's permissions unless a System Manager both created and last saved it (`frappe/frappe#48869`).
- `Worker` access remains unchanged.

### Going back

Restoring the pre-migration backup onto image `1.4.0` returns the site cleanly. Downgrading a migrated `1.5.0` database to `1.4.0` without restoring the pre-migration backup is **not supported**: `1.5.0` replaces encrypted `User.api_secret` rows with HMAC-SHA256 hashes that `1.4.0` cannot verify for API-key authentication. No external deployment configuration changes.

## Image `1.4.0`

Frappe `16.68.0`, ERPNext `16.64.2` (up from `16.64.1`), Frappe HR `16.62.0`, and `site_blueprint` `0.6.1`. No container settings, manual pre-migration steps, or schema migrations change. Standard `bench --site all migrate` is sufficient.

### What changes for people

- Work Order material transfers whose source and work-in-progress warehouses are the same now keep their transferred material reserved until consumed instead of releasing it to other work orders (`frappe/erpnext#73153`).
- `Worker` access remains unchanged.

### Going back

Standard pre-migration backup and restore returns the site to `1.3.0`. No external deployment configuration changes.

## Image `1.3.0`

`site_blueprint` `0.6.0`. No container settings or manual pre-migration steps change. `bench --site all migrate` adds the blueprint `Custom Field` entries for externally issued invoice identity (`external_invoice_key` on `Purchase Invoice`; `external_invoice_no`, `external_invoice_date`, and `external_invoice_key` on `Sales Invoice`) and sets `no_copy = 1` on `Purchase Invoice.bill_no`, leaving existing invoice permissions untouched.

### What changes for people

- Saving a `Purchase Invoice` with a Supplier Invoice No (`bill_no`) now requires its Supplier Invoice Date (`bill_date`), and saving a `Sales Invoice` with an External Invoice No (`external_invoice_no`) requires its External Invoice Date (`external_invoice_date`). Ordinary invoices without external numbers remain unchanged.
- Pre-upgrade `Purchase Invoice` records keep their stored data without backfill and still block duplicate arrivals through validation-time matching.
- `Worker` access remains unchanged.

### Going back

Standard pre-migration backup and restore returns the site to `1.2.0`. No external deployment configuration changes.

## Image `1.2.0`

`site_blueprint` `0.5.0`. Adds company-agnostic `Service Site`, `Site Equipment`, and
`Project Site Equipment` DocTypes, two non-mandatory blueprint `Custom Field`s on `Project`
(`service_site`, `site_equipment`), a `Project` `before_insert` guard refusing duplicate
`Project.sales_order` header claims on one `Sales Order`, and permission-level-3 restrictions
on commercial links and metadata across `Project`, `Timesheet`, `Timesheet Detail`,
`Stock Entry`, `Stock Entry Detail`, `Material Request`, `Material Request Item`, `Customer`,
`Supplier`, and `Address`.

No container settings change, and existing site records and company-specific `Custom Field`s
remain untouched during `bench --site all migrate`.

### Adopting field sites and per-Job projects

1. **Upgrade and migrate.** Take a full site backup as usual and run `bench --site all migrate`
   on image `1.2.0`. Verify `Service Site` and `Site Equipment` exist and `Worker` reads them
   without seeing commercial links or metadata.
2. **Adopt per company.** Company-specific rollout and cut-over of existing records onto
   `Service Site`, `Site Equipment`, and per-Job `Project` records are opt-in and follow
   `project/erpnext-ops/procedure/migrate-field-sites-and-jobs`.
3. **Rollback / downgrade.** Restoring the pre-upgrade backup onto image `1.1.0` is the only
   supported rollback path and returns the site cleanly. Downgrading a migrated `1.2.0` site
   to `1.1.0` without restoring the pre-upgrade backup is **not supported**: running
   `bench migrate` on `1.1.0` removes DocType metadata for `Service Site`, `Site Equipment`,
   and `Project Site Equipment`, leaving `Project` custom fields (`Project-service_site`,
   `Project-site_equipment`) and `Dynamic Link` rows pointing to `Service Site` on `Address`
   and `Contact` unsavable, and leaving `Address-tax_category-permlevel` at level `3` after
   `1.1.0` restores an `Address` permission table without level `3` grants.
## Image `1.1.0`

`site_blueprint` `0.4.0` (paired with `erpnext-calendar-publisher` `0.3.0`). No container settings
or database migrations change, and existing calendar grants disclose no additional fields on
upgrade.

### Opt-in actionable calendar titles

1. **Upgrade binaries first (either order).** Roll out bench image `1.1.0` (`site_blueprint`
   `0.4.0`) and `erpnext-calendar-publisher` `0.3.0` before expanding any company's
   `calendar_publisher_bindings` grants. Existing `site_config.json` grants remain valid under
   both old and new binaries.
2. **Opt in per company in `site_config.json`.** On a site whose company authorizes actionable
   calendar titles, add only the approved details to its source grants:
   - `todo_assignment`: any subset of `["title", "party", "project", "assignee", "reference"]`
     (keep `"reference"` when record-type context such as `Lead follow-up` is wanted).
   - `task`: add `"assignee"` beside `["title", "project"]` when open task assignees should appear.
   Wait up to one minute for Frappe's site-config cache to reload.
3. **Preview and reconcile in place.** Quiesce the publisher timer, keep `mapping_id`,
   `calendar_id`, and `ownership_key` unchanged, run `erpnext-calendar-publisher check` and
   `erpnext-calendar-publisher preview` for organizer review confirming that actual rendered
   titles are immediately useful (stating what needs attention and whom or what it concerns
   at a glance per `erpnext/spec/calendar-projection`) as well as correct and privacy-safe,
   then run `erpnext-calendar-publisher run` twice (first run updates existing managed entries
   in place with zero duplicates; second run reports zero changes).
4. **Rollback.** Before downgrading the bench image below `1.1.0`, remove `title`, `party`, and
   `project` from `todo_assignment` grants and `assignee` from `task` grants in
   `site_config.json`, wait up to one minute, and reconcile once so the older site accepts the
   grant and narrows existing entries cleanly.

## Image `1.0.0`

Frappe 16.68.0, ERPNext 16.64.1, Frappe HR 16.62.0 and `site_blueprint` 0.3.0. From this release
on the image has a number of its own (`major.minor.patch`), and the labels on the image name the
versions inside it. A tool that follows image tags does not get from the earlier composed tags to
`1.0.0` by itself; set that tag by hand once. A new major number always comes with a section here.

### The containers

The start scripts come from a newer frappe_docker and expect this from the deployment. Change it
together with the image:

1. **The websocket server needs the address of the backend.** It refuses to start unless
   `webserver_host` and `webserver_port` in the bench's `common_site_config.json` equal the host
   and port in its `BACKEND` variable. Let the container that writes the common site
   configuration set both from the same `BACKEND`, as frappe_docker's own `compose.yaml` does, and
   give the websocket container that variable.
2. **The frontend ignores the outer proxy's scheme unless told to trust it.** Where a proxy in
   front of the frontend ends https, set `TRUST_UPSTREAM_FORWARDED_PROTO=on` on the frontend.
   Without it the sites see plain http and refuse every OAuth sign-in. The frontend then takes
   the scheme from any caller, so it may be reachable only through that proxy.
3. **Stop the frontend with `SIGQUIT`** and a grace period of at least ten seconds, so that
   requests in progress finish.
4. **Tell Frappe where Chromium is**, if the deployment does not do so yet: set `chromium_path` to
   `/usr/lib/chromium/chromium-headless-shell` in `common_site_config.json`. Frappe makes PDFs with
   it, and otherwise downloads a copy into every new container.

### Before the migration

5. **Look for logins whose e-mail address differs from their name.** The migration sets every
   login's address to its name, in lower case. Rename a login whose name is not the address its
   mail should go to.
6. **Give `Administrator` and `Guest` an address that is no other login's name.** Otherwise the
   migration puts a placeholder in its place, and `Administrator` gets no mail any more. Where its
   two-factor codes come by mail it can then not sign in: open a session with
   `bench --site <site> browse --user Administrator` and set a real address. The system managers
   get a message about it. When no placeholder is free either, the migration stops with "These
   users would share an email"; change the address and migrate again.
7. **Look for access that was changed by hand.** Every migration returns the `Worker` and
   `Company Admin` role profiles, and the permissions and field levels of each record type that
   has a file in `apps/site_blueprint/site_blueprint/site_blueprint/custom/`, to what the image
   ships. Write down a change that has to stay, and make it again after the migration.

### The migration

8. **Stop the backend, the workers and the scheduler**, and keep them stopped until the migration
   is done. Only the database and Redis have to run. The previous image shares its Redis cache with
   the migration, which then misses new record types and stops halfway. A backend of the previous
   image also does not find the sessions the migration has converted and signs people out, and a
   worker runs the jobs the migration queues with the old code. Maintenance mode does not stop the
   workers.
9. **Have a backup of every site that was made after step 8**: the database, both kinds of files,
   and `site_config.json`, which holds the key to the passwords stored in the database. A regular
   backup that ran after the services stopped is enough. It is the only way back, so look at it
   before you go on.
10. **Migrate and start.** Run `bench --site all migrate` on the new image, and start the services
   on that image when it has succeeded.

### What changes for people

- People stay signed in, and connected MCP clients keep working.
- A site now names one scope for its MCP endpoint. An MCP client that was registered before and
  asks for that scope later is refused. Remove its connection and add it again.
- Nobody can create a login for themselves on a site where that was never decided: the migration
  switches sign-up off and tells the system managers.
- A login restricted to IP addresses keeps its restriction in another notation. The system
  managers get a message about every entry that could not be converted; those logins stay shut
  until it is corrected.
- A login can no longer get an address that ends in `.invalid`. Existing ones keep working.
- Renaming a login finishes in the background. Until then the records the person made still carry
  the old name, and the login can be neither renamed again nor deleted.
- Frappe HR's page with a person's own profile, and its requests for another bank account or a
  company asset, are for those who run the business and not for a `Worker`.
- A `Worker` no longer sees a company's credit limit, sales target and turnover, nor the expense
  claims booked on a project or task.
- A `Worker` no longer opens salary components, and changes or deletes only the non-conformance
  reports they made themselves. On their own timesheet in another currency they no longer see the
  exchange rate, which ERPNext still fills in.
- Frappe HR's organization chart now opens for people who may read every staff record. The
  `Worker` and `Company Admin` profiles may, unless a `User Permission` limits which staff
  somebody sees. For everyone else `HR Settings` decides: off on existing sites, on for new ones.

### Going back

The previous image does not run on a migrated database, and must not migrate one. Stop the
services of step 8. With the previous image, empty the site's `public/files` and `private/files`,
and restore the backup of step 9 with `bench restore` and both file archives into the same site.
Start the services on the previous image after that; where a deployment migrates by itself when the
image changes, restore before it does. What was entered since the backup is lost. Then run
`bench --site <site> clear-cache`.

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
