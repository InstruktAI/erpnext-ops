"""Lifecycle hooks enforcing duplicate-safe externally issued invoice identity.

Purchase Invoice reuses native `bill_no` / `bill_date` and adds a unique derived
`external_invoice_key` scoped by `(supplier, kind, issue_year, normalized_bill_no)`.
Sales Invoice adds `external_invoice_no`, `external_invoice_date`, and a unique derived
`external_invoice_key` scoped by `(company, kind, issue_year, normalized_external_invoice_no)`.

Validation rejects duplicates against both keyed and legacy unkeyed live records (`docstatus < 2`),
while the MariaDB UNIQUE index on `external_invoice_key` settles concurrent inserts atomically.
Cancellation and draft discard clear `external_invoice_key` to NULL so an amended successor can
claim the identity cleanly while keeping printed invoice numbers intact for audit history.
"""

import hashlib
import json
import re
from typing import Literal, Protocol

import frappe
from frappe.utils import cint, getdate

_WHITESPACE = re.compile(r"\s+")
Direction = Literal["purchase", "sales"]


class InvoiceDocument(Protocol):
    """Subset of a Frappe Purchase Invoice or Sales Invoice document."""

    doctype: str
    name: str | None

    def get(self, key: str) -> object: ...

    def set(self, key: str, value: object) -> None: ...

    def db_set(self, fieldname: str, value: object, *, update_modified: bool = True) -> None: ...


def _as_optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def normalize_external_invoice_no(value: str | None) -> str:
    """Normalize an external invoice number by trimming, collapsing spaces, and casefolding."""
    if not value:
        return ""
    return _WHITESPACE.sub(" ", value.strip()).casefold()


def _normalize_scope(value: str | None) -> str:
    if not value:
        return ""
    return _WHITESPACE.sub(" ", value.strip()).casefold()


def _issue_year(value: object) -> str:
    if not value:
        return ""
    parsed = getdate(value)
    return str(parsed.year)


def _iso_date(value: object) -> str:
    if not value:
        return ""
    return str(getdate(value))


def _years_compatible(year_a: str, year_b: str) -> bool:
    return not year_a or not year_b or year_a == year_b


def compute_external_invoice_key(
    *,
    direction: Direction,
    issuer: str | None,
    is_return: bool,
    issue_date: object,
    number: str | None,
) -> str | None:
    """Derive the canonical SHA-256 uniqueness key, or None when no external number is set."""
    normalized_number = normalize_external_invoice_no(number)
    normalized_issuer = _normalize_scope(issuer)
    if not normalized_number or not normalized_issuer:
        return None
    kind = "return" if is_return else "invoice"
    year = _issue_year(issue_date)
    payload = json.dumps(
        [direction, normalized_issuer, kind, year, normalized_number],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _find_duplicate_invoice(
    *,
    doctype: str,
    doc_name: str | None,
    scope_field: str,
    scope_value: str,
    number_field: str,
    date_field: str,
    is_return: bool,
    normalized_number: str,
    issue_year: str,
    key: str,
) -> str | None:
    """Find an existing live (`docstatus < 2`) invoice colliding by key or raw normalized identity."""
    current_name = doc_name or ""
    by_key = frappe.db.get_value(
        doctype,
        {
            "external_invoice_key": key,
            "docstatus": ["<", 2],
            "name": ["!=", current_name],
        },
        "name",
    )
    if by_key:
        return str(by_key)

    candidates = frappe.get_all(
        doctype,
        filters={
            scope_field: scope_value,
            "is_return": 1 if is_return else 0,
            "docstatus": ["<", 2],
            number_field: ["is", "set"],
        },
        fields=["name", number_field, date_field],
        limit_page_length=0,
        ignore_permissions=True,
    )
    for row in candidates:
        candidate_name = str(row.get("name") or "")
        if not candidate_name or candidate_name == current_name:
            continue
        if normalize_external_invoice_no(_as_optional_str(row.get(number_field))) != normalized_number:
            continue
        if _years_compatible(issue_year, _issue_year(row.get(date_field))):
            return candidate_name
    return None


def _raise_duplicate(doctype: str, existing_name: str) -> None:
    if frappe.has_permission(doctype, "read", existing_name):
        message = frappe._("External invoice identity already exists in {0} {1}.").format(doctype, existing_name)
    else:
        message = frappe._("External invoice identity already exists in another {0}.").format(doctype)
    frappe.throw(
        message,
        exc=frappe.DuplicateEntryError,
        title=frappe._("Duplicate External Invoice"),
    )


def _validate_invoice(
    doc: InvoiceDocument,
    *,
    direction: Direction,
    scope_field: str,
    number_field: str,
    date_field: str,
    date_label: str,
    number_label: str,
) -> None:
    if cint(doc.get("docstatus")) == 2:
        doc.set("external_invoice_key", None)
        return

    issuer = _as_optional_str(doc.get(scope_field))
    raw_number = _as_optional_str(doc.get(number_field))
    normalized_number = normalize_external_invoice_no(raw_number)
    issue_date = doc.get(date_field)
    is_return = bool(cint(doc.get("is_return")))

    if normalized_number and not issue_date:
        frappe.throw(
            frappe._("{0} is required when {1} is set.").format(date_label, number_label),
            exc=frappe.ValidationError,
            title=frappe._("Missing External Invoice Date"),
        )

    key = compute_external_invoice_key(
        direction=direction,
        issuer=issuer,
        is_return=is_return,
        issue_date=issue_date,
        number=raw_number,
    )
    doc.set("external_invoice_key", key)
    if key is None or issuer is None:
        return

    existing = _find_duplicate_invoice(
        doctype=doc.doctype,
        doc_name=doc.name,
        scope_field=scope_field,
        scope_value=issuer,
        number_field=number_field,
        date_field=date_field,
        is_return=is_return,
        normalized_number=normalized_number,
        issue_year=_issue_year(issue_date),
        key=key,
    )
    if existing:
        _raise_duplicate(doc.doctype, existing)


def validate_purchase_invoice(doc: InvoiceDocument, method: str | None = None) -> None:
    """Derive and enforce unique external invoice identity on Purchase Invoice."""
    _ = method
    _validate_invoice(
        doc,
        direction="purchase",
        scope_field="supplier",
        number_field="bill_no",
        date_field="bill_date",
        date_label="Supplier Invoice Date",
        number_label="Supplier Invoice No",
    )


def validate_sales_invoice(doc: InvoiceDocument, method: str | None = None) -> None:
    """Derive and enforce unique external invoice identity on Sales Invoice."""
    _ = method
    _validate_invoice(
        doc,
        direction="sales",
        scope_field="company",
        number_field="external_invoice_no",
        date_field="external_invoice_date",
        date_label="External Invoice Date",
        number_label="External Invoice No",
    )


def validate_sales_invoice_after_submit(doc: InvoiceDocument, method: str | None = None) -> None:
    """Allow setting external invoice identity once on a submitted Sales Invoice, then lock it."""
    _ = method
    previous = frappe.db.get_value(
        "Sales Invoice",
        doc.name,
        ["external_invoice_no", "external_invoice_date", "external_invoice_key"],
        as_dict=True,
    )
    previous_no = normalize_external_invoice_no(
        _as_optional_str(previous.get("external_invoice_no")) if previous else None
    )
    current_no = normalize_external_invoice_no(_as_optional_str(doc.get("external_invoice_no")))
    previous_date = _iso_date(previous.get("external_invoice_date") if previous else None)
    current_date = _iso_date(doc.get("external_invoice_date"))

    if previous_no:
        if current_no != previous_no or current_date != previous_date:
            frappe.throw(
                frappe._(
                    "External invoice identity on a submitted Sales Invoice cannot be changed; "
                    "cancel and amend the invoice instead."
                ),
                exc=frappe.ValidationError,
                title=frappe._("External Invoice Identity Immutable"),
            )
        stored_key = previous.get("external_invoice_key") if previous else None
        doc.set(
            "external_invoice_key",
            stored_key
            or compute_external_invoice_key(
                direction="sales",
                issuer=_as_optional_str(doc.get("company")),
                is_return=bool(cint(doc.get("is_return"))),
                issue_date=doc.get("external_invoice_date"),
                number=_as_optional_str(doc.get("external_invoice_no")),
            ),
        )
        return

    _validate_invoice(
        doc,
        direction="sales",
        scope_field="company",
        number_field="external_invoice_no",
        date_field="external_invoice_date",
        date_label="External Invoice Date",
        number_label="External Invoice No",
    )


def clear_external_invoice_key(doc: InvoiceDocument, method: str | None = None) -> None:
    """Clear derived external_invoice_key on cancel so an amended invoice can reclaim the identity."""
    _ = method
    doc.set("external_invoice_key", None)


def clear_external_invoice_key_on_discard(doc: InvoiceDocument, method: str | None = None) -> None:
    """Clear derived external_invoice_key on draft discard (`discard()` skips `db_update()`)."""
    _ = method
    doc.set("external_invoice_key", None)
    doc.db_set("external_invoice_key", None, update_modified=False)
