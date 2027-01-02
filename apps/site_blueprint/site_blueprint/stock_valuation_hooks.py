"""Whitelisted permlevel-protected stock, item, and party helper guards for site_blueprint."""

from collections.abc import Callable, MutableMapping
from typing import TYPE_CHECKING, TypeVar

import frappe

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

_ITEM_RESTRICTED_FIELDS: tuple[str, ...] = (
    "valuation_rate",
    "standard_rate",
    "last_purchase_rate",
    "max_discount",
    "over_billing_allowance",
    "taxes",
)

_SUPPLIER_RESTRICTED_FIELDS: tuple[str, ...] = (
    "accounts",
    "default_currency",
    "default_price_list",
    "payment_terms",
    "tax_category",
    "tax_withholding_category",
    "tax_withholding_group",
)

_SUPPLIER_PARTY_DETAIL_STRIPPED_KEYS: tuple[str, ...] = (
    "buying_price_list",
    "credit_to",
    "currency",
    "debit_to",
    "due_date",
    "ignore_pricing_rule",
    "payment_terms_template",
    "plc_conversion_rate",
    "price_list_currency",
    "selling_price_list",
    "tax_category",
    "tax_withholding_category",
    "tax_withholding_group",
    "taxes_and_charges",
)


if TYPE_CHECKING:

    def _whitelist() -> Callable[[_F], _F]: ...

    def _upstream_get_valuation_rate(
        item_code: str,
        company: str,
        warehouse: str | None = None,
    ) -> object: ...

    def _upstream_get_stock_balance(
        item_code: str,
        warehouse: str,
        posting_date: object = None,
        posting_time: object = None,
        with_valuation_rate: object = False,
        with_serial_no: object = False,
        inventory_dimensions_dict: object = None,
    ) -> object: ...

    def _upstream_get_incoming_rate(
        args: object,
        raise_error_if_no_rate: bool = True,
        fallbacks: bool = True,
    ) -> object: ...

    def _upstream_get_warehouse_details(args: object) -> object: ...

    def _upstream_get_stock_item_details(
        warehouse: str,
        date: str,
        item: str | None = None,
        barcode: str | None = None,
    ) -> object: ...

    def _upstream_get_stock_value_by_item_group(
        chart_name: str | None = None,
        chart: object = None,
        no_cache: object = None,
        filters: object = None,
        from_date: object = None,
        to_date: object = None,
        timespan: object = None,
        time_interval: object = None,
        heatmap_year: object = None,
    ) -> object: ...

    def _upstream_item_get_item_details(
        item_code: str,
        company: str | None = None,
    ) -> object: ...

    def _upstream_get_party_details(
        party: str | None = None,
        account: str | None = None,
        party_type: str = "Customer",
        company: str | None = None,
        posting_date: object = None,
        bill_date: object = None,
        price_list: str | None = None,
        currency: str | None = None,
        doctype: str | None = None,
        ignore_permissions: object = False,
        fetch_payment_terms_template: object = True,
        party_address: str | None = None,
        company_address: str | None = None,
        shipping_address: str | None = None,
        dispatch_address: str | None = None,
        pos_profile: str | None = None,
        fallback_tax_template: object = False,
    ) -> object: ...

    def _upstream_get_payment_terms_template(
        party_name: str,
        party_type: str,
        company: str | None = None,
    ) -> object: ...

    def _upstream_get_address_tax_category(
        tax_category: str | None = None,
        billing_address: str | None = None,
        shipping_address: str | None = None,
        party_type: str | None = None,
        party: str | None = None,
        pos_profile: str | None = None,
    ) -> object: ...

    def _upstream_get_loyalty_program_details(
        customer: str,
        loyalty_program: str | None = None,
        expiry_date: object = None,
        company: str | None = None,
        silent: object = False,
        include_expired_entry: object = False,
    ) -> object: ...

    def _upstream_get_loyalty_program_details_with_points(
        customer: str,
        loyalty_program: str | None = None,
        expiry_date: object = None,
        company: str | None = None,
        silent: object = False,
        include_expired_entry: object = False,
        current_transaction_amount: object = 0,
    ) -> object: ...

    def _upstream_get_loyalty_programs(customer: str) -> object: ...

else:
    _whitelist = frappe.whitelist


def _can_read_stock_valuation_rates() -> bool:
    """Return True when the current login holds read permission on any blueprint stock valuation field."""
    return (
        has_field_read("Item", "valuation_rate")
        or has_field_read("Bin", "valuation_rate")
        or has_field_read("Stock Entry Detail", "basic_rate", parenttype="Stock Entry")
    )


def _require_stock_valuation_read() -> None:
    """Refuse direct stock valuation-rate lookups when the caller lacks valuation-rate read permission."""
    if not _can_read_stock_valuation_rates():
        frappe.throw(
            frappe._("You do not have permission to read stock valuation rates"),
            frappe.PermissionError,
        )


@_whitelist()
def get_valuation_rate(item_code: str, company: str, warehouse: str | None = None) -> object:
    """Refuse direct item valuation-rate lookups for callers without stock valuation read permission."""
    _require_stock_valuation_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_valuation_rate
    else:
        from erpnext.stock.get_item_details import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_valuation_rate as upstream,
        )
    return upstream(item_code, company, warehouse=warehouse)


@_whitelist()
def get_stock_balance(
    item_code: str,
    warehouse: str,
    posting_date: object = None,
    posting_time: object = None,
    with_valuation_rate: object = False,
    with_serial_no: object = False,
    inventory_dimensions_dict: object = None,
) -> object:
    """Allow stock quantity reads while refusing valuation-rate balance requests for unauthorized callers."""
    if with_valuation_rate:
        _require_stock_valuation_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_stock_balance
    else:
        from erpnext.stock.utils import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_stock_balance as upstream,
        )
    return upstream(
        item_code,
        warehouse,
        posting_date=posting_date,
        posting_time=posting_time,
        with_valuation_rate=with_valuation_rate,
        with_serial_no=with_serial_no,
        inventory_dimensions_dict=inventory_dimensions_dict,
    )


@_whitelist()
def get_incoming_rate(
    args: object,
    raise_error_if_no_rate: bool = True,
    fallbacks: bool = True,
) -> object:
    """Keep upstream access checks and Desk Stock Entry edits working while withholding rates as 0.0."""
    if TYPE_CHECKING:
        upstream = _upstream_get_incoming_rate
    else:
        from erpnext.stock.utils import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_incoming_rate as upstream,
        )
    if not _can_read_stock_valuation_rates():
        upstream(args, raise_error_if_no_rate=False, fallbacks=False)
        return 0.0
    return upstream(
        args,
        raise_error_if_no_rate=raise_error_if_no_rate,
        fallbacks=fallbacks,
    )


@_whitelist()
def get_warehouse_details(args: object) -> object:
    """Preserve warehouse actual_qty while zeroing basic_rate for callers without valuation-rate read."""
    if TYPE_CHECKING:
        upstream = _upstream_get_warehouse_details
    else:
        from erpnext.stock.doctype.stock_entry.stock_entry import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_warehouse_details as upstream,
        )
    result = upstream(args)
    if not _can_read_stock_valuation_rates() and isinstance(result, MutableMapping) and "basic_rate" in result:
        result["basic_rate"] = 0.0
    return result


@_whitelist()
def get_stock_item_details(
    warehouse: str,
    date: str,
    item: str | None = None,
    barcode: str | None = None,
) -> object:
    """Refuse quick stock balance lookups for callers without Bin.stock_value read; import upstream locally to bind no module alias."""
    if not has_field_read("Bin", "stock_value"):
        frappe.throw(
            frappe._("You do not have permission to read stock values"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_stock_item_details
    else:
        from erpnext.stock.doctype.quick_stock_balance.quick_stock_balance import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_stock_item_details as upstream,
        )
    return upstream(warehouse, date, item=item, barcode=barcode)


@_whitelist()
def get_stock_value_by_item_group(
    chart_name: str | None = None,
    chart: object = None,
    no_cache: object = None,
    filters: object = None,
    from_date: object = None,
    to_date: object = None,
    timespan: object = None,
    time_interval: object = None,
    heatmap_year: object = None,
) -> object:
    """Refuse stock-value chart lookups before @cache_source runs when caller lacks Bin.stock_value read; import upstream locally."""
    if not has_field_read("Bin", "stock_value"):
        frappe.throw(
            frappe._("You do not have permission to read stock values"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_stock_value_by_item_group
    else:
        from erpnext.stock.dashboard_chart_source.stock_value_by_item_group.stock_value_by_item_group import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get as upstream,
        )
    return upstream(
        chart_name=chart_name,
        chart=chart,
        no_cache=no_cache,
        filters=filters,
        from_date=from_date,
        to_date=to_date,
        timespan=timespan,
        time_interval=time_interval,
        heatmap_year=heatmap_year,
    )


@_whitelist()
def get_item_details(item_code: str, company: str | None = None) -> object:
    """Refuse unfiltered Item.as_dict() lookups unless caller can read all permlevel-3 Item fields; import upstream locally."""
    if not all(has_field_read("Item", fieldname) for fieldname in _ITEM_RESTRICTED_FIELDS):
        frappe.throw(
            frappe._("You do not have permission to read hidden item pricing fields"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_item_get_item_details
    else:
        from erpnext.stock.doctype.item.item import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_item_details as upstream,
        )
    return upstream(item_code, company=company)


@_whitelist()
def get_party_details(
    party: str | None = None,
    account: str | None = None,
    party_type: str = "Customer",
    company: str | None = None,
    posting_date: object = None,
    bill_date: object = None,
    price_list: str | None = None,
    currency: str | None = None,
    doctype: str | None = None,
    ignore_permissions: object = False,
    fetch_payment_terms_template: object = True,
    party_address: str | None = None,
    company_address: str | None = None,
    shipping_address: str | None = None,
    dispatch_address: str | None = None,
    pos_profile: str | None = None,
    fallback_tax_template: object = False,
) -> object:
    """Refuse Customer party lookups without commission/sales_team read and strip hidden Supplier commercial fields; import upstream locally."""
    if party_type == "Customer" and not (
        has_field_read("Customer", "default_commission_rate") and has_field_read("Customer", "sales_team")
    ):
        frappe.throw(
            frappe._("You do not have permission to read customer commission details"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_party_details
    else:
        from erpnext.accounts.party import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_party_details as upstream,
        )
    result = upstream(
        party=party,
        account=account,
        party_type=party_type,
        company=company,
        posting_date=posting_date,
        bill_date=bill_date,
        price_list=price_list,
        currency=currency,
        doctype=doctype,
        ignore_permissions=ignore_permissions,
        fetch_payment_terms_template=fetch_payment_terms_template,
        party_address=party_address,
        company_address=company_address,
        shipping_address=shipping_address,
        dispatch_address=dispatch_address,
        pos_profile=pos_profile,
        fallback_tax_template=fallback_tax_template,
    )
    if (
        party_type == "Supplier"
        and isinstance(result, MutableMapping)
        and not all(has_field_read("Supplier", fieldname) for fieldname in _SUPPLIER_RESTRICTED_FIELDS)
    ):
        for key in _SUPPLIER_PARTY_DETAIL_STRIPPED_KEYS:
            result.pop(key, None)
    return result


@_whitelist()
def get_payment_terms_template(
    party_name: str,
    party_type: str,
    company: str | None = None,
) -> object:
    """Refuse payment-terms lookups when caller lacks read permission on the party's payment_terms field; import upstream locally."""
    if party_type in ("Customer", "Supplier"):
        allowed = has_field_read(party_type, "payment_terms")
    else:
        allowed = has_field_read("Customer", "payment_terms") and has_field_read("Supplier", "payment_terms")
    if not allowed:
        frappe.throw(
            frappe._("You do not have permission to read payment terms"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_payment_terms_template
    else:
        from erpnext.accounts.party import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_payment_terms_template as upstream,
        )
    return upstream(party_name, party_type, company=company)


@_whitelist()
def get_address_tax_category(
    tax_category: str | None = None,
    billing_address: str | None = None,
    shipping_address: str | None = None,
    party_type: str | None = None,
    party: str | None = None,
    pos_profile: str | None = None,
) -> object:
    """Refuse address/party tax-category lookups when caller lacks read permission on tax_category; import upstream locally."""
    allowed = has_field_read("Address", "tax_category")
    if party_type in ("Customer", "Supplier"):
        allowed = allowed and has_field_read(party_type, "tax_category")
    elif party:
        allowed = allowed and has_field_read("Customer", "tax_category") and has_field_read("Supplier", "tax_category")
    if not allowed:
        frappe.throw(
            frappe._("You do not have permission to read tax category"),
            frappe.PermissionError,
        )
    if TYPE_CHECKING:
        upstream = _upstream_get_address_tax_category
    else:
        from erpnext.accounts.party import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_address_tax_category as upstream,
        )
    return upstream(
        tax_category=tax_category,
        billing_address=billing_address,
        shipping_address=shipping_address,
        party_type=party_type,
        party=party,
        pos_profile=pos_profile,
    )


def _require_customer_loyalty_read() -> None:
    if not has_field_read("Customer", "loyalty_program"):
        frappe.throw(
            frappe._("You do not have permission to read customer loyalty program"),
            frappe.PermissionError,
        )


@_whitelist()
def get_loyalty_program_details(
    customer: str,
    loyalty_program: str | None = None,
    expiry_date: object = None,
    company: str | None = None,
    silent: object = False,
    include_expired_entry: object = False,
) -> object:
    """Refuse loyalty-program detail lookups when caller lacks Customer.loyalty_program read; import upstream locally."""
    _require_customer_loyalty_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_loyalty_program_details
    else:
        from erpnext.accounts.doctype.loyalty_program.loyalty_program import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_loyalty_program_details as upstream,
        )
    return upstream(
        customer,
        loyalty_program=loyalty_program,
        expiry_date=expiry_date,
        company=company,
        silent=silent,
        include_expired_entry=include_expired_entry,
    )


@_whitelist()
def get_loyalty_program_details_with_points(
    customer: str,
    loyalty_program: str | None = None,
    expiry_date: object = None,
    company: str | None = None,
    silent: object = False,
    include_expired_entry: object = False,
    current_transaction_amount: object = 0,
) -> object:
    """Refuse loyalty-program points lookups when caller lacks Customer.loyalty_program read; import upstream locally."""
    _require_customer_loyalty_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_loyalty_program_details_with_points
    else:
        from erpnext.accounts.doctype.loyalty_program.loyalty_program import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_loyalty_program_details_with_points as upstream,
        )
    return upstream(
        customer,
        loyalty_program=loyalty_program,
        expiry_date=expiry_date,
        company=company,
        silent=silent,
        include_expired_entry=include_expired_entry,
        current_transaction_amount=current_transaction_amount,
    )


@_whitelist()
def get_loyalty_programs(customer: str) -> object:
    """Refuse Sales Invoice loyalty-program list lookups when caller lacks Customer.loyalty_program read; import upstream locally."""
    _require_customer_loyalty_read()
    if TYPE_CHECKING:
        upstream = _upstream_get_loyalty_programs
    else:
        from erpnext.accounts.doctype.sales_invoice.sales_invoice import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_loyalty_programs as upstream,
        )
    return upstream(customer)
