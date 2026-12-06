"""Routes through the real application: guarded by the orders permission, honest about configuration."""

from types import SimpleNamespace

import pytest

from app.core.exceptions import EntityNotFoundError
from app.plugins.amazon.client import AmazonAPIError
from app.plugins.amazon.errors import AmazonOrderNotImportedError, AmazonShipmentError
from app.plugins.amazon.models import AmazonShipmentORM
from app.plugins.amazon.shipments import ShipmentConfirmer
from tests.conftest import admin_headers, client, customer_headers, db_session, registered_customer, setup_test_db  # noqa: F401

BASE = "/api/v1/plugins/amazon"


def test_routes_require_staff(client, customer_headers):
    assert client.get(f"{BASE}/status").status_code in (401, 403)
    assert client.post(f"{BASE}/import").status_code in (401, 403)
    assert client.get(f"{BASE}/status", headers=customer_headers).status_code == 403
    assert client.post(f"{BASE}/import", headers=customer_headers).status_code == 403
    assert client.post(f"{BASE}/orders/1/shipment", headers=customer_headers).status_code == 403


def test_staff_sees_status_and_unconfigured_import_is_refused(client, admin_headers):
    status = client.get(f"{BASE}/status", headers=admin_headers)
    assert status.status_code == 200 and status.json()["configured"] is False and status.json()["has_run"] is False
    refused = client.post(f"{BASE}/import", headers=admin_headers)
    assert refused.status_code == 422 and "not configured" in refused.json()["detail"]
    assert client.post(f"{BASE}/orders/1/shipment", headers=admin_headers).status_code == 422


class Gateway:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail
    def get_order(self, oid): return {"MarketplaceId": "M"}
    def order_items(self, oid): return [{"OrderItemId": "1", "QuantityOrdered": 2, "QuantityShipped": 0}, {"OrderItemId": "2", "QuantityOrdered": 1, "QuantityShipped": 1}]
    def confirm_shipment(self, oid, body):
        if self.fail:
            raise AmazonAPIError("nope", 400)
        self.sent.append((oid, body))


class Log:
    def __init__(self): self.rows = {}
    def for_order(self, oid): return self.rows.get(oid)
    def add(self, row): self.rows[row.order_id] = row; return row


def _confirmer(gateway, order=None, tracking=None, log=None):
    order = order if order is not None else SimpleNamespace(external_source="amazon", external_reference="A1")
    tracking = {"carrier_name": "BRT", "tracking_code": "TRK1"} if tracking is None else tracking
    return ShipmentConfirmer(gateway, log or Log(), lambda oid: order, lambda oid: tracking or None)


def test_shipment_confirmation_sends_tracking_once():
    gateway, log = Gateway(), Log()
    confirmer = _confirmer(gateway, log=log)
    first = confirmer.confirm(5)
    again = confirmer.confirm(5)
    assert first is again and len(gateway.sent) == 1
    oid, body = gateway.sent[0]
    package = body["packageDetail"]
    assert oid == "A1" and body["marketplaceId"] == "M"
    assert (package["trackingNumber"], package["carrierName"]) == ("TRK1", "BRT")
    assert package["orderItems"] == [{"orderItemId": "1", "quantity": 2}]  # the fully shipped item is left out


def test_shipment_confirmation_refusals():
    with pytest.raises(AmazonOrderNotImportedError):
        _confirmer(Gateway(), order=SimpleNamespace(external_source="bol", external_reference="x")).confirm(1)
    with pytest.raises(AmazonShipmentError, match="tracking"):
        _confirmer(Gateway(), tracking={"carrier_name": "", "tracking_code": ""}).confirm(1)
    with pytest.raises(AmazonShipmentError, match="refused"):
        _confirmer(Gateway(fail=True)).confirm(1)
    c = ShipmentConfirmer(Gateway(), Log(), lambda oid: None, lambda oid: None)
    with pytest.raises(EntityNotFoundError):
        c.confirm(1)
