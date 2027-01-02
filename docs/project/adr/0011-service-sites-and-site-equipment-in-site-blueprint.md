---
visibility: internal
number: 11
date: 2027-01-02
description: Ship company-agnostic Service Site, Site Equipment, and Project Site Equipment DocTypes with non-mandatory Project links in site_blueprint, and attach external document and issued-edition references as private native File records.
---

# Service Sites and Site Equipment in Site Blueprint — ADR

## Context

Physical installations outlive individual jobs, commercial agreements, and even customer
ownership: a property can host an installation, later expansions, warranty repairs, and
service visits under a new owner years later while retaining one continuous technical
history. Crews arriving for a visit need to see which units are installed at that physical
site — including equipment originally supplied by a third party with no warehouse stock
history — and open the relevant technical documents without seeing commercial agreements,
invoices, or prices.

Evaluating ERPNext v16.64.1 native DocTypes against these requirements exposes structural
mismatches:

- **`Location`** uses `location_name` as its primary key (requiring globally unique names and
  breaking identity on rename), is mandatory on company fixed `Asset` records, and mixes
  internal warehouse/asset places with customer service sites; opening `Location` read access
  to `Worker` would expose company asset locations too.
- **`Address`** models a postal address rather than a physical site with equipment and
  technical history, and linking a work-site `Address` to a `Customer` causes ERPNext to
  select it on invoices, colliding with distinct billing addresses.
- **`Serial No`** requires an `Item` and `Company`, makes the serial string a globally unique
  primary key (colliding across manufacturers and forcing invented IDs for unserialized
  units), locks stock-managed fields including `customer` and `status` against ordinary edits
  after creation, and is outside `Worker` read access. Although `Serial No` can be created
  without a warehouse, it couples installed equipment identity to warehouse stock tracking
  rather than keeping item models, installed units, and warehouse serial tracking distinct.
- **`Asset`** supports `asset_owner = Customer`, but still requires a fixed-asset `Item`,
  `Location`, `company`, and `purchase_date` (fixed-asset accounting machinery), forcing
  fictitious asset records for customer-owned or third-party equipment.
- **`Warranty Claim`, `Maintenance Visit`, and `Installation Note`** are customer-centred
  event records with no physical Site entity, duplicate `Task` and `Timesheet` tracking, and
  do not integrate uniformly with `Project` costing.

For external files, Frappe v16.68.0's `File` DocType already supports external URL references
and uploaded bytes, delegating access checks to `attached_to_doctype` and `attached_to_name`
whenever `is_private = 1` (whereas `is_private = 0` makes a `File` readable to every
logged-in user regardless of attachment target).

## Decision

- Ship three company-agnostic DocTypes in `site_blueprint`:
  - **`Service Site`** (`SITE-.#####`, display title `site_name`, `disabled`,
    `technical_notes`), carrying **no `customer` field** so technical history survives a
    change of customer without mutating the site. Site addresses (`Address` of type
    `Shipping`) and site contacts (`Contact`) attach via native Frappe `Dynamic Link`, keeping
    site addresses separate from `Customer` billing addresses.
  - **`Site Equipment`** (`EQP-.#####`, `equipment_name`, `service_site`, `status` in
    `Active` / `Replaced` / `Decommissioned`, optional `item_code` model link, `manufacturer`,
    `model`, plain-text nameplate `serial_number`, optional permission-level-3 `serial_no`
    link to warehouse `Serial No` only for warehouse-serialized stock items, `installed_on`,
    `warranty_expiry_date`, `technical_notes`).
  - **`Project Site Equipment`** child table linking a `Project` (Job) to the `Site Equipment`
    units it covers, fetching read-only `equipment_name` and `serial_number` for crew lookup.
- Add two non-mandatory, unvalidated blueprint `Custom Field`s on `Project` (`service_site`
  and `site_equipment`) in `site_blueprint/custom/project.json`. Neither field is mandatory
  and neither runs cross-record validation on `Project.validate()`, because submitting a
  `Timesheet` calls `project_doc.save(ignore_permissions=True)` and must never fail on
  internal projects, legacy jobs, or moved equipment.
- Grant `Worker` (`Employee`) read-only access (`read`, `select`, `print`, `report`) on
  `Service Site` and `Site Equipment` (with `Site Equipment.serial_no` kept at permission
  level 3) and full management access to `Company Admin` project, maintenance, and stock
  roles.
- Link original external working documents and exact issued editions by permission-appropriate
  stable reference URL using native Frappe `File` records with `is_private = 1` — without
  manual filename versioning, without requiring a second binary copy when the company's own
  document storage holds the original and exact issued editions, and without introducing a
  custom document-registry DocType. Rely on the attached record's permissions to separate
  crew-readable technical files (`Service Site`, `Site Equipment`, `Project`, `Item`) from
  restricted commercial files (`Quotation`, `Sales Order`, `Sales Invoice`,
  `Purchase Invoice`), reserving private binary uploads for cases where no external store
  retains the issued edition.
- Treat blueprint DocTypes and blueprint `Custom Field` definitions as schema applied
  unconditionally at install and migrate (preserving unrelated company-specific `Custom
  Field`s), distinct from drift-aware permission/property-setter governance
  (`project/erpnext-ops/adr/0005-drift-aware-blueprint-apply`).

## Consequences

- **Durable site history across customer changes:** When a property changes ownership, a new
  `Project` (Job) references the new `Customer` and the existing `Service Site`, keeping all
  installed equipment, prior Jobs, and technical documents connected while prior customers'
  commercial records and billing addresses remain separate.
- **Clean three-way equipment separation:** Catalog models (`Item`), physical installed units
  (`Site Equipment`), and warehouse serial tracking (`Serial No`) stay independent; third-party
  and pre-existing equipment record cleanly with zero stock transactions.
- **Widened `site_blueprint` scope:** `site_blueprint` now carries shared field-service
  DocTypes and blueprint `Custom Field` definitions in addition to access profiles, mail
  templates, and calendar projection, and its packaging design must reflect that boundary.
- **Rollback requires restoring the pre-upgrade backup:** Frappe's `bench migrate` removes
  DocType metadata for DocTypes whose app files are absent on downgrade while leaving
  `Project` custom fields, `Dynamic Link` rows pointing to `Service Site` on `Address` and
  `Contact`, and permlevel-3 Property Setters (`Address-tax_category-permlevel`) orphaned.
  `UPGRADING.md` therefore requires a pre-upgrade backup and documents backup restoration as
  the only supported rollback path.
- **Privacy relies on `is_private = 1` and attachment placement:** Because Frappe leaves
  external URL `File` records public by default, procedures and tests must enforce
  `is_private = 1` on every attached external link and keep commercial links off `Customer`
  and `Project`.

## Alternatives Considered

- **Use ERPNext `Location` as Site.** Rejected: primary key equals display name, mixes
  customer sites with internal fixed-asset locations, and widens `Worker` access into asset
  locations.
- **Use ERPNext `Serial No` for all installed equipment.** Rejected: requires an `Item` and
  `Company`, enforces global uniqueness on the nameplate string, locks `customer` and `status`
  as stock-managed fields after creation, and conflates warehouse serial tracking with
  installed site units.
- **Use ERPNext `Asset` (`asset_owner = Customer`).** Rejected: requires fixed-asset item
  configuration, `Location`, and purchase metadata, forcing fictitious accounting records for
  third-party equipment.
- **Put `service_site` or `site_equipment` on `Task`.** Rejected: couples visits to extra
  schema and duplicates the Job-level relationship; crews reach Site and Equipment cleanly
  through `Task.project` while keeping `Task` and calendar projection untouched.
- **Add a `customer` field on `Service Site`.** Rejected: requires mutating the Site on
  customer changes and risks conflating site technical history with current billing party.
- **Introduce a custom `Document Reference` DocType.** Rejected: duplicates Frappe's native
  `File` permissions, attachment links, and content hashing without earning a new durable
  registry.
