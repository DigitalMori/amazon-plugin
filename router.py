"""HTTP adapter of the Amazon plugin, mounted under /api/v1/plugins/amazon."""

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessRuleViolationError, DomainValidationError, EntityNotFoundError
from app.core.permissions import require_permission
from app.core.rate_limit import InMemoryRateLimiter
from app.db.session import get_db
from app.plugins.amazon import runtime
from app.plugins.amazon.config import AmazonConfig
from app.plugins.amazon.errors import AmazonNotConfiguredError
from app.plugins.amazon.repository import AmazonSyncStateRepository

router = APIRouter(prefix="/amazon", tags=["Plugin: Amazon"])

MANAGE_PERMISSION = "orders:manage"
import_limiter = InMemoryRateLimiter(requests_limit=10, window_seconds=60, name="amazon_import")


def get_amazon_config(db: Session = Depends(get_db)) -> AmazonConfig:
    return runtime.config_of(db)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EntityNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc))
    return HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


def _load(text: Optional[str]) -> list:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _state_view(row: Any, config: AmazonConfig) -> Dict[str, Any]:
    view: Dict[str, Any] = {
        "configured": config.configured, "sandbox": config.sandbox, "auto_import": config.auto_import,
        "marketplaces": list(config.marketplace_ids), "has_run": row is not None,
    }
    if row is not None:
        view.update({
            "cursor": row.cursor, "last_run_at": row.last_run_at, "status": row.last_status, "message": row.last_message,
            "imported": row.imported, "duplicates": row.duplicates, "skipped": row.skipped, "failed": row.failed,
            "unmatched_skus": _load(row.unmatched_skus), "errors": _load(row.errors),
        })
    return view


@router.get("/status", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def sync_status(db: Session = Depends(get_db), config: AmazonConfig = Depends(get_amazon_config)) -> Dict[str, Any]:
    return _state_view(AmazonSyncStateRepository(db).get(), config)


@router.post("/import", dependencies=[Depends(require_permission(MANAGE_PERMISSION)), Depends(import_limiter)])
def import_orders(db: Session = Depends(get_db), config: AmazonConfig = Depends(get_amazon_config)) -> Dict[str, Any]:
    """Fetch the Amazon orders changed since the last run and import them (safe to repeat)."""
    try:
        runtime.import_orders(db)
    except (AmazonNotConfiguredError, BusinessRuleViolationError, DomainValidationError) as exc:
        raise _http_error(exc)
    return _state_view(AmazonSyncStateRepository(db).get(), config)


@router.post("/orders/{order_id}/shipment", dependencies=[Depends(require_permission(MANAGE_PERMISSION))])
def confirm_shipment(order_id: int, db: Session = Depends(get_db), config: AmazonConfig = Depends(get_amazon_config)) -> Dict[str, Any]:
    """Tell Amazon the order shipped, with the tracking number a carrier plugin created for it."""
    if not config.configured:
        raise _http_error(AmazonNotConfiguredError("Amazon is not configured."))
    try:
        shipment = runtime.confirmer_for(db, config).confirm(order_id)
    except (EntityNotFoundError, BusinessRuleViolationError, DomainValidationError) as exc:
        raise _http_error(exc)
    return {"order_id": order_id, "confirmed": True, "carrier": shipment.carrier, "tracking_number": shipment.tracking_number}
