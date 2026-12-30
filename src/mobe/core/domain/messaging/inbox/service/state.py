from __future__ import annotations
from enum import StrEnum

class ConsumptionState(StrEnum):
    """Where one dispatched message stands in its recipient's consumption.

    The PAC workflow executor's ack-kind await reads this: a message the
    target consumed proves receipt-of-work; expiry is an observable terminal
    record, not silence (design-pac-workflow §4.3).
    """

    PENDING = "pending"      # inbox row present, unconsumed
    CONSUMED = "consumed"    # inbox row consumed, or pruned with a FETCHED record
    FAILED = "failed"        # retained row has a durable terminal failure tombstone
    EXPIRED = "expired"      # terminal record says expired (TTL eviction)
    REFUSED = "refused"      # terminal record says ingress refused LINK_UNKNOWN
    UNKNOWN = "unknown"      # no row and no record (never seen, or purged)


NATIVE_INPUT = """NOT EXISTS (
    SELECT 1 FROM member_delivery_items i
      JOIN member_host_attempts h ON h.delivery_seq=i.delivery_seq
     WHERE i.message_id=inbox.message_id
)"""


def ensure_host_attempts(db) -> None:
    """One submission permit covers both native turns and external reminders."""

    db.execute("""
        CREATE TABLE IF NOT EXISTS member_host_attempts (
            delivery_seq INTEGER NOT NULL REFERENCES member_deliveries(seq),
            attempt INTEGER NOT NULL, target TEXT NOT NULL, binding TEXT NOT NULL,
            caller TEXT NOT NULL, operation TEXT NOT NULL UNIQUE, receipt TEXT,
            PRIMARY KEY(delivery_seq, attempt)
        )
    """)
