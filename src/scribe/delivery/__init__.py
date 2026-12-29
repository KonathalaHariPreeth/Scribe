"""DeliverySink contract and M1 CLI output sink."""

from scribe.delivery.base import (
    DeliveryOutcome,
    DeliverySink,
    DeliveryStatus,
    StdoutDeliverySink,
)

__all__ = [
    "DeliveryOutcome",
    "DeliverySink",
    "DeliveryStatus",
    "StdoutDeliverySink",
]
