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

from .rpc import SidecarRpc

_BATCH_BYTES = 512 << 10


def _invalid(message: str) -> ForwardingSidecarError:
    return ForwardingSidecarError(message, code="INVALID_STATUS")


def read_signed_roster(rpc: SidecarRpc, tailnet_id: str, deadline: float) -> tuple[str | None, tuple[bytes, ...]]:
    rows: list[bytes] = []
    first: tuple[Any, Any] | None = None
    after = ""
    while True:
        params = {"tailnetId": tailnet_id} | ({"after": after} if after else {})
        page = rpc.request("signed-roster-get", params, deadline=deadline)
        try:
            seen = page["signer"], page["digest"]
            rows += [base64.b64decode(row["raw"], validate=True) for row in page["rows"]]
            following = page["next"]
        except (KeyError, TypeError, ValueError) as error:
            raise _invalid("Invalid signed device list.") from error
        if page.get("tailnetId") != tailnet_id or seen != (first or seen):
            raise _invalid("The signed device list changed while it was read.")
        if not following:
            return seen[0], tuple(rows)
        if following <= after:
            raise _invalid("Invalid signed device list page.")
        first, after = seen, following


def put_signed_roster(
    rpc: SidecarRpc, tailnet_id: str, deadline: float, *,
    signer: str | None, rows: Sequence[tuple[bytes, bytes]],
) -> None:
    batches: list[list[dict[str, str]]] = [[]]
    size = 0
    for raw, signature in rows:
        if batches[-1] and size + len(raw) > _BATCH_BYTES:
            batches.append([])
            size = 0
        size += len(raw)
        batches[-1].append({"raw": base64.b64encode(raw).decode(), "signature": base64.b64encode(signature).decode()})
    for batch in batches:
        params: dict[str, Any] = {"tailnetId": tailnet_id, "rows": batch}
        if signer is not None:
            params["signer"] = signer
        if rpc.request("signed-roster-put", params, deadline=deadline).get("refused") != []:
            raise _invalid("The sidecar refused a row of the signed device list.")


__all__ = ["put_signed_roster", "read_signed_roster"]
