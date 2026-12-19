"""Harness-neutral process seams: origin helpers, deliveries, results and Protocols."""

from .delivery import HarnessDelivery, delivery_prompt
from .origin import (
    ORIGIN_CHAT_KINDS,
    ORIGIN_FIELD_MAX_CHARS,
    ORIGIN_SENDER_FIELDS,
    describe_sender,
    origin_sender,
    published_message_origin,
    published_origin,
    visible_message_origin,
)
from .protocols import (
    DaemonInterruptibleHarnessProcess,
    HarnessLauncher,
    ManagedHarnessProcess,
    ProcessLiveness,
    ProcessLivenessProbeError,
    StreamingHarnessProcess,
)
from .result import (
    HarnessResult,
    HarnessResultStatus,
    classify_harness_failure,
    harness_failure_is_permanent,
)

__all__ = [
    "DaemonInterruptibleHarnessProcess",
    "HarnessDelivery",
    "HarnessLauncher",
    "HarnessResult",
    "HarnessResultStatus",
    "ManagedHarnessProcess",
    "ORIGIN_CHAT_KINDS",
    "ORIGIN_FIELD_MAX_CHARS",
    "ORIGIN_SENDER_FIELDS",
    "ProcessLiveness",
    "ProcessLivenessProbeError",
    "StreamingHarnessProcess",
    "classify_harness_failure",
    "delivery_prompt",
    "describe_sender",
    "harness_failure_is_permanent",
    "origin_sender",
    "published_message_origin",
    "published_origin",
    "visible_message_origin",
]
