"""Whitelisted stock valuation and cost-rate guards for site_blueprint."""

from collections.abc import Callable, MutableMapping
from typing import TYPE_CHECKING, TypeVar

import frappe
from frappe.model import get_permitted_fields

_F = TypeVar("_F", bound=Callable[..., object])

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

else:
    from erpnext.stock.doctype.stock_entry.stock_entry import (
        get_warehouse_details as _upstream_get_warehouse_details,
    )
    from erpnext.stock.get_item_details import (
        get_valuation_rate as _upstream_get_valuation_rate,
    )
    from erpnext.stock.utils import (
        get_incoming_rate as _upstream_get_incoming_rate,
    )
    from erpnext.stock.utils import (
        get_stock_balance as _upstream_get_stock_balance,
    )

    _whitelist = frappe.whitelist


def _has_field_read(doctype: str, fieldname: str, *, parenttype: str | None = None) -> bool:
    permitted: set[str] | list[str] = get_permitted_fields(
        doctype,
        parenttype=parenttype,
        permission_type="read",
        ignore_virtual=True,
    )
    return fieldname in permitted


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
    return _upstream_get_valuation_rate(item_code, company, warehouse=warehouse)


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
    return _upstream_get_stock_balance(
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
    if not _can_read_stock_valuation_rates():
        _upstream_get_incoming_rate(args, raise_error_if_no_rate=False, fallbacks=False)
        return 0.0
    return _upstream_get_incoming_rate(
        args,
        raise_error_if_no_rate=raise_error_if_no_rate,
        fallbacks=fallbacks,
    )


@_whitelist()
def get_warehouse_details(args: object) -> object:
    """Preserve warehouse actual_qty while zeroing rate fields for callers without valuation-rate read."""
    result = _upstream_get_warehouse_details(args)
    if not _can_read_stock_valuation_rates() and isinstance(result, MutableMapping):
        if "basic_rate" in result:
            result["basic_rate"] = 0.0
        if "valuation_rate" in result:
            result["valuation_rate"] = 0.0
    return result
