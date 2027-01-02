---
description: Record, update, replace, relocate, or decommission installed Site Equipment at a physical Service Site while keeping catalog Item models, physical installed units, and warehouse Serial No tracking distinct and avoiding fictitious stock transactions.
activation_trigger: Use when recording installed equipment at a physical site, registering pre-existing or third-party equipment without stock movements, linking a warehouse serial number to an installed unit, updating warranty or replacement status, or finding what equipment is installed at a site.
delivered_by:
  - field-sites-and-job-history
---

# Record Site Equipment — Procedure

## Required reads

- [erpnext/policy/operating-disciplines](../policy/operating-disciplines.md)
- [erpnext/procedure/apply-native-operation](apply-native-operation.md)

## Goal

Every tracked physical unit installed at a `Service Site` has one durable `Site Equipment`
record that crews can inspect during visits and managers can link to Jobs, without creating
fictitious stock transactions or conflating catalog models with warehouse serial tracking.

## Preconditions

- The agent is connected to the company's site.
- A `Company Admin` login performs writes (`Worker` logins read `Site Equipment` and report
  field observations as notes or follow-ups for an administrator to record).
- The target `Service Site` exists or is created first (`erpnext/procedure/plan-field-job`).
- Company knowledge states which classes of equipment the company chooses to track
  individually (for example major units vs. bulk consumables).

## Steps

### 1. Keep the three equipment concepts distinct

Before writing any record, separate three independent concerns:

1. **Catalog model (`Item`):** What a product is in the materials catalog. Optional on
   `Site Equipment` (`item_code`): link it when the model exists in the catalog, and leave it
   empty (recording `manufacturer` and `model` instead) for third-party units outside the
   catalog.
2. **Installed physical unit (`Site Equipment`):** The specific unit physically present at a
   `Service Site`, with its `equipment_name`, `service_site`, `status`, plain-text nameplate
   `serial_number`, `installed_on`, `warranty_expiry_date`, and non-secret `technical_notes`.
3. **Warehouse serial tracking (`Serial No`):** ERPNext stock-ledger serial control for items
   configured with `Item.has_serial_no = 1`. Populate `Site Equipment.serial_no` (restricted
   to permission level 3) **only** when the unit actually passed through serialized warehouse
   stock. Never enable `Item.has_serial_no` or create a fictitious `Stock Entry`,
   `Stock Reconciliation`, `Serial No`, or `Asset` merely to register an installed unit.

### 2. Search before creating

List existing `Site Equipment` for the `Service Site` (and search by `serial_number` when one
is visible on the nameplate) so an already-recorded unit is updated rather than duplicated
(`erpnext/procedure/resume-from-native-state`).

### 3. Create or update the installed unit

- **Newly installed unit supplied from stock:** Record stock consumption separately against
  the Job (`erpnext/procedure/record-material-taken`). Create `Site Equipment` with
  `service_site`, `equipment_name`, `status = "Active"`, `item_code`, `manufacturer`,
  `model`, nameplate `serial_number`, `installed_on`, `warranty_expiry_date`, and — only if
  the `Item` uses warehouse serial tracking — the `serial_no` link.
- **Pre-existing or third-party unit already at the site:** Create `Site Equipment` directly
  with `service_site`, `equipment_name`, `status = "Active"`, `manufacturer`, `model`,
  nameplate `serial_number` (when present), optional `item_code` if it matches a catalog
  model, and known install/warranty dates. Create **zero** stock entries or `Serial No`
  records.
- **Replacement:** Mark the removed unit `status = "Replaced"` (leaving its past Job links
  and history intact) and create a new `Site Equipment` record for the replacement unit on
  the `Service Site`.
- **Relocation or decommissioning:** For a unit moved to another physical site, update
  `service_site` (past Jobs keep their own `service_site` and `site_equipment` history); for
  a unit taken out of service, set `status = "Decommissioned"`.

### 4. Attach unit documentation privately and read back

Attach unit-specific external references (commissioning sheets, firmware exports, unit
photos) as native `File` records with `is_private = 1` attached to `Site Equipment` (model
manuals stay on `Item`). Read the `Site Equipment` record back to verify stored fields and
confirm zero unintended stock ledger entries were created.

## Outputs

- One accurate `Site Equipment` record per tracked installed unit on its `Service Site`,
  preserving separation between `Item`, `Site Equipment`, and warehouse `Serial No`.
- Private unit-level `File` attachments readable to `Worker` and `Company Admin`.

## Recovery

- **A `Worker` reports a new third-party serial number or replaced unit from the field:** Do
  not retry under another identity; record the observation as a note or follow-up `ToDo` on
  the Job or `Service Site` for a `Company Admin` to update `Site Equipment`
  (`erpnext/policy/operating-disciplines`).
- **A nameplate serial number is missing or unreadable:** Leave `serial_number` blank and
  identify the unit by `equipment_name`, `manufacturer`, `model`, and placement in
  `technical_notes`; never invent a synthetic serial number.

## See Also

- [erpnext/procedure/plan-field-job](plan-field-job.md)
- [erpnext/procedure/record-material-taken](record-material-taken.md)
- [erpnext/policy/documents-convention](../policy/documents-convention.md)
- [erpnext/spec/access-profiles](../spec/access-profiles.md)
