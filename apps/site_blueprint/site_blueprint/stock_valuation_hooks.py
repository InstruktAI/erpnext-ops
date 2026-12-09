"""Whitelisted permlevel-protected stock, item, and party helper guards for site_blueprint."""

from collections.abc import Callable, MutableMapping, Sequence
from typing import TYPE_CHECKING, Protocol, TypeVar

import frappe

_F = TypeVar("_F", bound=Callable[..., object])

_ITEM_RESTRICTED_FIELDS: tuple[str, ...] = (
    "valuation_rate",
    "standard_rate",
    "last_purchase_rate",
    "max_discount",
    "over_billing_allowance",
    "taxes",
)


class _DocField(Protocol):
    """Minimal Frappe DocField shape read for permlevel evaluation."""

    permlevel: int | None


class _PermlevelMeta(Protocol):
    """Minimal Frappe Meta shape used to evaluate scalar and Table field read permlevels."""

    def get_field(self, fieldname: str) -> _DocField | None: ...

    def get_permlevel_access(
        self,
        permission_type: str = "read",
        parenttype: str | None = None,
    ) -> Sequence[int]: ...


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
    ) -> object: ...

else:
    _whitelist = frappe.whitelist


def _has_field_read(doctype: str, fieldname: str, *, parenttype: str | None = None) -> bool:
    """Evaluate live read access for scalar and Table fields via Meta.get_permlevel_access."""
    if frappe.session.user == "Administrator":
        return True
    meta: _PermlevelMeta = frappe.get_meta(doctype)
    df = meta.get_field(fieldname)
    if df is None:
        return False
    return int(df.permlevel or 0) in meta.get_permlevel_access("read", parenttype=parenttype)


def _can_read_stock_valuation_rates() -> bool:
    """Return True when the current login holds read permission on any blueprint stock valuation field."""
    return (
        _has_field_read("Item", "valuation_rate")
        or _has_field_read("Bin", "valuation_rate")
        or _has_field_read("Stock Entry Detail", "basic_rate", parenttype="Stock Entry")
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
    if not _has_field_read("Bin", "stock_value"):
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
    if not _has_field_read("Bin", "stock_value"):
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
    if not all(_has_field_read("Item", fieldname) for fieldname in _ITEM_RESTRICTED_FIELDS):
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
) -> object:
    """Refuse Customer party lookups without commission/sales_team read while preserving Supplier lookups; import upstream locally."""
    if party_type == "Customer" and not (
        _has_field_read("Customer", "default_commission_rate") and _has_field_read("Customer", "sales_team")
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
    return upstream(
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
    )
