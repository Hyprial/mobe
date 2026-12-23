# Decision notes (#1689):
# - A device is the sole authority of an org when the sidecar reports its role in
#   the org's tailnet as ``authority`` and lists exactly one authority device.
#   A sub-org names its root's tailnet in ``org.tailnet``, as the roster gate does.
# - Without a tailnet there is no authority device: answer False, and the owner's
#   devices adopt each other's copies.  A status that cannot be read answers None;
#   that includes a sidecar that is not running yet, as after a daemon start.
# - ``same-account-auto``, the default policy, lists every device of the owner, so
#   an owner with two devices normally has two authorities and gets False.
"""Whether this device alone decides an org's cell."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mobe.core.runtime.ports import AllLocal

STATUS_TIMEOUT_S = 1.0


def sole_authority(app: Any) -> Callable[[str], bool | None]:
    def sole(tailnet_id: str) -> bool | None:
        service = getattr(app, "_tailnet_service", None)
        if service is None or getattr(app, "network_isolated", False):
            return False
        try:
            snapshot = service.status(AllLocal(), deadline=STATUS_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - an unreadable status decides nothing
            return None
        if snapshot.source == "unavailable":
            return None
        row = snapshot.tailnet(tailnet_id)
        return row is not None and row.role == "authority" and len(row.authority_device_ids) == 1

    return sole


__all__ = ["STATUS_TIMEOUT_S", "sole_authority"]
