"""Shared daemon request budget for explicit invitation joins."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.kernel import MEMBERSHIP_BUDGETS


def request_join(
    runtime,
    method: str,
    params: Any,
    *,
    announce: Callable[[float], None],
    timeout: float | None = None,
    restore_wait: float | None = None,
) -> Any:
    announce(MEMBERSHIP_BUDGETS["join"].seconds)
    limit = MEMBERSHIP_BUDGETS["join-cli"].seconds if timeout is None else timeout
    if restore_wait is None:
        return runtime.request(method, params, timeout=limit)
    return runtime.request(method, params, timeout=limit, restore_wait=restore_wait)
