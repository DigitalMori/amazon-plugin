"""The importer against the real core port (in-memory database)."""

import json
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from amazon_helpers import CONFIG, amazon_item, amazon_order
from app.core.collaborators import external_order_importer_for, order_repository_for
from app.db.models import Base, OrderORM, ProductORM, ProductVariantORM
from app.plugins.amazon.client import AmazonAPIError, AmazonClient, LWA_TOKEN_URL
from app.plugins.amazon.importer import AmazonOrderImporter
from app.plugins.amazon.models import AmazonSyncStateORM
from app.plugins.amazon.repository import AmazonSyncStateRepository

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _product(db, sku, stock=10):
    product = ProductORM(name=f"Mug {sku}", price=10.0, is_active=True)
    db.add(product)
    db.flush()
    variant = ProductVariantORM(product_id=product.id, name="Standard", stock=stock, sku=sku)
    db.add(variant)
    db.commit()
    return variant


class FakeAmazon:
    def __init__(self, orders, items):
        self.orders, self.items, self.calls, self.since = orders, items, [], []

    def list_orders(self, since, marketplaces, statuses):
        self.since.append(since)
        return iter(self.orders)

    def order_items(self, order_id):
        self.calls.append(order_id)
        found = self.items[order_id]
        if isinstance(found, Exception):
            raise found
        return found


def _importer(db, amazon, clock=lambda: NOW):
    orders = order_repository_for(db)
    return AmazonOrderImporter(
        amazon, external_order_importer_for(db), AmazonSyncStateRepository(db),
        known=lambda ref: orders.find_by_external("amazon", ref) is not None, marketplace_ids=CONFIG.marketplace_ids, clock=lambda: clock(),
    )


def test_import_creates_a_marketplace_order_and_stores_the_cursor(db):
    variant = _product(db, "MUG-1")
    amazon = FakeAmazon([amazon_order("A1")], {"A1": [amazon_item(qty=2, price="25.00")]})
    outcome = _importer(db, amazon).run()
    assert (outcome.status, outcome.imported, outcome.failed) == ("ok", 1, 0)
    order = db.query(OrderORM).one()
    assert (order.channel, order.external_source, order.external_reference, order.total_amount) == ("marketplace", "amazon", "A1", 28.0)
    db.expire_all()
    assert db.get(ProductVariantORM, variant.id).stock == 8
    state = db.get(AmazonSyncStateORM, 1)
    assert state.cursor == "2026-12-05T11:55:00Z" and state.last_status == "ok" and state.imported == 1
    assert amazon.since == ["2026-11-28T12:00:00Z"]  # first run looks 7 days back


def test_second_run_starts_at_the_cursor_and_never_imports_twice(db):
    variant = _product(db, "MUG-1")
    amazon = FakeAmazon([amazon_order("A1")], {"A1": [amazon_item()]})
    importer = _importer(db, amazon)
    importer.run()
    again = importer.run()
    assert (again.imported, again.duplicates) == (0, 1)
    assert amazon.since[1] == "2026-12-05T11:55:00Z"
    assert amazon.calls == ["A1"]  # a known order costs no items call
    db.expire_all()
    assert db.query(OrderORM).count() == 1 and db.get(ProductVariantORM, variant.id).stock == 8


def test_unmatched_sku_is_reported_without_crashing_the_batch_and_holds_the_cursor(db):
    _product(db, "MUG-1")
    amazon = FakeAmazon(
        [amazon_order("BAD", updated="2026-12-04T08:00:00Z"), amazon_order("OK")],
        {"BAD": [amazon_item("NOPE", 1)], "OK": [amazon_item()]},
    )
    outcome = _importer(db, amazon).run()
    assert (outcome.status, outcome.imported, outcome.failed, outcome.unmatched_skus) == ("partial", 1, 1, ["NOPE"])
    assert db.query(OrderORM).count() == 1
    state = db.get(AmazonSyncStateORM, 1)
    assert state.cursor == "2026-12-04T08:00:00Z" and json.loads(state.unmatched_skus) == ["NOPE"]
    # the catalog is fixed: the next run picks the held-back order up
    _product(db, "NOPE")
    outcome = _importer(db, amazon).run()
    assert (outcome.imported, outcome.duplicates, outcome.failed) == (1, 1, 0)


def test_cancelled_unpaid_and_fba_orders_are_skipped_without_items_calls(db):
    amazon = FakeAmazon(
        [amazon_order("C", status="Canceled"), amazon_order("P", status="Pending"), amazon_order("F", FulfillmentChannel="AFN")], {},
    )
    outcome = _importer(db, amazon).run()
    assert (outcome.skipped, outcome.imported, outcome.failed) == (3, 0, 0) and amazon.calls == []


def test_insufficient_stock_and_foreign_currency_are_failures_not_crashes(db):
    _product(db, "MUG-1", stock=1)
    gbp = amazon_item(sku="MUG-1", qty=1)
    gbp["ItemPrice"]["CurrencyCode"] = gbp["ShippingPrice"]["CurrencyCode"] = "GBP"
    amazon = FakeAmazon([amazon_order("S"), amazon_order("G")], {"S": [amazon_item(qty=5)], "G": [gbp]})
    outcome = _importer(db, amazon).run()
    assert outcome.failed == 2 and outcome.imported == 0 and len(outcome.errors) == 2
    assert db.query(OrderORM).count() == 0


def test_item_fetch_error_fails_only_that_order(db):
    _product(db, "MUG-1")
    amazon = FakeAmazon([amazon_order("X"), amazon_order("OK")], {"X": AmazonAPIError("throttled", 429, True), "OK": [amazon_item()]})
    outcome = _importer(db, amazon).run()
    assert (outcome.imported, outcome.failed) == (1, 1)


def test_listing_failure_keeps_the_cursor_and_reports_error(db):
    repo = AmazonSyncStateRepository(db)
    repo.save("2026-12-01T00:00:00Z", "x", "ok", "", 0, 0, 0, 0, [], [])

    class Broken(FakeAmazon):
        def list_orders(self, *a):
            raise AmazonAPIError("Amazon refused the credentials.", 400)
    outcome = _importer(db, Broken([], {})).run()
    assert outcome.status == "error"
    state = db.get(AmazonSyncStateORM, 1)
    assert state.cursor == "2026-12-01T00:00:00Z" and state.last_status == "error"


def test_end_to_end_with_the_http_client_over_a_mock_transport(db):
    _product(db, "MUG-1")
    def handler(req):
        path = req.url.path
        if str(req.url) == LWA_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "AT", "expires_in": 3600})
        if path.endswith("restrictedDataToken"):
            return httpx.Response(200, json={"restrictedDataToken": "RDT"})
        if path.endswith("orderItems"):
            return httpx.Response(200, json={"payload": {"OrderItems": [amazon_item()]}})
        return httpx.Response(200, json={"payload": {"Orders": [amazon_order("E2E")]}})
    client = AmazonClient(CONFIG, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    outcome = _importer(db, client).run()
    assert outcome.imported == 1 and order_repository_for(db).find_by_external("amazon", "E2E") is not None
