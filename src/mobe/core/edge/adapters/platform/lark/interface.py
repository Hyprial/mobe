"""Public face of the Lark adapter for app process roots and request catalog."""

from __future__ import annotations

from .contracts.lifecycle import ADAPTER_START_TIMEOUT
from .credentials.authorization import create_lark_authorization_service
from .credentials.scopes import CAPABILITY_IDS
from .outbound.messaging import LarkMessaging


def run(*args, **kwargs):
    from .worker.entry import run as entry_run

    return entry_run(*args, **kwargs)


__all__ = [
    "ADAPTER_START_TIMEOUT",
    "CAPABILITY_IDS",
    "LarkMessaging",
    "create_lark_authorization_service",
    "run",
]
