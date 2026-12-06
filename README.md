# Amazon

Imports the orders placed on Amazon (Selling Partner API, SP-API) into ZenShop as marketplace orders, and confirms shipments with tracking back to Amazon. The core is untouched: the plugin uses the core's marketplace order import port (`external_order_importer_for`), which is idempotent on `(source="amazon", reference=<AmazonOrderId>)`, deducts stock and stores the order as *processing*.

## Setup
1. In Seller Central register a private SP-API application (Develop Apps) with the roles *Direct-to-Consumer Shipping* / *Inventory and Order Tracking* and the PII roles for buyer and shipping address, authorize it for your own seller account and copy the LWA client ID, client secret and the refresh token.
2. Paste them in the plugin settings (secret and refresh token are stored encrypted), pick the region (`eu`) and the marketplaces as country codes (e.g. `IT,DE,FR,ES`; raw marketplace IDs are accepted too).
3. Make sure every Amazon seller SKU is the SKU of a product or variant in the catalog, and that the store currency is the marketplace currency.
4. Staff open *Amazon orders* in the back office and press *Import orders now*, or turn on *Import Amazon orders automatically* (every 15 minutes).

Settings: `amazon_lwa_client_id`, `amazon_lwa_client_secret`, `amazon_refresh_token_secret`, `amazon_region`, `amazon_marketplaces`, `amazon_sandbox` (sandbox endpoint, test data only), `amazon_auto_import`.

## How the import works
- `GET /orders/v0/orders` with `LastUpdatedAfter`, statuses `Unshipped` and `PartiallyShipped` (paid, still to ship), paginated with `NextToken`, using a Restricted Data Token to receive the buyer and the shipping address; then `GET .../orderItems` per new order.
- Skipped without error: cancelled, pending/unpaid, already shipped, FBA (fulfilled by Amazon) and replacement orders. Partially shipped orders import only the quantity left.
- Unit price = (item price - promotion discount) / quantity, VAT included; shipping = shipping price - shipping discount.
- Idempotent: orders already in ZenShop are recognised before any extra API call; the core refuses to import the same reference twice.
- A failing order (unknown SKU, not enough stock, currency different from the store's, Amazon error) never stops the batch. It is reported in the status and holds the sync cursor back (at most 30 days) so the next run retries it once the catalog or stock is fixed.
- State is kept in the plugin table `amazon_sync_state` (cursor, last result, counters, unknown SKUs, errors).

## API (permission `orders:manage`, under `/api/v1/plugins/amazon`)
- `GET /status` configuration summary and result of the last run.
- `POST /import` run one import now.
- `POST /orders/{id}/shipment` confirm the shipment to Amazon with the tracking number and carrier a shipping plugin (e.g. Sendcloud) created for the order. Sent once per order (table `amazon_shipments`).

The client retries 429/5xx with exponential backoff (honouring `Retry-After`), refreshes the LWA token before it expires and on a 401, and never logs or echoes credentials.

## Gaps in the core port (not changed on purpose)
- **Automatic shipment confirmation:** the plugin subscribes to the core's `order.status_changed` event; when an Amazon order becomes *shipped* it confirms carrier and tracking to Amazon (once per order). Failures are only logged, never raised into the order flow, and the confirmation runs inside the status-change request. If no tracking exists yet (no label created), nothing is sent: staff can retry with `POST /orders/{id}/shipment` or the back office form.
- **No stock-reading port for plugins**: stock levels are not pushed to Amazon (Feeds/Listings API not implemented). Imported orders do deduct ZenShop stock, so keep the Amazon listing quantity in sync another way.
- Not covered: FBA orders, returns/refunds towards Amazon, order cancellations after import, VAT/invoice upload, multiple parcels per shipment, Amazon carrier codes (carrier is sent as `Other` with the carrier name).
- Prices are stored per unit rounded to the cent, so a line may differ by a cent from the Amazon total.

## Unverified against the live API
This plugin was written from the SP-API documentation and tested **only with mocked HTTP transports**. Never run against Amazon or its sandbox. Endpoints, parameters, response shapes, marketplace IDs, the Restricted Data Token flow and the `shipmentConfirmation` payload (in particular `carrierCode: Other`) must be checked on the sandbox before relying on it. Amazon rate limits (getOrders is very low, about one request per minute sustained) are handled by backoff only.

## Tests
`python -m pytest -q -p tests.conftest ../zenshop-plugins/amazon/tests` from the ZenShop directory, after copying the plugin to `app/plugins/amazon`.
