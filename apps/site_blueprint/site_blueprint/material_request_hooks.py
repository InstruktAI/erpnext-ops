"""Whitelisted Material Request status, pricing-helper, and mapping guards for site_blueprint."""

from collections.abc import Callable, Mapping, MutableMapping
from typing import TYPE_CHECKING, Protocol, TypeVar

import frappe
from frappe.model import get_permitted_fields

from .permlevel import has_field_read

_F = TypeVar("_F", bound=Callable[..., object])

_PRICE_NUMERIC_KEYS: tuple[str, ...] = (
    "price_list_rate",
    "base_price_list_rate",
    "rate",
    "base_rate",
    "amount",
    "base_amount",
    "net_rate",
    "net_amount",
    "last_purchase_rate",
    "valuation_rate",
    "blanket_order_rate",
    "discount_percentage",
    "discount_amount",
    "margin_rate_or_amount",
    "gross_profit",
    "rate_with_margin",
    "base_rate_with_margin",
)

_PRICE_METADATA_DEFAULTS: dict[str, object] = {
    "pricing_rules": "",
    "pricing_rule_for": "",
    "margin_type": "",
    "blanket_order": None,
    "has_margin": False,
    "has_pricing_rule": False,
    "free_item_data": [],
}


class MaterialRequestDocument(Protocol):
    """Subset of ERPNext's MaterialRequest document used by the status-transition guard."""

    def check_permission(self, permtype: str = "read") -> None: ...

    def update_status(self, status: str) -> None: ...


class FieldLevelReadableDocument(Protocol):
    """Subset of a Frappe Document supporting field-level read permission stripping."""

    def apply_fieldlevel_read_permissions(self) -> None: ...


if TYPE_CHECKING:

    def _whitelist() -> Callable[[_F], _F]: ...

    def _upstream_get_item_details(
        ctx: object,
        doc: object = None,
        for_validate: bool | None = False,
        overwrite_warehouse: bool = True,
    ) -> object: ...

    def _upstream_apply_price_list(ctx: object, as_doc: bool = False, doc: object = None) -> object: ...

    def _upstream_get_batch_based_item_price(pctx: object, item_code: str) -> object: ...

    def _upstream_get_blanket_order_details(ctx: object) -> object: ...

    def _upstream_apply_pricing_rule(args: object, doc: object = None) -> object: ...

    def _upstream_remove_pricing_rule_for_item(
        pricing_rules: object,
        item_details: object,
        item_code: str | None = None,
        rate: object = None,
    ) -> object: ...

    def _upstream_remove_pricing_rules(item_list: object) -> object: ...

    def _upstream_make_stock_entry(
        source_name: str,
        target_doc: object = None,
    ) -> FieldLevelReadableDocument: ...

    def _upstream_make_in_transit_stock_entry(
        source_name: str,
        in_transit_warehouse: str,
    ) -> FieldLevelReadableDocument: ...

else:
    _whitelist = frappe.whitelist


def _can_read_material_request_prices() -> bool:
    """Return True when the current login holds read permission on Material Request Item prices."""
    permitted: set[str] | list[str] = get_permitted_fields(
        "Material Request Item",
        parenttype="Material Request",
        permission_type="read",
        ignore_virtual=True,
    )
    return "rate" in permitted


def _mapping_or_doc_has_material_request(value: object) -> bool:
    if isinstance(value, Mapping):
        if value.get("doctype") == "Material Request" or value.get("parenttype") == "Material Request":
            return True
        return any(
            _mapping_or_doc_has_material_request(nested)
            for nested in value.values()
            if not isinstance(nested, (str, bytes))
        )
    if isinstance(value, (list, tuple)):
        return any(_mapping_or_doc_has_material_request(item) for item in value if not isinstance(item, (str, bytes)))
    doctype: object = getattr(value, "doctype", None)
    parenttype: object = getattr(value, "parenttype", None)
    return doctype == "Material Request" or parenttype == "Material Request"


def _payload_has_material_request(payload: object) -> bool:
    if isinstance(payload, str):
        stripped = payload.strip()
        if not stripped or stripped[0] not in ("{", "["):
            return False
        parsed: object = frappe.parse_json(stripped)
        return _mapping_or_doc_has_material_request(parsed)
    return _mapping_or_doc_has_material_request(payload)


def _is_material_request_context(*payloads: object) -> bool:
    """Return True when any payload mapping targets Material Request."""
    return any(_payload_has_material_request(payload) for payload in payloads)


def _require_material_request_price_read(*payloads: object) -> None:
    """Refuse Material Request pricing-helper calls when the caller cannot read Material Request prices."""
    if _is_material_request_context(*payloads) and not _can_read_material_request_prices():
        frappe.throw(
            frappe._("You do not have permission to read Material Request prices"),
            frappe.PermissionError,
        )


def _strip_item_details_prices(result: MutableMapping[str, object]) -> None:
    """Zero numeric price/rate/amount/valuation fields and clear pricing metadata in place."""
    for key in _PRICE_NUMERIC_KEYS:
        if key in result:
            result[key] = 0.0
    for key, default in _PRICE_METADATA_DEFAULTS.items():
        if key in result:
            result[key] = list(default) if isinstance(default, list) else default


@_whitelist()
def update_status(name: str, status: str) -> None:
    """Require cancel permission alongside write before stopping or re-opening a Material Request."""
    material_request: MaterialRequestDocument = frappe.get_doc("Material Request", name)
    material_request.check_permission("write")
    material_request.check_permission("cancel")
    material_request.update_status(status)


@_whitelist()
def get_item_details(
    ctx: object,
    doc: object = None,
    for_validate: bool | None = False,
    overwrite_warehouse: bool = True,
) -> object:
    """Keep item defaults working on Material Request while stripping prices for callers without price read."""
    if TYPE_CHECKING:
        upstream = _upstream_get_item_details
    else:
        from erpnext.stock.get_item_details import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_item_details as upstream,
        )
    result = upstream(
        ctx,
        doc=doc,
        for_validate=for_validate,
        overwrite_warehouse=overwrite_warehouse,
    )
    if _is_material_request_context(ctx, doc) and isinstance(result, MutableMapping):
        if not _can_read_material_request_prices():
            _strip_item_details_prices(result)
        if "cost_center" in result and not (
            has_field_read("Material Request Item", "cost_center", parenttype="Material Request")
            and has_field_read("Project", "cost_center")
        ):
            result["cost_center"] = None
        if "expense_account" in result and not has_field_read(
            "Material Request Item", "expense_account", parenttype="Material Request"
        ):
            result["expense_account"] = None
    return result


@_whitelist()
def apply_price_list(ctx: object, as_doc: bool = False, doc: object = None) -> object:
    """Refuse apply_price_list on Material Request for callers without Material Request price read."""
    _require_material_request_price_read(ctx, doc)
    if TYPE_CHECKING:
        upstream = _upstream_apply_price_list
    else:
        from erpnext.stock.get_item_details import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            apply_price_list as upstream,
        )
    return upstream(ctx, as_doc=as_doc, doc=doc)


@_whitelist()
def get_batch_based_item_price(pctx: object, item_code: str) -> object:
    """Refuse get_batch_based_item_price on Material Request for callers without Material Request price read."""
    _require_material_request_price_read(pctx)
    if TYPE_CHECKING:
        upstream = _upstream_get_batch_based_item_price
    else:
        from erpnext.stock.get_item_details import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_batch_based_item_price as upstream,
        )
    return upstream(pctx, item_code)


@_whitelist()
def get_blanket_order_details(ctx: object) -> object:
    """Refuse get_blanket_order_details on Material Request for callers without Material Request price read."""
    _require_material_request_price_read(ctx)
    if TYPE_CHECKING:
        upstream = _upstream_get_blanket_order_details
    else:
        from erpnext.stock.get_item_details import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            get_blanket_order_details as upstream,
        )
    return upstream(ctx)


@_whitelist()
def apply_pricing_rule(args: object, doc: object = None) -> object:
    """Refuse apply_pricing_rule on Material Request for callers without Material Request price read."""
    _require_material_request_price_read(args, doc)
    if TYPE_CHECKING:
        upstream = _upstream_apply_pricing_rule
    else:
        from erpnext.accounts.doctype.pricing_rule.pricing_rule import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            apply_pricing_rule as upstream,
        )
    return upstream(args, doc=doc)


@_whitelist()
def remove_pricing_rule_for_item(
    pricing_rules: object,
    item_details: object,
    item_code: str | None = None,
    rate: object = None,
) -> object:
    """Refuse remove_pricing_rule_for_item on Material Request for callers without price read."""
    _require_material_request_price_read(item_details)
    if TYPE_CHECKING:
        upstream = _upstream_remove_pricing_rule_for_item
    else:
        from erpnext.accounts.doctype.pricing_rule.pricing_rule import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            remove_pricing_rule_for_item as upstream,
        )
    return upstream(
        pricing_rules,
        item_details,
        item_code=item_code,
        rate=rate,
    )


@_whitelist()
def remove_pricing_rules(item_list: object) -> object:
    """Refuse remove_pricing_rules on Material Request for callers without Material Request price read."""
    _require_material_request_price_read(item_list)
    if TYPE_CHECKING:
        upstream = _upstream_remove_pricing_rules
    else:
        from erpnext.accounts.doctype.pricing_rule.pricing_rule import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            remove_pricing_rules as upstream,
        )
    return upstream(item_list)


@_whitelist()
def make_stock_entry(source_name: str, target_doc: object = None) -> FieldLevelReadableDocument:
    """Strip field-level hidden valuation fields on unsaved Stock Entries mapped from Material Request."""
    if TYPE_CHECKING:
        upstream = _upstream_make_stock_entry
    else:
        from erpnext.stock.doctype.material_request.material_request import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            make_stock_entry as upstream,
        )
    doc = upstream(source_name, target_doc=target_doc)
    doc.apply_fieldlevel_read_permissions()
    return doc


@_whitelist()
def make_in_transit_stock_entry(source_name: str, in_transit_warehouse: str) -> FieldLevelReadableDocument:
    """Strip field-level hidden valuation fields on unsaved in-transit Stock Entries from Material Request."""
    if TYPE_CHECKING:
        upstream = _upstream_make_in_transit_stock_entry
    else:
        from erpnext.stock.doctype.material_request.material_request import (  # noqa: PLC0415 — keep upstream callable out of module scope to prevent whitelisted alias path
            make_in_transit_stock_entry as upstream,
        )
    doc = upstream(source_name, in_transit_warehouse)
    doc.apply_fieldlevel_read_permissions()
    return doc
