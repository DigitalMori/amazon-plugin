"""Tables owned by the plugin: the import cursor and the shipments already confirmed to Amazon."""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from app.core.utils import utc_now
from app.db.base import Base


class AmazonSyncStateORM(Base):
    """A single row (id 1): where the order import stopped and how the last run went."""

    __tablename__ = "amazon_sync_state"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cursor = Column(String(40), nullable=True)         # ISO 8601 UTC: orders changed after it are fetched next
    last_run_at = Column(String(40), nullable=True)
    last_status = Column(String(20), nullable=True)    # ok | partial | error
    last_message = Column(Text, nullable=True)
    imported = Column(Integer, nullable=False, default=0)
    duplicates = Column(Integer, nullable=False, default=0)
    skipped = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    unmatched_skus = Column(Text, nullable=True)       # JSON list
    errors = Column(Text, nullable=True)               # JSON list of "order: message"
    updated_at = Column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class AmazonShipmentORM(Base):
    """Shipment confirmation sent to Amazon for one order (never sent twice)."""

    __tablename__ = "amazon_shipments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    amazon_order_id = Column(String(40), nullable=False)
    carrier = Column(String(80), nullable=True)
    tracking_number = Column(String(120), nullable=False)
    confirmed_at = Column(DateTime, nullable=False, default=utc_now)
