import json

import httpx
import pytest

from app.core.security import encrypt_field
from app.plugins.amazon.client import AmazonAPIError, AmazonAuthError, AmazonClient, AmazonRateLimitError, LWA_TOKEN_URL
from app.plugins.amazon.config import AmazonConfig
from amazon_helpers import CONFIG, amazon_order


class Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)


def _client(handler, config=CONFIG, clock=None):
    clock = clock or Clock()
    return AmazonClient(config, transport=httpx.MockTransport(handler), clock=clock, sleep=clock.sleep), clock


def test_config_parses_countries_and_decrypts_secrets():
    cfg = AmazonConfig.from_settings({
        "amazon_lwa_client_id": " cid ", "amazon_lwa_client_secret": encrypt_field("sec"), "amazon_refresh_token_secret": encrypt_field("tok"),
        "amazon_marketplaces": "it, de ,XX,A1PA6795UKMFR9", "amazon_sandbox": "true",
    })
    assert (cfg.client_id, cfg.client_secret, cfg.refresh_token) == ("cid", "sec", "tok")
    assert cfg.marketplace_ids == ("APJ6JRA9NG5V4", "A1PA6795UKMFR9")  # unknown XX dropped, duplicate DE collapsed
    assert cfg.configured and cfg.sandbox
    assert cfg.endpoint == "https://sandbox.sellingpartnerapi-eu.amazon.com"


def test_config_defaults_and_not_configured():
    cfg = AmazonConfig.from_settings({})
    assert not cfg.configured and cfg.region == "eu" and not cfg.sandbox
    assert cfg.endpoint == "https://sellingpartnerapi-eu.amazon.com"
    assert AmazonConfig.from_settings({"amazon_region": "mars"}).region == "eu"
    partial = AmazonConfig.from_settings({"amazon_lwa_client_id": "x"})
    assert not partial.configured


def test_token_is_cached_then_refreshed_when_expiring():
    calls = {"lwa": 0}
    def handler(req):
        if str(req.url) == LWA_TOKEN_URL:
            calls["lwa"] += 1
            form = dict(p.split("=") for p in req.content.decode().split("&"))
            assert form["grant_type"] == "refresh_token" and form["refresh_token"] == "rtok"
            return httpx.Response(200, json={"access_token": f"AT{calls['lwa']}", "expires_in": 3600})
        return httpx.Response(200, json={"payload": {"id": req.headers["x-amz-access-token"]}})
    client, clock = _client(handler)
    assert client.get_order("1") == {"id": "AT1"}
    client.get_order("1")
    assert calls["lwa"] == 1
    clock.now += 3600 - 30  # inside the safety margin
    assert client.get_order("1") == {"id": "AT2"}


def test_bad_credentials_map_to_auth_error_without_leaking_secrets():
    client, _ = _client(lambda r: httpx.Response(400, json={"error": "invalid_grant", "error_description": "refresh token rtok"}))
    with pytest.raises(AmazonAuthError) as err:
        client.get_order("1")
    assert "rtok" not in str(err.value) and "csec" not in str(err.value) and "invalid_grant" in str(err.value)


def _api(handler):
    def wrapped(req):
        if str(req.url) == LWA_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "AT", "expires_in": 3600})
        return handler(req)
    return wrapped


def test_401_refreshes_the_token_once():
    seen = []
    def handler(req):
        seen.append(req.headers["x-amz-access-token"])
        return httpx.Response(401) if len(seen) == 1 else httpx.Response(200, json={"payload": {"ok": 1}})
    client, _ = _client(_api(handler))
    assert client.get_order("1") == {"ok": 1}


def test_403_is_an_auth_error():
    client, _ = _client(_api(lambda r: httpx.Response(403, json={"errors": [{"code": "Unauthorized", "message": "Access denied"}]})))
    with pytest.raises(AmazonAuthError, match="Access denied"):
        client.get_order("1")


def test_throttling_is_retried_honouring_retry_after():
    answers = [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(503), httpx.Response(200, json={"payload": {"ok": 1}})]
    client, clock = _client(_api(lambda r: answers.pop(0)))
    assert client.get_order("1") == {"ok": 1}
    assert clock.slept == [7.0, 2.0]


def test_persistent_throttling_raises_rate_limit_error():
    client, clock = _client(_api(lambda r: httpx.Response(429)))
    with pytest.raises(AmazonRateLimitError):
        client.get_order("1")
    assert len(clock.slept) == 3


def test_client_error_is_not_retried_and_maps_message():
    hits = []
    def handler(req):
        hits.append(1)
        return httpx.Response(400, json={"errors": [{"code": "InvalidInput", "message": "Bad date"}]})
    client, clock = _client(_api(handler))
    with pytest.raises(AmazonAPIError, match="Bad date") as err:
        client.get_order("1")
    assert err.value.status_code == 400 and not err.value.retryable and len(hits) == 1 and clock.slept == []


def test_network_failure_is_retried_then_mapped():
    def handler(req):
        raise httpx.ConnectError("boom")
    client, _ = _client(_api(handler))
    with pytest.raises(AmazonAPIError) as err:
        client.get_order("1")
    assert err.value.retryable


def test_unconfigured_client_refuses():
    client, _ = _client(lambda r: httpx.Response(200), config=AmazonConfig())
    with pytest.raises(AmazonAPIError):
        client.get_order("1")


def test_list_orders_uses_restricted_token_and_follows_next_token():
    log = []
    def handler(req):
        path = req.url.path
        if path.endswith("restrictedDataToken"):
            body = json.loads(req.content)
            assert body["restrictedResources"][0]["dataElements"] == ["buyerInfo", "shippingAddress"]
            return httpx.Response(200, json={"restrictedDataToken": "RDT"})
        assert req.headers["x-amz-access-token"] == "RDT"
        params = dict(req.url.params)
        log.append(params)
        if "NextToken" not in params:
            return httpx.Response(200, json={"payload": {"Orders": [amazon_order("A")], "NextToken": "n1"}})
        return httpx.Response(200, json={"payload": {"Orders": [amazon_order("B")]}})
    client, _ = _client(_api(handler))
    got = list(client.list_orders("2026-12-01T00:00:00Z", ["APJ6JRA9NG5V4"], ["Unshipped", "PartiallyShipped"]))
    assert [o["AmazonOrderId"] for o in got] == ["A", "B"]
    assert log[0]["LastUpdatedAfter"] == "2026-12-01T00:00:00Z" and log[0]["OrderStatuses"] == "Unshipped,PartiallyShipped"
    assert log[1] == {"NextToken": "n1"}


def test_order_items_paginate_and_confirm_shipment_accepts_204():
    def handler(req):
        if req.method == "POST":
            assert json.loads(req.content)["marketplaceId"] == "M"
            return httpx.Response(204)
        if "NextToken" in req.url.params:
            return httpx.Response(200, json={"payload": {"OrderItems": [{"OrderItemId": "2"}]}})
        return httpx.Response(200, json={"payload": {"OrderItems": [{"OrderItemId": "1"}], "NextToken": "x"}})
    client, _ = _client(_api(handler))
    assert [i["OrderItemId"] for i in client.order_items("O")] == ["1", "2"]
    assert client.confirm_shipment("O", {"marketplaceId": "M"}) is None
