"""Minimal Amazon Selling Partner API client: LWA refresh-token auth, backoff on throttling, NextToken pagination.

No secret is ever logged or put in an error message.
"""

import logging
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

import httpx

from app.plugins.amazon.config import AmazonConfig

logger = logging.getLogger(__name__)

LWA_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
TIMEOUT_SECONDS = 30.0
MAX_ATTEMPTS = 4
MAX_PAGES = 50
MAX_BACKOFF_SECONDS = 60.0
TOKEN_SAFETY_SECONDS = 60.0
ORDERS_PATH = "/orders/v0/orders"
RDT_PATH = "/tokens/2021-03-01/restrictedDataToken"


class AmazonAPIError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class AmazonAuthError(AmazonAPIError):
    """The refresh token or the app credentials were refused (or lack a role)."""


class AmazonRateLimitError(AmazonAPIError):
    """Still throttled after every retry."""


class AmazonClient:
    def __init__(
        self,
        config: AmazonConfig,
        transport: Optional[httpx.BaseTransport] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._config = config
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._token: Optional[str] = None
        self._token_expires = 0.0

    @property
    def is_configured(self) -> bool:
        return self._config.configured

    def _http(self) -> httpx.Client:
        return httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport)

    # ---- authentication ------------------------------------------------------------------

    def _access_token(self, force: bool = False) -> str:
        """The LWA access token (about an hour valid), refreshed shortly before it expires."""
        if not force and self._token and self._clock() < self._token_expires - TOKEN_SAFETY_SECONDS:
            return self._token
        try:
            with self._http() as http:
                response = http.post(LWA_TOKEN_URL, data={
                    "grant_type": "refresh_token", "refresh_token": self._config.refresh_token,
                    "client_id": self._config.client_id, "client_secret": self._config.client_secret,
                })
        except httpx.HTTPError as exc:
            logger.warning("Amazon login request failed: %s", exc.__class__.__name__)
            raise AmazonAPIError("Could not reach Amazon login.", retryable=True) from exc
        body = _json(response)
        if response.status_code >= 500:
            raise AmazonAPIError("Amazon login is unavailable.", response.status_code, retryable=True)
        token = body.get("access_token") if isinstance(body, dict) else None
        if response.status_code >= 400 or not token:
            reason = body.get("error") if isinstance(body, dict) else None
            raise AmazonAuthError(f"Amazon refused the credentials ({reason or response.status_code}).", response.status_code)
        try:
            lifetime = float(body.get("expires_in") or 3600)
        except (TypeError, ValueError):
            lifetime = 3600.0
        self._token, self._token_expires = str(token), self._clock() + lifetime
        return self._token

    # ---- transport -----------------------------------------------------------------------

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        body = _json(response)
        errors = body.get("errors") if isinstance(body, dict) else None
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            first = errors[0]
            text = first.get("message") or first.get("code")
            if text:
                return str(text)[:300]
        return f"Amazon answered {response.status_code}."

    def _delay(self, response: Optional[httpx.Response], attempt: int) -> float:
        retry_after = response.headers.get("Retry-After") if response is not None else None
        try:
            if retry_after:
                return min(max(float(retry_after), 0.0), MAX_BACKOFF_SECONDS)
        except ValueError:
            pass
        return min(float(2 ** attempt), MAX_BACKOFF_SECONDS)

    def _request(self, method: str, path: str, token: Optional[str] = None, **kwargs: Any) -> Any:
        if not self.is_configured:
            raise AmazonAPIError("Amazon is not configured.")
        refreshed = False
        last: Optional[AmazonAPIError] = None
        for attempt in range(MAX_ATTEMPTS):
            access = token or self._access_token()
            response: Optional[httpx.Response] = None
            try:
                with self._http() as http:
                    response = http.request(
                        method, f"{self._config.endpoint}{path}", headers={"x-amz-access-token": access, "Accept": "application/json"}, **kwargs,
                    )
            except httpx.HTTPError as exc:
                logger.warning("Amazon request failed: %s", exc.__class__.__name__)
                last = AmazonAPIError("Could not reach Amazon.", retryable=True)
            else:
                status_code = response.status_code
                if status_code < 400:
                    return _json(response)
                if status_code == 401 and not refreshed and token is None:
                    refreshed = True
                    self._access_token(force=True)
                    continue
                if status_code in (401, 403):
                    raise AmazonAuthError(self._error_message(response), status_code)
                if status_code == 429:
                    last = AmazonRateLimitError("Amazon is throttling the requests: try again later.", status_code, retryable=True)
                elif status_code >= 500:
                    last = AmazonAPIError(self._error_message(response), status_code, retryable=True)
                else:
                    raise AmazonAPIError(self._error_message(response), status_code)
            if attempt < MAX_ATTEMPTS - 1:
                self._sleep(self._delay(response, attempt))
        assert last is not None
        raise last

    # ---- Orders API v0 -------------------------------------------------------------------

    def _restricted_token(self, path: str, elements: Sequence[str]) -> str:
        """Restricted Data Token: the buyer's name and shipping address are only returned with one."""
        found = self._request("POST", RDT_PATH, json={"restrictedResources": [{"method": "GET", "path": path, "dataElements": list(elements)}]})
        token = found.get("restrictedDataToken") if isinstance(found, dict) else None
        if not token:
            raise AmazonAuthError("Amazon did not issue a restricted data token.")
        return str(token)

    def _pages(self, path: str, params: Dict[str, Any], token: Optional[str], key: str) -> Iterator[Dict[str, Any]]:
        next_token: Optional[str] = None
        for _ in range(MAX_PAGES):
            query = {"NextToken": next_token} if next_token else params
            payload = (self._request("GET", path, token=token, params=query) or {}).get("payload") or {}
            for row in payload.get(key) or []:
                if isinstance(row, dict):
                    yield row
            next_token = payload.get("NextToken")
            if not next_token:
                return

    def list_orders(self, updated_after: str, marketplace_ids: Sequence[str], statuses: Sequence[str]) -> Iterator[Dict[str, Any]]:
        """Orders changed since ``updated_after`` (ISO 8601 UTC), with buyer and address, page after page."""
        token = self._restricted_token(ORDERS_PATH, ["buyerInfo", "shippingAddress"])
        params = {
            "MarketplaceIds": ",".join(marketplace_ids), "LastUpdatedAfter": updated_after,
            "OrderStatuses": ",".join(statuses), "MaxResultsPerPage": 100,
        }
        return self._pages(ORDERS_PATH, params, token, "Orders")

    def get_order(self, order_id: str) -> Dict[str, Any]:
        found = self._request("GET", f"{ORDERS_PATH}/{order_id}")
        payload = found.get("payload") if isinstance(found, dict) else None
        return payload if isinstance(payload, dict) else {}

    def order_items(self, order_id: str) -> List[Dict[str, Any]]:
        return list(self._pages(f"{ORDERS_PATH}/{order_id}/orderItems", {}, None, "OrderItems"))

    def confirm_shipment(self, order_id: str, body: Dict[str, Any]) -> None:
        self._request("POST", f"{ORDERS_PATH}/{order_id}/shipmentConfirmation", json=body)


def _json(response: httpx.Response) -> Any:
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {}
