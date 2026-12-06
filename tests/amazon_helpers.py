"""Shared builders for the Amazon plugin tests."""

from app.plugins.amazon.config import AmazonConfig

CONFIG = AmazonConfig(client_id="cid", client_secret="csec", refresh_token="rtok", marketplace_ids=("APJ6JRA9NG5V4",))


def money(amount, currency="EUR"):
    return {"CurrencyCode": currency, "Amount": str(amount)}


def amazon_order(ref="028-1111111-2222222", status="Unshipped", updated="2026-12-01T10:00:00Z", **extra):
    order = {
        "AmazonOrderId": ref, "OrderStatus": status, "FulfillmentChannel": "MFN", "LastUpdateDate": updated, "MarketplaceId": "APJ6JRA9NG5V4",
        "BuyerInfo": {"BuyerEmail": "abc@marketplace.amazon.it"},
        "ShippingAddress": {"Name": "Mario Rossi", "AddressLine1": "Via Roma 1", "City": "Milano", "PostalCode": "20100", "CountryCode": "IT", "Phone": "+39 02 123"},
    }
    order.update(extra)
    return order


def amazon_item(sku="MUG-1", qty=2, price="25.00", item_id="1", **extra):
    item = {"OrderItemId": item_id, "SellerSKU": sku, "QuantityOrdered": qty, "QuantityShipped": 0, "ItemPrice": money(price), "ShippingPrice": money("3.00")}
    item.update(extra)
    return item
