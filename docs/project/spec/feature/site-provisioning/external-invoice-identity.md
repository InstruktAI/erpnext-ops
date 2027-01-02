---
description: Duplicate-safe externally issued invoice identity on Purchase Invoice and Sales Invoice, enforced across replays, concurrent arrivals, cancellations, amendments, credits, and role boundaries.
delivered_by:
  - reconcile-external-invoices
---

# External Invoice Identity — Spec

## What it is

Defines the reusable site-level contract that `site_blueprint` enforces on `Purchase Invoice` and `Sales Invoice` so each externally issued business invoice resolves to at most one active ERPNext booking across email, webhook, API retrieval, manual entry, retries, and concurrent arrivals (`project/erpnext-ops/adr/0012-external-invoice-identity-on-the-invoice`).

This contract governs identity storage, normalization, atomic uniqueness, cancellation/discard release, post-submit completion on `Sales Invoice`, and access isolation. Intake transport, external legal issuance, matching logic, conflict resolution workflow, and company-specific posting delegation live outside this spec (`erpnext/procedure/record-external-invoice`).

## Canonical fields

### Identity representation and normalization

- **Purchase Invoice:** uses native Supplier Invoice No (`bill_no`, configured with `no_copy = 1` so debit-note mapping does not copy the original invoice number) and native Supplier Invoice Date (`bill_date`), backed by a hidden, read-only, `no_copy`, database-unique `external_invoice_key`.
- **Sales Invoice:** adds `external_invoice_no` (searchable `Data`, `no_copy = 1`, `allow_on_submit = 1`) and `external_invoice_date` (`Date`, `no_copy = 1`, `allow_on_submit = 1`), backed by a hidden, read-only, `no_copy`, database-unique `external_invoice_key` (`allow_on_submit = 1`).
- **Distinct from delivery references:** delivery identifiers (email message IDs, webhook delivery IDs, API cursors, file links) are never folded into the invoice identity key; repeated deliveries of one externally issued invoice produce the same key.
- **Canonical number normalization:** trims leading and trailing whitespace, collapses internal whitespace runs to a single space, and folds case. An empty normalized number yields no key (`NULL`), leaving ordinary invoices without an external number unrestricted.
- **Required issue date for external numbers:** whenever `bill_no` is non-empty on `Purchase Invoice`, `bill_date` is required; whenever `external_invoice_no` is non-empty on `Sales Invoice`, `external_invoice_date` is required (including post-submit assignment). Requiring the issue date eliminates the concurrent race where one delivery carries the issue date and a simultaneous delivery omits it (producing two different keys). Ordinary invoices without an external number remain unrestricted, and ambiguous arrivals lacking a verified issue date stay unresolved as follow-ups rather than booking incomplete identity.
- **Derived key scope:**
  - **Purchases:** scoped by `(supplier, document kind [invoice vs credit/debit note], issue year from bill_date, normalized bill_no)`. Company is omitted so a supplier invoice mistakenly booked to a second group company on one site collides.
  - **Sales:** scoped by `(company, document kind [invoice vs credit note], issue year from external_invoice_date, normalized external_invoice_no)`. Customer is omitted so the same externally issued invoice number attributed to a second customer in the same company collides as a conflict, while separate legal companies on one site keep independent series.

### Lifecycle and concurrency invariants

- **Server-derived key only:** any caller-supplied value for `external_invoice_key` is ignored on draft save and submission, and cannot override the derived key on post-submit updates (`project/erpnext-ops/adr/0012-external-invoice-identity-on-the-invoice`).
- **Atomic uniqueness across concurrent arrivals:** both validation-time lookup and the database `UNIQUE` index on `external_invoice_key` refuse a second active (`docstatus < 2`) invoice with the same identity, naming the existing invoice on validation refusal and letting the database settle simultaneous inserts without creating two active rows.
- **Legacy pre-upgrade compatibility:** validation-time lookup also inspects live invoices by normalized raw fields so pre-upgrade unkeyed `Purchase Invoice` rows (including any pre-upgrade rows lacking `bill_date`) and renamed parties still collide without requiring a data backfill.
- **Cancellation and draft discard release:** cancelling a submitted invoice or discarding a draft clears `external_invoice_key` to `NULL` while preserving the printed external number for audit history, allowing an amended successor to claim the identity cleanly.
- **Credit and debit note separation:** return documents (`is_return = 1`) use a distinct document-kind key segment and do not inherit the original invoice's external number when mapped, so a credit or debit note carrying its own number — or reusing the original invoice's number — neither collides with the original invoice nor collides across multiple partial returns.
- **Once-only post-submit identity on `Sales Invoice`:** a submitted `Sales Invoice` whose `external_invoice_no` was empty may have `external_invoice_no` together with its required `external_invoice_date` recorded once subject to the same uniqueness enforcement; once populated, neither field may be changed or cleared after submission (corrections require cancel-and-amend).
- **Role boundary preservation:** `site_blueprint` adds no permission grants for `Worker` on `Purchase Invoice` or `Sales Invoice`; `Worker` access remains denied (`erpnext/spec/access-profiles`).

## Known caveats

- Cancelling an invoice frees its unique key so an amendment can claim it; preventing an unintended fresh booking after cancellation relies on `erpnext/procedure/record-external-invoice` checking cancelled documents before creation.
- Under strict InnoDB snapshot isolation, the losing transaction of a concurrent race may surface a database deadlock error rather than `DuplicateEntryError`; callers resume by reading native state (`erpnext/procedure/resume-from-native-state`).

## Use cases

### UC-EII1: Repeated supplier invoice arrival is refused against the existing booking

```gherkin
Scenario: Repeated supplier invoice arrival is refused against the existing booking
  Given a company accounting user has recorded a supplier invoice with an externally issued supplier invoice number and issue date
  When another booking attempt arrives for the same supplier and supplier invoice number with differing capitalization, spacing, or a posting date in the next year
  Then ERPNext refuses to create a second Purchase Invoice and identifies the existing booking
  And only one active Purchase Invoice exists for that supplier invoice
```

### UC-EII2: Repeated externally issued customer invoice arrival collides across channels and conflicting customers

```gherkin
Scenario: Repeated externally issued customer invoice arrival collides across channels and conflicting customers
  Given a company accounting user has recorded a Sales Invoice carrying an externally issued invoice number and issue date
  When a second Sales Invoice attempt arrives for the same company and externally issued invoice number under a different customer
  Then ERPNext refuses to create a second Sales Invoice and identifies the existing booking
  And the original Sales Invoice retains its customer and Customer PO reference unchanged
```

### UC-EII3: Cancellation or draft discard releases the external identity for amendment while credits stay independent

```gherkin
Scenario: Cancellation or draft discard releases the external identity for amendment while credits stay independent
  Given a company accounting user has submitted an externally identified invoice and mapped a return credit or debit note against it
  When the return carries its own external number without inheriting the original number and the original invoice is later cancelled and amended with the original external identity
  Then the return saves independently without colliding with the original invoice
  And cancelling the original invoice preserves its printed external number while releasing the identity so the amended successor claims it cleanly
```

### UC-EII4: Submitted Sales Invoice accepts its external invoice identity once and locks it afterwards

```gherkin
Scenario: Submitted Sales Invoice accepts its external invoice identity once and locks it afterwards
  Given a company accounting user has submitted a Sales Invoice without an externally issued invoice number
  When the user records the externally issued invoice number and date after submission and then attempts to change that number
  Then the first assignment succeeds and participates in uniqueness checks
  And the subsequent modification is refused so corrections proceed through cancel-and-amend
```

### UC-EII5: Ordinary unnumbered invoices and distinct external invoices remain unrestricted

```gherkin
Scenario: Ordinary unnumbered invoices and distinct external invoices remain unrestricted
  Given a company accounting user creates ordinary Purchase Invoices and Sales Invoices without external invoice numbers
  And creates externally identified invoices that differ by supplier, company, or issue year
  Then ERPNext accepts every unnumbered invoice and every distinct externally identified invoice without false collisions
```

### UC-EII6: Worker logins remain barred from external invoice identity and invoice records

```gherkin
Scenario: Worker logins remain barred from external invoice identity and invoice records
  Given a staff member is signed in with the Worker role profile
  When that login attempts to read or create Purchase Invoices or Sales Invoices carrying external invoice identity
  Then ERPNext refuses every read and write request
```

## See Also

- [project/erpnext-ops/spec/domain/site-provisioning](../../domain/site-provisioning.md)
- [project/erpnext-ops/adr/0012-external-invoice-identity-on-the-invoice](../../../adr/0012-external-invoice-identity-on-the-invoice.md)
- [project/erpnext-ops/design/architecture/site-blueprint-packaging](../../../design/architecture/site-blueprint-packaging.md)
- [erpnext/procedure/record-external-invoice](../../../../domain/erpnext/procedure/record-external-invoice.md)
- [erpnext/spec/access-profiles](../../../../domain/erpnext/spec/access-profiles.md)
