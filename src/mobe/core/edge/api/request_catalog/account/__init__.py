"""Owner display names are served. Device list, restart and update history are declarations.

Decision notes (C-methods §2.7, the four groups left after owner #26/#29,
confirmed by the GUI rework line 2026-12-08):

- Names keep the singular ``user.device.*`` family (``user.device.status``,
  ``approve`` …), so the list is ``user.device.list``; the update history
  belongs to ``autoupdate`` (``autoupdate.history``), not ``daemon.update``.
- ``user.device.list`` always holds the current device; the other rows are
  the account's devices as this daemon last saw them, so ``presence`` may be
  ``unknown`` and the per-device facts may be null.
- The display name lives in the user cell (mutable, readable by
  organisation members).  ``user.profile.set`` is a compare-and-set on
  ``expectedRevision``; a conflict carries the current value.
- ``daemon.restart`` declares the shape only.  Restarting itself needs the
  daemon to relaunch itself; implementation and permission are daemon work.
  It is keyed (``idempotencyKey``) and answers ``accepted``; the result also
  carries ``operationId`` like every keyed declaration.
- Removing devices (#26) and user preferences (#29) were withdrawn and are
  not declared.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodError, MethodSpec, ipc_errors

from ...ports import UserAccountPort
from ..daemon.declared import (
    NO_IDENTITY_HTTP,
    AT_MS,
    COUNT,
    IDEMPOTENCY_KEY,
    INVALID_ERROR,
    LIMIT,
    OPERATION_ID,
    REPLAYED,
    REVISION,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    domain_error,
    nullable,
    obj,
    text,
)
from ..onboarding.schemas import DEVICE_ID

DISPLAY_NAME = text(64)
DEVICE = obj(
    deviceId=DEVICE_ID,
    name=STRING,
    platform={"enum": ["macos", "linux", "windows", "other"]},
    current={"type": "boolean"},
    presence={"enum": ["online", "offline", "unknown"]},
    lastSeenAtMs=nullable(AT_MS),
    agentCount=nullable(COUNT),
    version=nullable(STRING),
    startedAtMs=nullable(AT_MS),
)
PROFILE = obj(displayName=nullable(DISPLAY_NAME), revision=REVISION)
HISTORY_ENTRY = obj(
    version=STRING,
    atMs=AT_MS,
    kind={"enum": ["install", "auto-update", "manual-update", "migration"]},
    stepId=nullable(STRING),
)
PROFILE_CONFLICT = domain_error(
    "PROFILE_REVISION_CONFLICT",
    "expectedRevision is not the current revision; data carries the current profile",
    displayName=nullable(DISPLAY_NAME),
    revision=REVISION,
)
_ERRORS = (INVALID_ERROR, UNAVAILABLE_ERROR)

DEVICE_LIST_SPEC = declared_spec(
    "user.device.list", "daemon.identity", obj(), obj(devices={"type": "array", "items": DEVICE}),
    _ERRORS, mutates=False, scope="user-device",
)

_PROFILE_ERRORS = (
    *_ERRORS,
    MethodError(ipc_errors.CALLER_NOT_AUTHORIZED, description="A bound owner login is required."),
    MethodError(ipc_errors.LOCAL_OPERATOR_REQUIRED, description="The request did not arrive over this home's local IPC socket."),
)


def _profile_spec(*, write: bool) -> MethodSpec:
    retry = "never" if write else "safe"
    return MethodSpec(
        name="user.profile.set" if write else "user.profile.get", owner="daemon.identity",
        params_schema=obj(displayName=DISPLAY_NAME, expectedRevision=REVISION) if write else obj(),
        result_schema=obj(displayName=DISPLAY_NAME, revision=REVISION) if write else PROFILE,
        errors=(*_PROFILE_ERRORS, PROFILE_CONFLICT) if write else _PROFILE_ERRORS,
        mode="unary", mutates=write, retry=retry, audience=("local-operator",),
        http_exposed=True, http_binding=NO_IDENTITY_HTTP, confirmation="none",
        idempotency=IdempotencySpec(mode=retry, scope="user-profile"),
    )


def _profile(
    app: UserAccountPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
) -> Any:
    return app.owner_user_profile(params, trusted_message_origin)


PROFILE_GET_SPEC = _profile_spec(write=False)
PROFILE_SET_SPEC = _profile_spec(write=True)
RESTART_SPEC = declared_spec(
    "daemon.restart", "daemon.lifecycle",
    obj(idempotencyKey=IDEMPOTENCY_KEY),
    obj(state={"const": "accepted"}, operationId=OPERATION_ID, replayed=REPLAYED),
    _ERRORS, mutates=True, scope="daemon-restart", echo_key=True,
)
HISTORY_SPEC = declared_spec(
    "autoupdate.history", "daemon.autoupdate",
    obj("limit", limit=LIMIT),
    obj(entries={"type": "array", "items": HISTORY_ENTRY}),
    _ERRORS, mutates=False, scope="autoupdate-history",
)

SPECS = (DEVICE_LIST_SPEC, PROFILE_GET_SPEC, PROFILE_SET_SPEC, RESTART_SPEC, HISTORY_SPEC)
BINDINGS = (
    *declared_bindings(DEVICE_LIST_SPEC, RESTART_SPEC, HISTORY_SPEC),
    (PROFILE_GET_SPEC, _profile), (PROFILE_SET_SPEC, _profile),
)

__all__ = ["BINDINGS", "DEVICE", "PROFILE", "SPECS"]
