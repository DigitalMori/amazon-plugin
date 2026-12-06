import pytest

from app.plugins.amazon.mapper import OrderSkipped, OrderUnmappable, map_order
from amazon_helpers import amazon_item, amazon_order, money


def test_maps_buyer_lines_totals_and_reference():
    order = map_order(amazon_order(), [amazon_item()])
    assert (order.source, order.reference, order.currency) == ("amazon", "028-1111111-2222222", "EUR")
    assert order.buyer.name == "Mario Rossi" and order.buyer.country == "IT" and order.buyer.phone == "+39 02 123"
    assert order.buyer.email == "abc@marketplace.amazon.it"
    assert [(l.sku, l.quantity, l.unit_price) for l in order.lines] == [("MUG-1", 2, 12.5)]
    assert order.shipping_cost == 3.0


def test_missing_phone_is_none_and_address_lines_are_joined():
    raw = amazon_order()
    raw["ShippingAddress"].pop("Phone")
    raw["ShippingAddress"]["AddressLine2"] = "Scala B"
    order = map_order(raw, [amazon_item()])
    assert order.buyer.phone is None and order.buyer.address == "Via Roma 1, Scala B"


def test_multiple_lines_promotions_and_shipping_discount():
    items = [
        amazon_item("A", 1, "10.00", "1", PromotionDiscount=money("1.00")),
        amazon_item("B", 3, "30.00", "2", ShippingPrice=money("4.00"), ShippingDiscount=money("1.50")),
    ]
    order = map_order(amazon_order(), items)
    assert [(l.sku, l.quantity, l.unit_price) for l in order.lines] == [("A", 1, 9.0), ("B", 3, 10.0)]
    assert order.shipping_cost == 5.5  # 3.00 + (4.00 - 1.50)


def test_partially_shipped_imports_only_what_is_left():
    order = map_order(amazon_order(status="PartiallyShipped"), [amazon_item(qty=4, price="40.00", QuantityShipped=1), amazon_item("DONE", 1, QuantityShipped=1)])
    assert [(l.sku, l.quantity, l.unit_price) for l in order.lines] == [("MUG-1", 3, 10.0)]


@pytest.mark.parametrize("status", ["Canceled", "Pending", "PendingAvailability", "Unfulfillable", "Shipped", "Delivered", "InvoiceUnconfirmed"])
def test_unpaid_cancelled_or_shipped_states_are_skipped(status):
    with pytest.raises(OrderSkipped):
        map_order(amazon_order(status=status), [amazon_item()])


def test_fba_and_replacement_orders_are_skipped():
    with pytest.raises(OrderSkipped, match="FBA"):
        map_order(amazon_order(FulfillmentChannel="AFN"), [amazon_item()])
    with pytest.raises(OrderSkipped, match="replacement"):
        map_order(amazon_order(IsReplacementOrder=True), [amazon_item()])


def test_order_with_nothing_left_to_ship_is_skipped():
    with pytest.raises(OrderSkipped):
        map_order(amazon_order(), [amazon_item(QuantityShipped=2)])


def test_non_euro_currency_is_carried_and_mixed_currencies_refused():
    item = amazon_item()
    item["ItemPrice"], item["ShippingPrice"] = money("25.00", "GBP"), money("3.00", "GBP")
    assert map_order(amazon_order(), [item]).currency == "GBP"
    other = amazon_item(sku="X", item_id="2")
    with pytest.raises(OrderUnmappable, match="currenc"):
        map_order(amazon_order(), [item, other])


def test_incomplete_data_is_unmappable():
    raw = amazon_order()
    raw["ShippingAddress"].pop("City")
    with pytest.raises(OrderUnmappable, match="address"):
        map_order(raw, [amazon_item()])
    with pytest.raises(OrderUnmappable, match="SKU"):
        map_order(amazon_order(), [amazon_item(sku="")])
    no_price = amazon_item()
    no_price.pop("ItemPrice")
    with pytest.raises(OrderUnmappable, match="price"):
        map_order(amazon_order(), [no_price])
    with pytest.raises(OrderUnmappable):
        map_order(amazon_order(), [amazon_item(price="abc")])
