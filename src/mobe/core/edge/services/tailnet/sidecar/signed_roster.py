"""The two sidecar operations on an organization's signed device list.

Contract: ``contract/sidecar-tailcat/signed-roster-v1.md``. The sidecar verifies, merges,
stores and passes on the rows; a row that it refuses here is an error. A list that
changes between two pages is an error too, so that a caller never sees a mixed list.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import SignedRosterView

from .rpc import SidecarRpc


def _invalid(message: str) -> ForwardingSidecarError:
    return ForwardingSidecarError(message, code="INVALID_STATUS")


def _signed(items: Sequence[dict[str, str]]) -> tuple[tuple[bytes, bytes], ...]:
    return tuple(
        (base64.b64decode(item["raw"], validate=True), base64.b64decode(item["signature"], validate=True))
        for item in items
    )


def _wire(items: Sequence[tuple[bytes, bytes]]) -> list[dict[str, str]]:
    return [
        {"raw": base64.b64encode(raw).decode(), "signature": base64.b64encode(signature).decode()}
        for raw, signature in items
    ]


def read_signed_roster(rpc: SidecarRpc, tailnet_id: str, deadline: float) -> SignedRosterView:
    rows: list[bytes] = []
    first: tuple[Any, Any] | None = None
    more: dict[str, Any] = {}
    after = ""
    while True:
        params = {"tailnetId": tailnet_id} | ({"after": after} if after else {})
        page = rpc.request("signed-roster-get", params, deadline=deadline)
        try:
            seen = page["signer"], page["digest"]
            rows += [base64.b64decode(row["raw"], validate=True) for row in page["rows"]]
            following = page["next"]
            if first is None:
                more = {
                    "source": page.get("source", ""), "waiting": page.get("waiting", False),
                    "changes": _signed(page.get("changes", ())),
                    "voided": tuple(page.get("voided", ())),
                    "held": tuple((item["deviceId"], item["signedBy"]) for item in page.get("held", ())),
                }
        except (KeyError, TypeError, ValueError) as error:
            raise _invalid("Invalid signed device list.") from error
        if page.get("tailnetId") != tailnet_id or seen != (first or seen):
            raise _invalid("The signed device list changed while it was read.")
        if not following:
            return SignedRosterView(seen[0], tuple(rows), **more)
        if following <= after:
            raise _invalid("Invalid signed device list page.")
        first, after = seen, following


def put_signed_roster(
    rpc: SidecarRpc, tailnet_id: str, deadline: float, *,
    signer: str | None, rows: Sequence[tuple[bytes, bytes]],
    changes: Sequence[tuple[bytes, bytes]] = (), first: bool = False,
) -> None:
    params: dict[str, Any] = {"tailnetId": tailnet_id, "rows": _wire(rows)}
    if signer is not None:
        params["signer"] = signer
    if changes:
        params["changes"] = _wire(changes)
    if first:
        params["first"] = True
    if rpc.request("signed-roster-put", params, deadline=deadline).get("refused") != []:
        raise _invalid("The sidecar refused a row of the signed device list.")


__all__ = ["put_signed_roster", "read_signed_roster"]
