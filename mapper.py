"""Amazon order JSON -> the core's ``ExternalOrder`` (pure: no I/O)."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.services.marketplace import ExternalBuyer, ExternalLine, ExternalOrder

SOURCE = "amazon"
IMPORTABLE_STATUSES = ("Unshipped", "PartiallyShipped")  # paid by the buyer and still to be shipped by the seller
CENT = Decimal("0.01")


class OrderSkipped(Exception):
    """The order is not for this store to import (cancelled, unpaid, shipped by Amazon, ...); not an error."""


class OrderUnmappable(Exception):
    """The order is importable but its data is incomplete or inconsistent."""


def skip_reason(order: Mapping[str, Any]) -> Optional[str]:
    status = str(order.get("OrderStatus") or "")
    if status not in IMPORTABLE_STATUSES:
        return f"status {status or 'unknown'}"
    if str(order.get("FulfillmentChannel") or "").upper() == "AFN":
        return "fulfilled by Amazon (FBA)"
    if order.get("IsReplacementOrder") in (True, "true", "True"):
        return "replacement order"
    return None


def _amount(money: Any) -> Decimal:
    if not isinstance(money, Mapping) or money.get("Amount") in (None, ""):
        return Decimal("0")
    try:
        return Decimal(str(money["Amount"]))
    except (InvalidOperation, ValueError):
        raise OrderUnmappable("Invalid amount in the Amazon order.")


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _buyer(order: Mapping[str, Any]) -> ExternalBuyer:
    address = order.get("ShippingAddress") or {}
    info = order.get("BuyerInfo") or {}
    lines = [_text(address.get(k)) for k in ("AddressLine1", "AddressLine2", "AddressLine3")]
    return ExternalBuyer(
        name=_text(address.get("Name")) or _text(info.get("BuyerName")),
        address=", ".join(part for part in lines if part),
        city=_text(address.get("City")),
        postal_code=_text(address.get("PostalCode")),
        country=_text(address.get("CountryCode")).upper(),
        email=_text(info.get("BuyerEmail")) or None,
        phone=_text(address.get("Phone")) or None,
    )


def _lines(items: Sequence[Mapping[str, Any]]) -> tuple:
    """One line per item still to ship; the unit price is what the buyer paid (after promotions), VAT included."""
    lines: List[ExternalLine] = []
    for item in items:
        ordered = int(item.get("QuantityOrdered") or 0)
        remaining = ordered - int(item.get("QuantityShipped") or 0)
        if ordered <= 0 or remaining <= 0:
            continue
        sku = _text(item.get("SellerSKU"))
        if not sku:
            raise OrderUnmappable("An item of the Amazon order has no SKU.")
        if not isinstance(item.get("ItemPrice"), Mapping):
            raise OrderUnmappable(f"The price of item {sku} is not available yet.")
        paid = _amount(item["ItemPrice"]) - _amount(item.get("PromotionDiscount"))
        unit = (paid / ordered).quantize(CENT, ROUND_HALF_UP)
        lines.append(ExternalLine(sku=sku, quantity=remaining, unit_price=float(max(unit, Decimal("0")))))
    return tuple(lines)


def _currency(order: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> str:
    codes = {
        str(money.get("CurrencyCode") or "").upper()
        for item in items for money in (item.get("ItemPrice"), item.get("ShippingPrice")) if isinstance(money, Mapping)
    }
    codes.discard("")
    if len(codes) > 1:
        raise OrderUnmappable("The Amazon order mixes currencies.")
    if codes:
        return codes.pop()
    return str((order.get("OrderTotal") or {}).get("CurrencyCode") or "EUR").upper()


def _shipping(items: Sequence[Mapping[str, Any]]) -> float:
    total = sum((_amount(i.get("ShippingPrice")) - _amount(i.get("ShippingDiscount")) for i in items), Decimal("0"))
    return float(max(total, Decimal("0")).quantize(CENT, ROUND_HALF_UP))


def map_order(order: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> ExternalOrder:
    """The order to import. Raises ``OrderSkipped`` when it must not be imported, ``OrderUnmappable`` when the data is unusable."""
    reason = skip_reason(order)
    if reason:
        raise OrderSkipped(reason)
    reference = _text(order.get("AmazonOrderId"))
    if not reference:
        raise OrderUnmappable("The Amazon order has no id.")
    lines = _lines(items)
    if not lines:
        raise OrderSkipped("nothing left to ship")
    buyer = _buyer(order)
    if not (buyer.name and buyer.address and buyer.city and len(buyer.country) == 2):
        raise OrderUnmappable(f"Amazon order {reference} has no complete shipping address.")
    return ExternalOrder(
        source=SOURCE, reference=reference, buyer=buyer, lines=lines,
        shipping_cost=_shipping(items), currency=_currency(order, items),
    )
