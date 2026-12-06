from typing import Any, Dict, List, Optional

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.core.background import PeriodicJob
from app.core.i18n import N_
from app.core.plugins import BasePlugin
from app.plugins.amazon import runtime
from app.plugins.amazon.config import (
    AUTO_IMPORT_KEY, CLIENT_ID_KEY, CLIENT_SECRET_KEY, DEFAULT_MARKETPLACES, MARKETPLACES_KEY, REFRESH_TOKEN_KEY, REGION_KEY, SANDBOX_KEY,
)
from app.plugins.amazon.models import AmazonShipmentORM, AmazonSyncStateORM
from app.plugins.amazon.router import MANAGE_PERMISSION, router as amazon_router

ADMIN_TEMPLATE = "amazon/templates/admin.jinja2"


class AmazonPlugin(BasePlugin):
    """Imports the orders placed on Amazon (Selling Partner API) as marketplace orders and confirms their shipment."""

    id = "amazon"
    name = "Amazon"
    version = "1.0.0"
    description = "Import Amazon orders into ZenShop (Selling Partner API) and confirm shipments with tracking to Amazon automatically when an order ships."
    author = "ZenShop Team"

    def __init__(self) -> None:
        runtime.subscribe()

    def on_uninstall(self, session: Session) -> None:
        runtime.unsubscribe()

    def get_models(self) -> List[Any]:
        return [AmazonSyncStateORM, AmazonShipmentORM]

    def get_api_router(self) -> Optional[APIRouter]:
        return amazon_router

    def get_background_jobs(self) -> List[Any]:
        """Polls Amazon every 15 minutes, only while the plugin is enabled and "Import automatically" is on."""
        return [PeriodicJob(name="amazon-order-import", run=runtime.run_scheduled_import, interval_seconds=runtime.INTERVAL_SECONDS, first_delay_seconds=120)]

    def get_navigation_items(self) -> List[Dict[str, Any]]:
        return [{
            "url": "/backoffice/plugins/amazon/orders",
            "title": N_("Amazon orders"),
            "icon": "ti ti-brand-amazon",
            "active_view": "amazon",
            "permission": MANAGE_PERMISSION,
        }]

    def get_backoffice_pages(self) -> List[Dict[str, Any]]:
        return [{"slug": "orders", "template": ADMIN_TEMPLATE, "permission": MANAGE_PERMISSION, "active_view": "amazon"}]

    def get_extra_settings_schema(self) -> List[Dict[str, Any]]:
        return [
            {"key": CLIENT_ID_KEY, "label": N_("Amazon LWA client ID"), "type": "text", "default": "",
             "description": N_("Client ID of your Login with Amazon app registered for the Selling Partner API (Seller Central > Develop Apps).")},
            {"key": CLIENT_SECRET_KEY, "label": N_("Amazon LWA client secret"), "type": "text", "default": "",
             "description": N_("Client secret of the same app. Stored encrypted.")},
            {"key": REFRESH_TOKEN_KEY, "label": N_("Amazon refresh token"), "type": "text", "default": "",
             "description": N_("Refresh token you get when you authorize your own app for your seller account. Stored encrypted.")},
            {"key": REGION_KEY, "label": N_("Amazon region"), "type": "text", "default": "eu",
             "description": N_("API region: eu (Europe), na (North America) or fe (Far East).")},
            {"key": MARKETPLACES_KEY, "label": N_("Amazon marketplaces"), "type": "text", "default": DEFAULT_MARKETPLACES,
             "description": N_("Comma-separated country codes of the marketplaces to import from (e.g. IT,DE,FR,ES), or raw marketplace IDs.")},
            {"key": SANDBOX_KEY, "label": N_("Use the Amazon sandbox"), "type": "boolean", "default": False,
             "description": N_("Talk to the Selling Partner API sandbox instead of the live marketplace (test data only).")},
            {"key": AUTO_IMPORT_KEY, "label": N_("Import Amazon orders automatically"), "type": "boolean", "default": False,
             "description": N_("Fetch new orders every 15 minutes. When off, staff import them with the Import orders now button.")},
        ]
