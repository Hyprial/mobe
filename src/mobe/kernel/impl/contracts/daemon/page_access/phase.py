"""Which methods an account state allows, as ``(state, callable, reason)`` of a catalog entry.

A method the account state cannot call is ``not-ready``, never ``disabled``: the set of
methods does not depend on the state, only whether one can be called right now.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DISABLED_METHODS = frozenset({"onboarding.device.ensure", "onboarding.initialize"})
ACCOUNT_METHODS = frozenset(
    {
        "onboarding.status",
        "auth.login.begin",
        "auth.operation.get",
        "auth.operation.cancel",
        "auth.relogin",
        "auth.logout",
    }
)

type State = tuple[str, bool, str | None]


def serving_state(entry: Mapping[str, Any], *, has_owner: bool) -> State:
    """The state of one entry while the daemon serves an account."""

    if entry["name"] in DISABLED_METHODS:
        return "not-ready", False, "BOOTSTRAP_ONLY"
    if entry["name"] in ACCOUNT_METHODS:
        return ("available", True, None) if has_owner else ("not-ready", False, "ACCOUNT_REQUIRED")
    return entry.get("state", "disabled"), bool(entry.get("callable")), entry.get("reason")


def bootstrap_state(entry: Mapping[str, Any]) -> State:
    """The state of one entry before this home has an account."""

    if entry.get("state") == "unsupported":
        return "unsupported", False, entry.get("reason")
    if entry.get("callable") is True:
        return "available", True, None
    if entry.get("httpExposed") is True:
        return "not-ready", False, "ACCOUNT_REQUIRED"
    return "disabled", False, None


def with_state(entry: Mapping[str, Any], state: State) -> dict[str, Any]:
    return {**entry, "declared": True, "state": state[0], "callable": state[1], "reason": state[2]}


__all__ = ["ACCOUNT_METHODS", "DISABLED_METHODS", "bootstrap_state", "serving_state", "with_state"]
