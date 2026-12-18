# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Encapsulates sidecar membership command dispatch, budget capping via
#   ``membership_wait_seconds``, and cached observation inspection for one home.
# - Live supervisor resolution allows the single per-home TailnetService to be
#   constructed at DaemonApplication startup before the sidecar launches and to
#   follow supervisor restarts transparently.
# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Distinguishes a locally absent/disappeared supervisor via internal subclass
#   SidecarUnavailableError(ForwardingSidecarError) raised on the single caller
#   resolution in SidecarRpc.request so callers never conflate local
#   unavailability with a remote sidecar MEMBERSHIP_NOT_INITIALIZED refusal.
"""Sidecar RPC and observation seam for the unified tailnet service."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import inspect
from typing import Any

from mobe.core.edge.services.forwarding.policy import (
    ForwardingSidecarError,
    membership_wait_seconds,
)


def _accepts_timeout(fn: Callable[..., Any]) -> bool:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if (
            parameter.kind == inspect.Parameter.VAR_KEYWORD
            or parameter.name == "timeout"
        ):
            return True
    return False


def _validate_deadline(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    value = float(deadline)
    if value < 0:
        raise ValueError("deadline must be non-negative")
    return value


class SidecarUnavailableError(ForwardingSidecarError):
    """Local unavailability when no active sidecar caller is resolved."""


class SidecarRpc:
    """Live sidecar RPC caller using a live supervisor lookup or a direct callable."""

    def __init__(
        self,
        *,
        get_supervisor: Callable[[], Any] | None = None,
        rpc: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self._get_supervisor = get_supervisor
        self._rpc = rpc

    def _active_rpc(self) -> Callable[..., dict[str, Any]] | None:
        if self._rpc is not None:
            return self._rpc
        supervisor = (
            self._get_supervisor() if self._get_supervisor is not None else None
        )
        if supervisor is None:
            return None
        candidate = getattr(supervisor, "membership_request", None)
        return candidate if callable(candidate) else None

    @property
    def invite_preview_capable(self) -> bool:
        if self._rpc is not None:
            return getattr(self._rpc, "invite_preview_capable", False) is True
        supervisor = self._get_supervisor() if self._get_supervisor is not None else None
        return getattr(supervisor, "invite_preview_capable", False) is True

    def available(self) -> bool:
        return self._active_rpc() is not None

    def request(
        self,
        op: str,
        params: Mapping[str, Any],
        *,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        bound = _validate_deadline(deadline)
        caller = self._active_rpc()
        if caller is None:
            raise SidecarUnavailableError(
                "Tailnet sidecar unavailable.",
                code="MEMBERSHIP_NOT_INITIALIZED",
            )
        effective_timeout = (
            membership_wait_seconds(op, bound)
            if bound is not None or op == "invite-create" else None
        )
        payload = dict(params)
        if _accepts_timeout(caller):
            return caller(op, payload, timeout=effective_timeout)
        return caller(op, payload)

    def current_observation(self) -> tuple[bool, Mapping[str, Any]]:
        supervisor = (
            self._get_supervisor() if self._get_supervisor is not None else None
        )
        if supervisor is None:
            return False, {}
        observation = getattr(supervisor, "last_membership_observation", {})
        if not isinstance(observation, Mapping):
            return False, {}
        current = getattr(supervisor, "state", None) == "running" and observation.get(
            "sidecarPid"
        ) == getattr(supervisor, "current_pid", None)
        return current, observation


__all__ = ["SidecarRpc", "SidecarUnavailableError"]
