"""Order import use case: fetch the orders changed since the cursor, hand each to the core port (SRP, DIP).

Idempotency is the core's ``(source, reference)`` key: re-fetching an order is harmless, so the cursor is only
moved past orders that were handled. An order that failed (unknown SKU, no stock, Amazon error) holds the cursor
back, up to ``MAX_HOLD_DAYS``, so the next run tries it again once the catalog or the stock is fixed.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence

from app.core.exceptions import BusinessRuleViolationError, DomainValidationError
from app.plugins.amazon.client import AmazonAPIError
from app.plugins.amazon.mapper import IMPORTABLE_STATUSES, OrderSkipped, OrderUnmappable, map_order, skip_reason
from app.services.marketplace import ExternalOrder, UnmatchedSkuError

logger = logging.getLogger(__name__)

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
OVERLAP = timedelta(minutes=5)       # Amazon wants LastUpdatedAfter a couple of minutes in the past
FIRST_LOOKBACK = timedelta(days=7)   # how far back the very first import looks
MAX_HOLD_DAYS = 30
MAX_ERRORS_KEPT = 20


class OrderSource(Protocol):
    def list_orders(self, updated_after: str, marketplace_ids: Sequence[str], statuses: Sequence[str]) -> Iterable[Dict[str, Any]]: ...
    def order_items(self, order_id: str) -> List[Dict[str, Any]]: ...


class OrderImportPort(Protocol):
    """The core's marketplace order importer (``external_order_importer_for(session)``)."""

    def import_order(self, external: ExternalOrder) -> Any: ...


class SyncStore(Protocol):
    def get(self) -> Any: ...
    def save(self, cursor: Optional[str], run_at: str, status: str, message: str, imported: int, duplicates: int,
             skipped: int, failed: int, unmatched: List[str], errors: List[str]) -> Any: ...


@dataclass
class SyncOutcome:
    status: str = "ok"  # ok | partial | error
    message: str = ""
    imported: int = 0
    duplicates: int = 0
    skipped: int = 0
    failed: int = 0
    unmatched_skus: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AmazonOrderImporter:
    def __init__(
        self,
        source: OrderSource,
        port: OrderImportPort,
        store: SyncStore,
        known: Callable[[str], bool],
        marketplace_ids: Sequence[str],
        clock: Callable[[], datetime] = _utcnow,
    ):
        self._source, self._port, self._store, self._known = source, port, store, known
        self._marketplaces, self._clock = tuple(marketplace_ids), clock

    def run(self) -> SyncOutcome:
        started = self._clock()
        state = self._store.get()
        since = getattr(state, "cursor", None) or (started - FIRST_LOOKBACK).strftime(TIME_FORMAT)
        outcome, held = SyncOutcome(), []  # held: LastUpdateDate of the orders to fetch again
        try:
            for order in self._source.list_orders(since, self._marketplaces, IMPORTABLE_STATUSES):
                self._handle(order, outcome, held)
        except AmazonAPIError as exc:
            outcome.status, outcome.message = "error", str(exc)
            self._store.save(None, started.strftime(TIME_FORMAT), "error", outcome.message, outcome.imported, outcome.duplicates,
                             outcome.skipped, outcome.failed, outcome.unmatched_skus, outcome.errors)
            return outcome
        # the run read everything up to its start: the next one begins there, or at the oldest order still to retry
        cursor = started - OVERLAP
        floor = started - timedelta(days=MAX_HOLD_DAYS)
        for moment in held:
            cursor = min(cursor, max(moment, floor))
        outcome.unmatched_skus = sorted(set(outcome.unmatched_skus))
        outcome.status = "partial" if outcome.failed else "ok"
        outcome.message = (f"{outcome.imported} imported, {outcome.duplicates} already known, {outcome.skipped} skipped, "
                           f"{outcome.failed} failed.")
        self._store.save(cursor.strftime(TIME_FORMAT), started.strftime(TIME_FORMAT), outcome.status, outcome.message,
                         outcome.imported, outcome.duplicates, outcome.skipped, outcome.failed, outcome.unmatched_skus, outcome.errors)
        return outcome

    def _handle(self, order: Dict[str, Any], outcome: SyncOutcome, held: List[datetime]) -> None:
        reference = str(order.get("AmazonOrderId") or "")
        try:
            if reference and self._known(reference):
                outcome.duplicates += 1
                return
            external = map_order(order, self._items_for(order))
            result = self._port.import_order(external)
        except OrderSkipped:
            outcome.skipped += 1
            return
        except UnmatchedSkuError as exc:
            outcome.unmatched_skus.extend(exc.skus)
            self._failed(order, reference, "unknown SKU: " + ", ".join(exc.skus), outcome, held)
        except (OrderUnmappable, BusinessRuleViolationError, DomainValidationError, AmazonAPIError) as exc:
            self._failed(order, reference, str(exc), outcome, held)
        except Exception:
            logger.exception("Importing Amazon order %s failed", reference)
            self._failed(order, reference, "unexpected error", outcome, held)
        else:
            if getattr(result, "duplicate", False):
                outcome.duplicates += 1
            else:
                outcome.imported += 1

    def _items_for(self, order: Dict[str, Any]) -> List[Dict[str, Any]]:
        # the order itself decides first (cancelled, unpaid, FBA): do not spend an items call on those
        reason = skip_reason(order)
        if reason:
            raise OrderSkipped(reason)
        return self._source.order_items(str(order.get("AmazonOrderId") or ""))

    @staticmethod
    def _failed(order: Dict[str, Any], reference: str, message: str, outcome: SyncOutcome, held: List[datetime]) -> None:
        outcome.failed += 1
        if len(outcome.errors) < MAX_ERRORS_KEPT:
            outcome.errors.append(f"{reference or '?'}: {message}"[:300])
        try:
            held.append(_parse(str(order["LastUpdateDate"])))
        except (KeyError, ValueError):
            pass

