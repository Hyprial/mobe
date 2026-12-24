# Decision record (file header; no inline comments by repository rule):
# - While teleport is being rebuilt (#2717) ``teleport.run``, dry run included,
#   refuses before it reads anything, so nothing is paused, stopped or sent.
#   The declaration and its errors stay as they were.
"""``teleport.run``: refused while moving agents between devices is rebuilt."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.core.edge.api.request_catalog.teleport.spec import (
    TELEPORT_RUN,
    TELEPORT_RUN_SPEC,
)
from mobe.core.engine.interface import (
    TELEPORT_REBUILDING_CODE,
    TELEPORT_REBUILDING_MESSAGE,
)
from mobe.kernel import DaemonRequestError

from ...ports import TeleportPort


def teleport_run(
    app: TeleportPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> dict[str, Any]:
    raise DaemonRequestError(TELEPORT_REBUILDING_CODE, TELEPORT_REBUILDING_MESSAGE)


TELEPORT_BINDINGS = ((TELEPORT_RUN_SPEC, teleport_run),)

__all__ = ["TELEPORT_BINDINGS", "TELEPORT_RUN", "TELEPORT_RUN_SPEC", "teleport_run"]
