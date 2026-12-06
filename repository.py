import json
from typing import List, Optional

from sqlalchemy.orm import Session

from app.plugins.amazon.models import AmazonShipmentORM, AmazonSyncStateORM

STATE_ID = 1


class AmazonSyncStateRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self) -> Optional[AmazonSyncStateORM]:
        return self.db.get(AmazonSyncStateORM, STATE_ID)

    def save(
        self, cursor: Optional[str], run_at: str, status: str, message: str,
        imported: int, duplicates: int, skipped: int, failed: int, unmatched: List[str], errors: List[str],
    ) -> AmazonSyncStateORM:
        """Store the result of a run; ``cursor`` ``None`` keeps the previous one."""
        row = self.get()
        if row is None:
            row = AmazonSyncStateORM(id=STATE_ID)
            self.db.add(row)
        if cursor is not None:
            row.cursor = cursor
        row.last_run_at, row.last_status, row.last_message = run_at, status, message[:1000]
        row.imported, row.duplicates, row.skipped, row.failed = imported, duplicates, skipped, failed
        row.unmatched_skus, row.errors = json.dumps(unmatched), json.dumps(errors)
        self.db.commit()
        return row


class AmazonShipmentRepository:
    def __init__(self, db: Session):
        self.db = db

    def for_order(self, order_id: int) -> Optional[AmazonShipmentORM]:
        return self.db.query(AmazonShipmentORM).filter(AmazonShipmentORM.order_id == order_id).first()

    def add(self, shipment: AmazonShipmentORM) -> AmazonShipmentORM:
        self.db.add(shipment)
        self.db.commit()
        return shipment
