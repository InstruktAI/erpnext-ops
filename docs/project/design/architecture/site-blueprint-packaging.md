---
description: Structural design for the site_blueprint Frappe app layout, native Frappe fixture and customization sync mechanics, scoped Worker login assignment hook, and bench container image build.
---

# Site Blueprint Packaging — Design

## Purpose

Defines the packaging structure, Frappe v16 synchronization mechanics, runtime hook placement, and bench container image assembly for the `site_blueprint` Frappe application owned by `project/erpnext-ops/spec/domain/site-provisioning`.

## Inputs/Outputs

### Inputs

<!-- planned-change:fix-worker-permlevel-helper-leaks -->
- **Blueprint Frappe app (`apps/site_blueprint/`):**
  - `pyproject.toml`: Standard Frappe v16 package metadata using `flit_core` with zero third-party runtime dependencies.
  - `site_blueprint/__init__.py`: Declares `__version__` as required by Frappe's `change_log.get_versions()` and `flit_core` dynamic versioning.
  - `site_blueprint/modules.txt`: Declares the single `Site Blueprint` module.
  - `site_blueprint/patches.txt`: Standard Frappe v16 patch manifest (`[pre_model_sync]` and `[post_model_sync]` sections, empty) required by `bench`'s `is_frappe_app()` registration check.
  - `site_blueprint/hooks.py`: Owns app metadata, required stack app dependencies, the `Role Profile` fixture selection, the `User` `before_validate` lifecycle hook registration, the `Role Profile` controller override (`site_blueprint/role_profile.py`) for synchronous migration-time role propagation, and the `override_whitelisted_methods` guards for `Material Request` (`update_status`, `make_stock_entry`, `make_in_transit_stock_entry`, and the ERPNext pricing-helper family) and stock valuation helpers (`get_valuation_rate`, `get_incoming_rate`, `get_warehouse_details`, `get_stock_balance`).
  - `site_blueprint/fixtures/role_profile.json`: Canonical `Company Admin` and `Worker` `Role Profile` records.
  - `site_blueprint/site_blueprint/custom/<doctype>.json`: One Frappe customization manifest per blueprint-governed DocType, owning its complete `Custom DocPerm` table and blueprint `Property Setter` overrides while declaring no `Custom Field` entries.
  - `site_blueprint/user_hooks.py`: Scoped automatic `Worker` Role Profile assignment handler.
  - `site_blueprint/material_request_hooks.py`: Whitelisted-method guards enforcing `cancel` permission (in addition to `write`) on `Material Request` `update_status`, stripping price fields on `get_item_details` and mapped `make_stock_entry`/`make_in_transit_stock_entry` responses, and refusing pure pricing-list/pricing-rule helpers on `Material Request` for callers without `Material Request Item` price-field read permission.
  - `site_blueprint/stock_valuation_hooks.py`: Whitelisted-method guards enforcing blueprint stock valuation read permissions on `get_valuation_rate`, `get_stock_balance`, `get_incoming_rate`, and `get_warehouse_details`.
<!-- change:fix-worker-permlevel-helper-leaks -->
- **Blueprint Frappe app (`apps/site_blueprint/`):**
  - `pyproject.toml`: Standard Frappe v16 package metadata using `flit_core` with zero third-party runtime dependencies.
  - `site_blueprint/__init__.py`: Declares `__version__` as required by Frappe's `change_log.get_versions()` and `flit_core` dynamic versioning.
  - `site_blueprint/modules.txt`: Declares the single `Site Blueprint` module.
  - `site_blueprint/patches.txt`: Standard Frappe v16 patch manifest (`[pre_model_sync]` and `[post_model_sync]` sections, empty) required by `bench`'s `is_frappe_app()` registration check.
  - `site_blueprint/hooks.py`: Owns app metadata, required stack app dependencies, the `Role Profile` fixture selection, the `User` `before_validate` lifecycle hook registration, the `Role Profile` controller override (`site_blueprint/role_profile.py`) for synchronous migration-time role propagation, the `check_whitelisted_method_access` hook registration (`site_blueprint/method_access.py`), and the `override_whitelisted_methods` guards for `Material Request` (`update_status`, `make_stock_entry`, `make_in_transit_stock_entry`, and the ERPNext pricing-helper family), stock valuation helpers (`get_valuation_rate`, `get_incoming_rate`, `get_warehouse_details`, `get_stock_balance`), and `party.get_party_details`.
  - `site_blueprint/fixtures/role_profile.json`: Canonical `Company Admin` and `Worker` `Role Profile` records.
  - `site_blueprint/site_blueprint/custom/<doctype>.json`: One Frappe customization manifest per blueprint-governed DocType, owning its complete `Custom DocPerm` table and blueprint `Property Setter` overrides while declaring no `Custom Field` entries.
  - `site_blueprint/user_hooks.py`: Scoped automatic `Worker` Role Profile assignment handler.
  - `site_blueprint/material_request_hooks.py`: Whitelisted-method guards enforcing `cancel` permission (in addition to `write`) on `Material Request` `update_status`, stripping price fields on `get_item_details` and mapped `make_stock_entry`/`make_in_transit_stock_entry` responses, and refusing pure pricing-list/pricing-rule helpers on `Material Request` for callers without `Material Request Item` price-field read permission.
  - `site_blueprint/stock_valuation_hooks.py`: Whitelisted-method guards enforcing blueprint stock valuation read permissions on `get_valuation_rate`, `get_stock_balance`, `get_incoming_rate`, and `get_warehouse_details`.
  - `site_blueprint/method_access.py`: Default-deny `Worker`-only whitelisted-method access gate invoked through Frappe's `check_whitelisted_method_access` hook (allowing `frappe.*`, audited `site_blueprint.*` overrides, and an explicit audited set of non-financial `erpnext.*`/`hrms.*` Desk helpers while refusing all other application helpers before execution or `@cache_source` cache reads), plus the `party.get_party_details` override preserving `Supplier` lookups for `Worker` Stock Entries while refusing `Customer` calls for callers lacking permlevel-3 read on `Customer.default_commission_rate` or `Customer.sales_team`.
<!-- /planned-change:fix-worker-permlevel-helper-leaks -->
- **Bench container build (`image/Containerfile`, `image/install_local_app.py`, `image/apps.json`, `image/image.env`, `.github/workflows/image.yml`):**
  - Upstream `frappe/frappe_docker` build context pinned in `image/image.env`.
  - Additional Docker BuildKit contexts declared in `.github/workflows/image.yml` supplying the in-repo `site_blueprint` app directory and `image/install_local_app.py`.

### Outputs

- **Bench container image (built by `.github/workflows/image.yml` from `image/image.env`):** `linux/arm64` image containing `frappe`, `erpnext`, `hrms`, and `site_blueprint` installed in the bench Python environment and registered in `sites/apps.txt` and `sites/apps.json`.
- **Site database convergence:** On `bench --site <site> install-app site_blueprint` and `bench --site <site> migrate`, converged `Role Profile`, `Custom DocPerm`, and `Property Setter` records in the site's MariaDB database.
- **Staff-linked `User` creation outcome:** Newly inserted staff-linked `User` records carry `Worker` in `role_profiles` (with expanded `Worker` roles) atomically inside the insert transaction, with zero `User Permission` records created.

## Invariants

- **Native Frappe sync split by primary-key semantics:**
  - `Role Profile` records sync via `fixtures/role_profile.json` (`frappe.utils.fixtures.sync_fixtures`) because `Role Profile` uses its natural name (`role_profile`) as primary key and is not handled by `sync_customizations`. Updating a `Role Profile` triggers Frappe's `RoleProfile.on_update()` to sync assigned users' roles.
  - Per-DocType `Custom DocPerm` and `Property Setter` records sync via `site_blueprint/site_blueprint/custom/<doctype>.json` with migration sync enabled (`frappe.modules.utils.sync_customizations`). Because `Custom DocPerm` uses `autoname = "hash"`, `sync_customizations` deletes all `Custom DocPerm` rows for each manifest's `doc_type` and inserts the manifest's complete rule set — eliminating duplicates across fresh installs, repeated migrations, pre-configured sites, and future rule removals while leaving untouched DocTypes undisturbed. Each `Property Setter` inserts through `PropertySetter.validate()`, which replaces only the matching `(doc_type, property, field_name, row_name)` key without disturbing unrelated `Property Setter`s or company-specific `Custom Field`s (manifests declare no `Custom Field` entries).
- **ERPNext + HRMS stack prerequisite:** `site_blueprint/hooks.py` declares ERPNext and Frappe HR as required apps (matching `image/apps.json`), so every blueprint-provisioned site carries all `Role` and DocType records referenced by the uniform `Company Admin` and `Worker` `Role Profile`s and per-DocType customization manifests without dangling `Has Role` links on `User.save()` or `bench migrate`.
- **Whole-DocType `Custom DocPerm` completeness:** Because Frappe replaces all standard `DocPerm` rows whenever any `Custom DocPerm` row exists for a DocType (`Meta.set_custom_permissions()`), every manifest carrying `custom_perms` defines the complete permission table for that DocType and preserves full expected `System Administrator` reach.
- **Post-permlevel, pre-validate hook placement:** `assign_worker_profile_for_employee` attaches to `User` `before_validate`, which runs inside `Document.insert()` after `set_new_name()` and `validate_higher_perm_levels()` and before `User.validate()`. Callers without `permlevel=1` write permission on `User` (`Company Admin`) still have any caller-supplied `role_profiles` or `roles` stripped by `validate_higher_perm_levels()`, while the hook appends `Worker` to `doc.role_profiles` only when all four conditions hold:
  1. `doc.is_new()` is true;
  2. `doc.role_profiles` and `doc.role_profile_name` are both empty;
  3. `doc.roles` contains no role outside the baseline employee/system-default allowlist owned by `site_blueprint/user_hooks.py`;
  4. an `Employee` record already links `user_id` to `doc.name` (matching ERPNext's `create_user`, which executes `emp.db_set("user_id", email)` before `user.insert()`).
- **Native `bench get-app` image assembly:** `image/Containerfile` delegates via a single `RUN` line (`sdlc/policy/no-inline-logic`) to `image/install_local_app.py`, which copies the mounted `site_blueprint` BuildKit context to a temporary directory, initializes a throwaway local git commit so `bench get-app --skip-assets` registers the app through bench's public CLI (`uv`/`pip`, `sites/apps.txt`, `sites/apps.json`), removes the temporary directory and `apps/site_blueprint/.git`, and preserves group-writable (`g=u`) permissions before the runtime stage copy.
- **Zero tenant artifacts in repository:** Committed manifests strip or normalize site-local ownership and timestamps (`owner`/`modified_by` set to `Administrator` or omitted) and never include company names, hostnames, user emails, or random seed-site hashes.
- **`Material Request` whitelisted-method guards:** `site_blueprint/hooks.py` registers Frappe's supported `override_whitelisted_methods` hooks in `site_blueprint/material_request_hooks.py` covering every ERPNext whitelisted method opened by the `Material Request` grant: `update_status` requires `cancel` permission alongside `write`; `get_item_details` strips price, rate, amount, discount, margin, pricing-rule, and blanket-order fields on `Material Request` contexts while keeping non-price item defaults for callers without `Material Request Item` price-field read permission; pure pricing helpers (`apply_price_list`, `get_batch_based_item_price`, `get_blanket_order_details`, `apply_pricing_rule`, `remove_pricing_rule_for_item`, and `remove_pricing_rules`) refuse `Material Request` contexts for callers without `Material Request Item` price-field read permission; and `make_stock_entry` and `make_in_transit_stock_entry` apply field-level read permissions on the returned mapped `Stock Entry` document. Purchase, stock, `Company Admin`, and `System Administrator` roles retain unmodified behavior across all of these methods.

<!-- planned-change:fix-worker-permlevel-helper-leaks -->
- **Permlevel-hidden whitelisted-method guards:** `site_blueprint/hooks.py` registers Frappe's supported `override_whitelisted_methods` hooks in `site_blueprint/stock_valuation_hooks.py` for ERPNext helpers reachable under level-0 read permissions: `get_valuation_rate` and `get_stock_balance(..., with_valuation_rate=...)` refuse callers without stock valuation read permission while keeping quantity-only `get_stock_balance` usable, and `get_incoming_rate` and `get_warehouse_details` zero returned cost rates while keeping `actual_qty` and draft Stock Entry edits usable.
- **Image-wide query, filter-lookup, and form-navigation permission enforcement:** Where the pinned Frappe release (`FRAPPE_VERSION` in `image/image.env`) omits parent context in `QueryEngine` child-table field checks (aggregate/function, filter, `group_by`, and `order_by`), evaluates `frappe.client.get` filter lookups without scoping row and filter-field permissions through `QueryEngine`, or reads `frappe.desk.form.utils.get_next` sort values without checking document read and field permissions, `image/frappe-patches/<frappe-version>/` carries a version-bound patch (`0002-query-child-field-permlevel.patch`, gated by `image/apply_frappe_patches.py`) with no Frappe app extension point available. The patch resolves the owning parent on child-table field checks in the shape upstream Frappe adopted in commit `58d093ad`, scopes `frappe.client.get` dict/list filter lookups to the caller's permitted rows and permitted filter fields via `QueryEngine` (preserving direct by-name 403 refusals, doctype-level 403 refusals, hidden-field 403 refusals, and parent-less child lookups on permitted fields), and enforces read and permitted-sort-field checks on `get_next` in the shape upstream Frappe adopted in commit `944d2ea944` — protecting permlevel-hidden child fields and `if_owner`-restricted records on every site the image serves. When a later pinned Frappe release carries any of those upstream fixes natively, the patch set for that version is re-derived without the superseded part; a stale patch fails the clean-apply check.
<!-- change:fix-worker-permlevel-helper-leaks -->
- **Default-deny `Worker` whitelisted-method gating and permlevel-hidden overrides:** Because Frappe's `override_whitelisted_methods` is strictly exact-key and Frappe provides no post-auth pre-dispatch hook for arbitrary whitelisted methods, `image/frappe-patches/<frappe-version>/` carries a version-bound patch (`0003-whitelisted-method-access-hook.patch`, gated by `image/apply_frappe_patches.py`) that invokes `frappe.check_whitelisted_method_access(canonical_method)` with the canonical `f"{fn.__module__}.{fn.__name__}"` path right after `is_whitelisted(...)` across `frappe/handler.py:execute_cmd`, `frappe/api/v2.py:handle_rpc_call` (covering REST v2 and MCP `call_method`), `frappe/model/mapper.py` (`make_mapped_doc`, `map_docs`), and `frappe/desk/treeview.py:get_all_nodes`. On sites without a registered hook, the call is a no-op. `site_blueprint/hooks.py` registers `site_blueprint.method_access.check_whitelisted_method_access`, which leaves `Administrator`, `Guest`, and any login holding a role outside the `Worker` baseline (`Employee`, `All`, `Guest`, `Desk User`) untouched, and for `Worker`-only logins allows only `frappe.*` core methods, audited `site_blueprint.*` overrides, and an explicit audited set of non-financial `erpnext.*`/`hrms.*` Desk helpers — refusing every other `erpnext.*`/`hrms.*` whitelisted method with `frappe.PermissionError` before execution or `@cache_source` cache reads. Within the audited overrides, `site_blueprint/stock_valuation_hooks.py` guards `get_valuation_rate`, `get_stock_balance`, `get_incoming_rate`, and `get_warehouse_details`, and `site_blueprint/method_access.py` guards `party.get_party_details` so `Worker` `Stock Entry` `Supplier` lookups stay usable while `Customer` calls (and other non-`Supplier` `Worker` calls) are refused whenever the caller lacks permlevel-3 read on `Customer.default_commission_rate` or `Customer.sales_team`.
- **Image-wide query, filter-lookup, form-navigation, and RPC-dispatch permission enforcement:** Where the pinned Frappe release (`FRAPPE_VERSION` in `image/image.env`) omits parent context in `QueryEngine` child-table field checks (aggregate/function, filter, `group_by`, and `order_by`), evaluates `frappe.client.get` filter lookups without scoping row and filter-field permissions through `QueryEngine`, reads `frappe.desk.form.utils.get_next` sort values without checking document read and field permissions, or exposes no post-auth pre-dispatch hook for whitelisted-method access control, `image/frappe-patches/<frappe-version>/` carries version-bound patches (`0002-query-child-field-permlevel.patch` and `0003-whitelisted-method-access-hook.patch`, gated by `image/apply_frappe_patches.py`). Patch `0002` resolves the owning parent on child-table field checks in the shape upstream Frappe adopted in commit `58d093ad`, scopes `frappe.client.get` dict/list filter lookups to the caller's permitted rows and permitted filter fields via `QueryEngine`, and enforces read and permitted-sort-field checks on `get_next` in the shape upstream Frappe adopted in commit `944d2ea944`; patch `0003` adds the `check_whitelisted_method_access` dispatch hook across REST, MCP, mapper, and treeview execution. When a later pinned Frappe release carries any of those upstream capabilities natively, the patch set for that version is re-derived without the superseded part; a stale patch fails the clean-apply check.
<!-- /planned-change:fix-worker-permlevel-helper-leaks -->

## Primary flows

### Bench image build

1. `.github/workflows/image.yml` triggers on image, blueprint app, or workflow updates (or manual dispatch).
2. The workflow checks out `frappe/frappe_docker` at the commit pinned in `image/image.env` as the primary build context and passes its declared BuildKit contexts and secret app list to `image/Containerfile`.
3. In `image/Containerfile`'s `builder` stage, `bench init` installs `frappe`, `erpnext`, and `hrms` from `image/apps.json`, strips their `.git` directories, and sets group permissions.
<!-- planned-change:fix-worker-permlevel-helper-leaks -->
4. A single-line `RUN` step applies the version-bound Frappe patch set for the pinned Frappe version (sign-in provider and query, filter-lookup, and form-navigation permission enforcement) to the installed Frappe source, refusing the build on any version mismatch or unclean apply (`project/erpnext-ops/design/architecture/sign-in-provider`).
<!-- change:fix-worker-permlevel-helper-leaks -->
4. A single-line `RUN` step applies the version-bound Frappe patch set for the pinned Frappe version (sign-in provider, query/filter-lookup/form-navigation permission enforcement, and the whitelisted-method access dispatch hook) to the installed Frappe source, refusing the build on any version mismatch or unclean apply (`project/erpnext-ops/design/architecture/sign-in-provider`).
<!-- /planned-change:fix-worker-permlevel-helper-leaks -->
5. A subsequent single-line `RUN` step mounts `site_blueprint` and `image/install_local_app.py` to install `site_blueprint` via `bench get-app --skip-assets`, strip `apps/site_blueprint/.git`, and preserve group permissions.
6. The `backend` stage copies `/home/frappe/frappe-bench` from `builder` with no extra runtime layers or entrypoint changes.

### Site install and migrate convergence

1. An operator runs `bench --site <site> install-app site_blueprint` (initial setup) or `bench --site <site> migrate` (subsequent upgrades and convergence).
2. Frappe runs `sync_fixtures` to upsert `Company Admin` and `Worker` `Role Profile` records from `site_blueprint/fixtures/role_profile.json`.
3. Frappe runs `sync_customizations` to process each migration-synced manifest under `site_blueprint/site_blueprint/custom/`, replacing `Custom DocPerm` rows per governed DocType and upserting each `Property Setter` (including `User-main-allow_rename = 0`).
4. Frappe clears DocType and permission caches on completion.

### Automatic Worker profile assignment on staff-login creation

1. A `Company Admin` creates an `Employee` with `create_user_permission = 0` and invokes ERPNext's `create_user` method.
2. ERPNext writes `emp.db_set("user_id", email)` and calls `user.insert()`.
3. `Document.insert()` runs `set_new_name()` (lowercasing `doc.name` to canonical email) and `validate_higher_perm_levels()` (stripping any unauthorized `permlevel=1` fields supplied by `Company Admin`).
4. `Document.run_before_save_methods()` invokes `before_validate`, where `assign_worker_profile_for_employee` verifies all four guards and appends the `Worker` `Role Profile` to `doc.role_profiles`.
5. `User.validate()` runs `populate_role_profile_roles()` and `sync_role_profile_name()`, persisting the `User`, `User Role Profile`, and `Worker` `Has Role` rows atomically within the same insert transaction.
6. `create_user` saves `Employee` with `create_user_permission = 0`; `Employee.update_user()` re-saves the now-existing `User` (`doc.is_new()` is false, so the hook is a no-op) and zero `User Permission` records are created.

### Controlled login rename recovery

1. Under system-administrator authority, the operator temporarily sets `User-main-allow_rename` to `1`, renames the `User`, and sets `User-main-allow_rename` back to `0` (`project/erpnext-ops/procedure/customer-onboarding`).
2. Any subsequent `bench --site <site> migrate` re-applies `custom/user.json`, re-asserting `User-main-allow_rename = 0` if it was left enabled.

## Failure modes

- **Upstream permission shadowing on stack upgrades:** A future Frappe, ERPNext, or HRMS release adding a role or permission to a blueprint-governed DocType is masked by `Custom DocPerm`. Mitigated by verifying the complete closing acceptance matrix — including the `System Administrator` effective-reach diff across every DocType — on a dedicated sandbox site before promoting upgraded blueprint or image tags.
- **Case mismatch between `Employee.user_id` and `User.name`:** `Employee.create_user` writes the passed `email` to `Employee.user_id` before `user.insert()`, and `User.autoname()` lowercases both `doc.email` and `doc.name` during `set_new_name()` prior to `before_validate`. The hook queries `Employee.user_id = doc.name` directly, matching mixed-case input case-insensitively under MariaDB's default collation.
- **Standalone `User` creation attempt by `Company Admin`:** If a `Company Admin` invokes `User` insert directly without an `Employee`, `validate_higher_perm_levels()` strips any `role_profiles`/`roles` payload and `before_validate` assigns no profile because no `Employee` links to `doc.name`.
- **Missing `site_blueprint` BuildKit context during local Docker build:** Docker fails fast on the blueprint bind mount in `image/Containerfile` rather than silently publishing an image without `site_blueprint`.
- **Missing `"Worker"` `Role Profile` on an installed site:** Because `sync_fixtures` runs inside `install_app` before installation completes, `"Worker"` `Role Profile` is a standing invariant on every blueprint-installed site. If it is ever removed manually, `assign_worker_profile_for_employee` still appends `"Worker"` and `User.validate()` (`populate_role_profile_roles()`) fails fast with `frappe.DoesNotExistError` rather than silently creating a roleless login.

<!-- planned-change:fix-worker-permlevel-helper-leaks -->
- **Permlevel-hidden fields exposed by whitelisted ERPNext helpers:** Granting permlevel-0 `read` or `select` on a DocType (such as `Item`, `Bin`, or `Stock Entry`) satisfies the entry guards of whitelisted ERPNext helpers that return computed cost or valuation rates without applying field-level read permissions, exposing permlevel-3 values over REST, Desk XHR, and MCP `call_method`. `site_blueprint/hooks.py` (`override_whitelisted_methods`) closes only the helpers registered there; other whitelisted ERPNext helpers that read cost or stock-value sources behind level-0 guards stay unguarded unless explicitly registered there.
<!-- change:fix-worker-permlevel-helper-leaks -->
- **Unallowed whitelisted ERPNext/HRMS helper calls by a `Worker` login:** Default-deny `Worker` gating (`0003-whitelisted-method-access-hook.patch` + `site_blueprint/method_access.py`) refuses unreviewed `erpnext.*` and `hrms.*` whitelisted methods for `Worker`-only logins so permlevel-hidden cost, stock-value, item-price, commission-rate, and private-HR fields cannot leak through newly discovered or upgraded helpers. If an ordinary `Worker` Desk flow or stack upgrade introduces a new legitimate non-financial `erpnext.*`/`hrms.*` helper, `Worker` callers fail closed with `403 PermissionError` until that method is audited and added to the allowlist or wrapped in `override_whitelisted_methods` (failing closed visibly instead of disclosing hidden fields silently). Non-`Worker` logins holding custom role combinations without elevated permlevel read remain governed by explicit `override_whitelisted_methods` guards where registered.
<!-- /planned-change:fix-worker-permlevel-helper-leaks -->

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../spec/domain/site-provisioning.md)
- [project/erpnext-ops/spec/feature/site-provisioning/access-profile-provisioning](../../spec/feature/site-provisioning/access-profile-provisioning.md)
- [project/erpnext-ops/adr/0003-site-blueprint-app](../../adr/0003-site-blueprint-app.md)
- [project/erpnext-ops/adr/0005-drift-aware-blueprint-apply](../../adr/0005-drift-aware-blueprint-apply.md)
- [project/erpnext-ops/procedure/company-site-setup](../../procedure/company-site-setup.md)
- [project/erpnext-ops/procedure/create-site](../../procedure/create-site.md)
- [project/erpnext-ops/procedure/customer-onboarding](../../procedure/customer-onboarding.md)
