"""Shipment confirmation back to Amazon (tracking number + carrier), sent once per order."""

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Protocol

from app.core.exceptions import EntityNotFoundError
from app.plugins.amazon.client import AmazonAPIError
from app.plugins.amazon.errors import AmazonOrderNotImportedError, AmazonShipmentError
from app.plugins.amazon.mapper import SOURCE
from app.plugins.amazon.models import AmazonShipmentORM


class ShipmentGateway(Protocol):
    def get_order(self, order_id: str) -> Dict[str, Any]: ...
    def order_items(self, order_id: str) -> List[Dict[str, Any]]: ...
    def confirm_shipment(self, order_id: str, body: Dict[str, Any]) -> None: ...


class ShipmentLog(Protocol):
    def for_order(self, order_id: int) -> Optional[AmazonShipmentORM]: ...
    def add(self, shipment: AmazonShipmentORM) -> Any: ...


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ShipmentConfirmer:
    def __init__(
        self,
        gateway: ShipmentGateway,
        log: ShipmentLog,
        order_lookup: Callable[[int], Any],
        tracking_lookup: Callable[[int], Optional[Dict[str, str]]],
        clock: Callable[[], datetime] = _utcnow,
    ):
        self._gateway, self._log, self._order, self._tracking, self._clock = gateway, log, order_lookup, tracking_lookup, clock

    def confirm(self, order_id: int) -> AmazonShipmentORM:
        done = self._log.for_order(order_id)
        if done is not None:
            return done
        order = self._order(order_id)
        if order is None:
            raise EntityNotFoundError("Order not found.")
        if getattr(order, "external_source", None) != SOURCE or not getattr(order, "external_reference", None):
            raise AmazonOrderNotImportedError("This order was not imported from Amazon.")
        tracking = self._tracking(order_id)
        if not tracking or not tracking.get("tracking_code"):
            raise AmazonShipmentError("The order has no tracking number yet: create the shipping label first.")
        reference = str(order.external_reference)
        try:
            marketplace = str(self._gateway.get_order(reference).get("MarketplaceId") or "")
            items = [
                {"orderItemId": item["OrderItemId"], "quantity": int(item.get("QuantityOrdered") or 0) - int(item.get("QuantityShipped") or 0)}
                for item in self._gateway.order_items(reference) if item.get("OrderItemId")
            ]
            items = [i for i in items if i["quantity"] > 0]
            if not marketplace or not items:
                raise AmazonShipmentError("Amazon has nothing left to ship for this order.")
            carrier = tracking.get("carrier_name") or ""
            package = {
                "packageReferenceId": "1", "carrierCode": "Other", "carrierName": carrier or "Other",
                "trackingNumber": tracking["tracking_code"], "shipDate": self._clock().strftime("%Y-%m-%dT%H:%M:%SZ"), "orderItems": items,
            }
            self._gateway.confirm_shipment(reference, {"marketplaceId": marketplace, "packageDetail": package})
        except AmazonAPIError as exc:
            raise AmazonShipmentError(f"Amazon refused the shipment confirmation: {exc}") from exc
        return self._log.add(AmazonShipmentORM(
            order_id=order_id, amazon_order_id=reference, carrier=carrier[:80] or None, tracking_number=tracking["tracking_code"][:120],
        ))
