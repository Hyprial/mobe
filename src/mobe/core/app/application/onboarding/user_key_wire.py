"""Wire projection for the public user-key state/code block."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import ipc_errors


def user_key_block(state: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project the internal user-key answer into the wire shape.

    The internal producer uses ``None`` for "no error"; the wire contract
    allows a non-empty error code or ``None``. An empty or non-string code is a
    programming error and is rejected here instead of being serialized.
    """

    if state is None:
        return {"state": "unavailable", "code": ipc_errors.USER_KEY_ABSENT}
    code = state.get("code")
    if code is not None and (not isinstance(code, str) or not code):
        raise ValueError("user key code must be a non-empty string or null")
    return {"state": str(state.get("state")), "code": code}
