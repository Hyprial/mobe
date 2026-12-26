"""Shared calls for the ``agent.attach`` / ``agent.detach`` tests.

Every call goes through ``METHOD_REGISTRY.invoke``: the declared params and
result schemas and the declared error codes are enforced exactly as the
daemon's request dispatcher enforces them.  The golden daemon runs with
``MOBE_SENDER_AUTH_MODE=enforce``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.core.domain.cells.runtime.agents import CUSTODY_PARAM
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError

__all__ = [
    "CUSTODY_PARAM",
    "attach",
    "detach",
    "refused",
]


def attach(app: Any, name: str, **extra: Any) -> dict[str, Any]:
    return METHOD_REGISTRY.invoke(app, "agent.attach", {"name": name, **extra})


def detach(app: Any, name: str, **extra: Any) -> dict[str, Any]:
    return METHOD_REGISTRY.invoke(app, "agent.detach", {"name": name, **extra})


def refused(method: str, app: Any, params: dict[str, Any]) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as raised:
        METHOD_REGISTRY.invoke(app, method, params)
    return raised.value
