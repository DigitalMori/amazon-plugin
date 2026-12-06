"""Composition root: wires the client, the core's import port and the repositories (the only module that knows all of them)."""

import logging
from typing import Any, Optional

from app.core.collaborators import external_order_importer_for, get_plugin_manager, order_repository_for
from app.core.uow import SqlAlchemyUnitOfWork
from app.plugins.amazon.client import AmazonClient
from app.plugins.amazon.config import AmazonConfig
from app.plugins.amazon.errors import AmazonNotConfiguredError
from app.plugins.amazon.importer import AmazonOrderImporter, SyncOutcome
from app.plugins.amazon.mapper import SOURCE
from app.plugins.amazon.repository import AmazonShipmentRepository, AmazonSyncStateRepository
from app.plugins.amazon.shipments import ShipmentConfirmer
from app.repositories.settings import SettingsRepository

logger = logging.getLogger(__name__)

PLUGIN_ID = "amazon"
INTERVAL_SECONDS = 900


def config_of(session: Any) -> AmazonConfig:
    store = SettingsRepository(session).get_settings(1)
    return AmazonConfig.from_settings(getattr(store, "extra_settings", None) or {})


def importer_for(session: Any, config: AmazonConfig, client: Optional[AmazonClient] = None) -> AmazonOrderImporter:
    orders = order_repository_for(session)
    return AmazonOrderImporter(
        client or AmazonClient(config), external_order_importer_for(session), AmazonSyncStateRepository(session),
        known=lambda reference: orders.find_by_external(SOURCE, reference) is not None, marketplace_ids=config.marketplace_ids,
    )


def confirmer_for(session: Any, config: AmazonConfig, client: Optional[AmazonClient] = None) -> ShipmentConfirmer:
    orders = order_repository_for(session)
    manager = get_plugin_manager()
    return ShipmentConfirmer(
        client or AmazonClient(config), AmazonShipmentRepository(session), orders.get,
        lambda order_id: manager.shipment_tracking(order_id, session=session),
    )


def import_orders(session: Any, client: Optional[AmazonClient] = None) -> SyncOutcome:
    config = config_of(session)
    if not config.configured:
        raise AmazonNotConfiguredError("Amazon is not configured: enter the credentials and a marketplace in the plugin settings.")
    return importer_for(session, config, client).run()


def run_scheduled_import() -> Optional[SyncOutcome]:
    """The periodic job: ``None`` while the plugin is disabled, not configured or automatic import is off."""
    with SqlAlchemyUnitOfWork() as uow:
        session = uow.session
        if not get_plugin_manager().is_enabled(PLUGIN_ID, session=session):
            return None
        config = config_of(session)
        if not (config.configured and config.auto_import):
            return None
        try:
            return importer_for(session, config).run()
        except Exception:
            logger.exception("Scheduled Amazon import failed")
            session.rollback()
            return None
