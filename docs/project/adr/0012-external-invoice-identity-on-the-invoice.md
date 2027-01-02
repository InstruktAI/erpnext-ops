---
visibility: internal
number: 12
date: 2027-01-02
description: Store externally issued invoice identity directly on Purchase Invoice and Sales Invoice with a derived database-unique key enforced by site_blueprint hooks, rather than adding a separate registry DocType or custom write endpoint.
---

# External Invoice Identity on the Invoice — ADR

## Context

Companies receive supplier invoices and copies of customer invoices issued in external billing systems through multiple channels — email, webhooks, API retrieval, or manual upload — and must produce exactly one traceable ERPNext booking for each actual business document. A repeated delivery across channels, a retry after a lost response, or two concurrent arrivals must resolve to the same draft or posted ERPNext invoice, while conflicting copies under one externally issued identity must remain visible for authorized resolution rather than silently overwriting or creating a second booking.

Inspecting ERPNext v16.64.1 and Frappe v16.68.0 establishes three concrete gaps:

- **`Purchase Invoice` duplicate checks are non-atomic and mis-scoped.** ERPNext carries native `bill_no` and `bill_date`, and an optional setting (`Accounts Settings.check_supplier_invoice_uniqueness`, off by default). Even when enabled, `validate_supplier_invoice` runs a plain `SELECT` before `INSERT` (leaving concurrent arrivals unprotected), scopes uniqueness to the fiscal year of `posting_date` rather than the supplier's issue year (allowing a December invoice redelivered in January to pass), and ignores `is_return` (colliding credit/debit notes that reference an invoice number). In addition, `bill_no` lacks `no_copy`, so native debit-note mapping copies the original supplier invoice number onto return drafts.
- **`Sales Invoice` has no structured external invoice identity.** Its native `po_no` belongs to the customer's purchase order and is overwritten by `set_po_nos` from linked `Sales Order` records. There is no indexed external invoice number field and no uniqueness guard.
- **Native MCP creates are non-idempotent.** Under `project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface`, agents write through Frappe's generic MCP server (`create_document` and native mappers), where a repeated or concurrent create stores a second document unless the site itself rejects the duplicate.

The forces in play:

- Claiming an external invoice identity and saving the ERPNext invoice should commit or fail in one database transaction so no orphan claim outlives a failed write and manual Desk entry gets the same protection.
- Externally issued invoice identity must stay distinct from delivery references (email message IDs, webhook event IDs, storage links) so different delivery paths for one document share one identity.
- Existing flows — ordinary invoices without an external number, cancellation and amendment, partial credit/debit notes, and `Worker` role isolation (`erpnext/spec/access-profiles`) — must keep working unchanged.
- Two concurrent deliveries of the same externally issued invoice where one carries the issue date and the other omits it must not compute different keys and slip past the database unique index; ambiguous arrivals missing a verified issue date must stay unresolved rather than booking incomplete identity.
- Under `project/erpnext-ops/policy/upstream-first`, `site_blueprint` uses Frappe's supported extension points (`Custom Field`, `Property Setter`, `doc_events`) with no Frappe source patch; the sales fields are reusable site-blueprint product capability, while the purchase uniqueness hook prevents wrong payables/expense amounts from duplicate booking in honest daily use until an upstream ERPNext release enforces atomic supplier-scoped uniqueness.

## Decision

Carry externally issued invoice identity directly on `Purchase Invoice` and `Sales Invoice` inside `site_blueprint`, enforced by a derived `unique` database column and lifecycle hooks (`site_blueprint.external_invoice_hooks`):

- **Identity fields:**
  - `Purchase Invoice` reuses native `bill_no` (with a `Property Setter` setting `no_copy = 1`) and `bill_date`, and adds a hidden, read-only, `no_copy`, `unique` `Custom Field` `external_invoice_key`.
  - `Sales Invoice` adds `external_invoice_no` (`Data`, `search_index = 1`, `in_global_search = 1`, `in_standard_filter = 1`, `no_copy = 1`, `allow_on_submit = 1`), `external_invoice_date` (`Date`, `no_copy = 1`, `allow_on_submit = 1`), and `external_invoice_key` (`Data`, `hidden = 1`, `read_only = 1`, `no_copy = 1`, `unique = 1`, `allow_on_submit = 1`).
- **Key derivation and scope:**
  - Normalize the external number by trimming, collapsing internal whitespace runs to one space, and casefolding. Leave `external_invoice_key` unset (`NULL`) whenever the normalized number is empty, so ordinary invoices without an external number are unaffected.
  - Require `bill_date` whenever `bill_no` is non-empty on `Purchase Invoice` and require `external_invoice_date` whenever `external_invoice_no` is non-empty on `Sales Invoice` (including post-submit assignment). Requiring the issue date eliminates the cross-channel concurrent race where one delivery carries the issue date and a simultaneous delivery omits it. Ordinary invoices without an external number remain unrestricted.
  - Derive `external_invoice_key` as the SHA-256 hex digest of the canonical tuple `(direction, issuer, kind, issue_year, normalized_number)`:
    - Purchases scope by `(supplier, is_return, bill_date year, normalized bill_no)` — omitting `company` so a supplier invoice mistakenly booked under a second company in a multi-company site collides instead of double-booking.
    - Sales scope by `(company, is_return, external_invoice_date year, normalized external_invoice_no)` — omitting `customer` so the same externally issued sales invoice number attributed to a second customer in the same company collides as a conflict, while separate legal companies on one site keep independent series.
    - Separating `is_return` allows credit/debit notes to carry their own identity without colliding with the original invoice.
- **Lifecycle enforcement:**
  - On `validate`, ignore any caller-supplied `external_invoice_key`, enforce the required issue date for externally numbered invoices, recompute `external_invoice_key` from the authoritative fields, and reject collisions against live (`docstatus < 2`) invoices — checking both `external_invoice_key` and raw normalized fields (including pre-upgrade unkeyed or undated rows and renamed parties) — raising `DuplicateEntryError` naming the existing document (when readable by the caller).
  - Rely on MariaDB's `UNIQUE` index on `external_invoice_key` to settle concurrent inserts atomically in one transaction (Frappe stores empty unique values as `NULL`, permitting unlimited unkeyed and cancelled rows).
  - On `before_cancel` and `before_discard`, clear `external_invoice_key` to `NULL` while preserving `bill_no` / `external_invoice_no` for audit history, freeing the identity for an amended successor.
  - On `before_update_after_submit` for `Sales Invoice`, allow an empty `external_invoice_no` to be populated once (with uniqueness validation and DB unique index enforcement), and reject any later change to `external_invoice_no` or `external_invoice_date` so corrections go through cancel-and-amend.
- **Procedure boundary:**
  - Keep delivery verification, replay-versus-conflict classification, order/receipt/project matching, payment holds, and missing-copy reconciliation in shared ERPNext operating procedure `erpnext/procedure/record-external-invoice`, leaving business-specific policy, posting delegation, storage placement, and intake transport with their respective owners.

## Consequences

- **Atomic race safety with no new agent surface:** Concurrent arrivals and retries across email, webhook, API retrieval, or Desk settle inside the invoice insert/update transaction through standard `create_document` and `update_document` calls (`project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface`).
- **Zero Worker access expansion:** `Purchase Invoice` and `Sales Invoice` carry empty `custom_perms` in their blueprint manifests and remain inaccessible to the `Worker` profile (`erpnext/spec/access-profiles`).
- **Backward compatibility without backfill:** Existing sites upgrade through `bench migrate` with no data migration; pre-upgrade unkeyed or undated `Purchase Invoice` rows remain protected by the `validate` raw-field lookup and can still be paid or cancelled, and ordinary invoices without an external number continue working unchanged. One visible constraint applies to new writes: saving a `Purchase Invoice` with `bill_no` (or a `Sales Invoice` with `external_invoice_no`) now requires its corresponding issue date (`bill_date` / `external_invoice_date`).
- **Schema footprint on two core DocTypes:** `site_blueprint` now declares `Custom Field` entries in `custom/purchase_invoice.json` and `custom/sales_invoice.json` (`is_system_generated = 0`) and document hooks that must be reviewed on every pinned ERPNext/Frappe upgrade (`project/erpnext-ops/procedure/upgrade-bench-image`). Under `project/erpnext-ops/adr/0005-drift-aware-blueprint-apply`, blueprint schema fields always converge while permission tables stay untouched on these two DocTypes.
- **Known residual limits handled by procedure:**
  - Replaying a cancelled invoice with no active successor succeeds at the database layer because cancellation frees `external_invoice_key` for legitimate amendments; `erpnext/procedure/record-external-invoice` searches cancelled documents before creating.
  - Deleting a draft leaves no history readable by business roles; the procedure records rejections on the party or source trail before deletion.
  - Duplicate supplier master records, misread invoice numbers, or two external sales issuers sharing an unprefixed series cannot be caught by the key alone; the procedure uses secondary party/date/amount searches and relies on company configuration to prefix overlapping issuer series.
  - A conflict recorded against an existing draft is surfaced via comment and `ToDo` rather than blocked server-side from submission; authorized review owns resolution.
  - Under strict InnoDB snapshot isolation, the losing transaction in a concurrent race may surface a deadlock error rather than `DuplicateEntryError`; `erpnext/procedure/record-external-invoice` requires searching native state again after any failed or ambiguous write (`erpnext/procedure/resume-from-native-state`).
- **Upstream-first removal condition:** Once a pinned upstream ERPNext release enforces atomic database-level supplier-invoice uniqueness scoped by supplier, document kind, and issue year across drafts and submissions (and sets `no_copy` on `bill_no`), the `Purchase Invoice` portion of `external_invoice_hooks` can be retired while keeping the `Sales Invoice` product fields and hooks (`project/erpnext-ops/policy/upstream-first`).

## Alternatives Considered

- **Procedures only with native `bill_no` and `remarks`.** Rejected: `Sales Invoice` has no indexed external invoice field (`po_no` belongs to customer purchase orders), and check-then-create procedures cannot survive concurrent arrivals across channels.
- **Enable native `Accounts Settings.check_supplier_invoice_uniqueness`.** Rejected: covers `Purchase Invoice` only, relies on a racy Python `SELECT` before `INSERT`, scopes by `posting_date` fiscal year (missing year-boundary redelivery), and ignores `is_return`.
- **Use the external invoice number as the ERPNext document `name`.** Rejected: collides with company naming series, fails when a cancelled invoice keeps its `name` and amendments acquire `-1` suffixes, and exposes arbitrary supplier formatting to Frappe document naming constraints.
- **Dedicated external-invoice registry DocType in `site_blueprint`.** Rejected: introduces a second durable record whose claim can outlive a failed invoice creation, requires syncing state on cancel/delete/amend, and is bypassed by direct Desk or ERPNext mapper writes unless invoices carry hooks anyway. Unbookable documents awaiting resolution are already handled cleanly by native `ToDo` and private evidence links on the party or source order.
- **Custom idempotent find-or-create whitelisted method.** Rejected: creates a parallel write surface outside `project/erpnext-ops/adr/0001-frappe-mcp-server-is-the-erp-agent-surface` and duplicates native mapper/create semantics while achieving no stronger guarantee than atomic refusal plus `erpnext/procedure/resume-from-native-state`.
