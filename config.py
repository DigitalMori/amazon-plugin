"""Plugin configuration read from the store ``extra_settings`` (SRP: parsing only, no I/O)."""

import re
from dataclasses import dataclass
from typing import Any, Mapping, Tuple

from app.core.security import decrypt_field

CLIENT_ID_KEY = "amazon_lwa_client_id"
CLIENT_SECRET_KEY = "amazon_lwa_client_secret"          # "secret" in the name: stored encrypted
REFRESH_TOKEN_KEY = "amazon_refresh_token_secret"       # "secret" in the name: stored encrypted
REGION_KEY = "amazon_region"
MARKETPLACES_KEY = "amazon_marketplaces"
SANDBOX_KEY = "amazon_sandbox"
AUTO_IMPORT_KEY = "amazon_auto_import"

DEFAULT_REGION = "eu"
DEFAULT_MARKETPLACES = "IT"

ENDPOINTS = {
    "eu": "https://sellingpartnerapi-eu.amazon.com",
    "na": "https://sellingpartnerapi-na.amazon.com",
    "fe": "https://sellingpartnerapi-fe.amazon.com",
}
SANDBOX_ENDPOINTS = {
    "eu": "https://sandbox.sellingpartnerapi-eu.amazon.com",
    "na": "https://sandbox.sellingpartnerapi-na.amazon.com",
    "fe": "https://sandbox.sellingpartnerapi-fe.amazon.com",
}

# Amazon marketplace ids of the EU region, by ISO country code.
EU_MARKETPLACES = {
    "AE": "A2VIGQ35RCS4UG", "BE": "AMEN7PMS3EDWL", "DE": "A1PA6795UKMFR9", "EG": "ARBP9OOSHTCHU",
    "ES": "A1RKKUPIHCS9HS", "FR": "A13V1IB3VIYZZH", "GB": "A1F83G8C2ARO7P", "UK": "A1F83G8C2ARO7P",
    "IE": "A28R8C7NBKEWEA", "IN": "A21TJRUUN4KGV", "IT": "APJ6JRA9NG5V4", "NL": "A1805IZSGTT6HS",
    "PL": "A1C3SOZRARQ6R3", "SA": "A17E79C6D8DWNP", "SE": "A2NODRKZP88ZB9", "TR": "A33AVAJ2PDY3EV",
    "ZA": "AE08WJ6YKNBMC",
}
_RAW_ID = re.compile(r"^[A-Z0-9]{10,16}$")


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def parse_marketplaces(value: Any, region: str) -> Tuple[str, ...]:
    """Marketplace ids from a comma-separated list of country codes (EU) or raw Amazon marketplace ids."""
    ids = []
    for part in re.split(r"[,\s;]+", str(value or "")):
        code = part.strip().upper()
        if not code:
            continue
        found = EU_MARKETPLACES.get(code) if region == "eu" else None
        found = found or (code if _RAW_ID.match(code) else None)
        if found and found not in ids:
            ids.append(found)
    return tuple(ids)


@dataclass(frozen=True)
class AmazonConfig:
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    region: str = DEFAULT_REGION
    marketplace_ids: Tuple[str, ...] = ()
    sandbox: bool = False
    auto_import: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token and self.marketplace_ids)

    @property
    def endpoint(self) -> str:
        table = SANDBOX_ENDPOINTS if self.sandbox else ENDPOINTS
        return table.get(self.region, table[DEFAULT_REGION])

    @classmethod
    def from_settings(cls, extra: Mapping[str, Any]) -> "AmazonConfig":
        region = _text(extra.get(REGION_KEY)).lower() or DEFAULT_REGION
        if region not in ENDPOINTS:
            region = DEFAULT_REGION
        raw = extra.get(MARKETPLACES_KEY)
        return cls(
            client_id=_text(extra.get(CLIENT_ID_KEY)),
            client_secret=(decrypt_field(extra.get(CLIENT_SECRET_KEY, "")) or "").strip(),
            refresh_token=(decrypt_field(extra.get(REFRESH_TOKEN_KEY, "")) or "").strip(),
            region=region,
            marketplace_ids=parse_marketplaces(DEFAULT_MARKETPLACES if raw is None else raw, region),
            sandbox=extra.get(SANDBOX_KEY) in (True, "true", "True", "1", 1),
            auto_import=extra.get(AUTO_IMPORT_KEY) in (True, "true", "True", "1", 1),
        )
