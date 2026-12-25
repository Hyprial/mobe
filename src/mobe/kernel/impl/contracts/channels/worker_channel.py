"""Narrow IPC surface for one managed worker; no host administration paths."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from mobe.kernel.impl.contracts.daemon import ipc_errors
from mobe.kernel.impl.primitives.uri import parse_agent_uri

MAX_FRAME_BYTES = 8 * 1024 * 1024
SUMMARY_MAX_BYTES = 512
MAX_TIME_MS = 253_402_300_799_999
SUMMARY_REQUIRED_DATA_KEYS = ("summaryBytes", "maxBytes")
_SUMMARY_MARKER = "…[全文 {size} 字节，用 read_body 读取]"

IPC_MESSAGE_READ_BODY = "message.read_body"
SettleHint = Literal["ack", "keep"]
IPC_MESSAGE_SETTLE_HINT = "message.settle_hint"

_SUMMARY_MESSAGE = (
    "summary is the only part of a message that enters the recipient's "
    f"context and must be at most {SUMMARY_MAX_BYTES} bytes of UTF-8"
)


def _refuse_summary(reason: str) -> ipc_errors.DaemonRequestError:
    return ipc_errors.DaemonRequestError(
        ipc_errors.SUMMARY_REQUIRED, _SUMMARY_MESSAGE,
        {"field": "summary", "reason": reason, "maxBytes": SUMMARY_MAX_BYTES},
    )


def check_summary(value: object, *, required: bool) -> str | None:
    """Validate a summary, returning it unchanged."""

    if value is None:
        if not required:
            return None
        raise _refuse_summary("missing")
    if not isinstance(value, str):
        raise _refuse_summary("not_string")
    if value.strip() == "":
        raise _refuse_summary("empty")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise _refuse_summary("invalid_utf8") from error
    if len(encoded) > SUMMARY_MAX_BYTES:
        raise ipc_errors.DaemonRequestError(
            ipc_errors.SUMMARY_REQUIRED, _SUMMARY_MESSAGE,
            {"summaryBytes": len(encoded), "maxBytes": SUMMARY_MAX_BYTES},
        )
    return value


def summary_from_text(text: str) -> str:
    """Derive a summary from text a person wrote.

    Short text is its own summary.  Longer text keeps the longest prefix that
    fits on a UTF-8 character boundary beside an explicit marker naming the
    full byte count, so the reader knows the body was not truncated.  The
    result is deterministic: a retried Lark inbound must reproduce the same
    receipt digest.
    """

    size = len(text.encode("utf-8"))
    if size <= SUMMARY_MAX_BYTES:
        return text
    marker = _SUMMARY_MARKER.format(size=size)
    budget = SUMMARY_MAX_BYTES - len(marker.encode("utf-8"))
    used = 0
    end = 0
    for index, character in enumerate(text):
        width = len(character.encode("utf-8"))
        if used + width > budget:
            break
        used += width
        end = index + 1
    return text[:end] + marker


# targets retains today's visibility; AT09 owns filtering, not this boundary.
METHOD_PARAMS = {
    "identity.whoami": frozenset(),
    "routine.plan": frozenset({"yaml", "label"}),
    "agent.grant.check": frozenset({"scenario"}),
    "agent.grant.visibility": frozenset({"scenario"}),
    "targets": frozenset({"kind"}),
    "message.pending.list": frozenset({"fetched"}),
    # Coalesced batch read: cursor replay and successor capture.  There is
    # deliberately no exclusion set -- the signed predecessor cursor is the
    # only successor boundary.
    "message.pending.batch": frozenset({"cursor", "afterCursor"}),
    "progress.list": frozenset({"deliveryId", "sinceSeq"}),
    "message.send": frozenset({"to", "message", "summary"}),
    "message.reply": frozenset({"messageId", "message", "summary", "mentions", "noMention"}),
    "message.ack": frozenset({"messageId"}),
    # Literal by necessity: kernel cannot import the daemon's ports module.
    # tests/daemon/application/transport/channel/summary pins these equal to
    # IPC_MESSAGE_READ_BODY / IPC_MESSAGE_SETTLE_HINT.
    "message.read_body": frozenset({"messageId"}),
    "message.settle_hint": frozenset({"messageId"}),
    "workflow.complete": frozenset(
        {"graphId", "nodeId", "requestId", "reasonRef", "outputText"}
    ),
    "workflow.fail": frozenset(
        {"graphId", "nodeId", "requestId", "reasonRef", "outputText"}
    ),
}


WORKER_CHANNEL_METHODS = frozenset(METHOD_PARAMS)


class WorkerChannelError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class WorkerBinding:
    actor: str
    session_ref: str
    daemon_epoch: str

    def __post_init__(self) -> None:
        if not isinstance(self.actor, str) or parse_agent_uri(self.actor) is None:
            raise WorkerChannelError(
                ipc_errors.INVALID_ARGUMENT, "A canonical agent actor is required"
            )
        if any(
            not isinstance(value, str)
            or not value
            or len(value) > 512
            or any(ord(c) < 32 for c in value)
            for value in (self.actor, self.session_ref, self.daemon_epoch)
        ):
            raise WorkerChannelError(
                ipc_errors.INVALID_ARGUMENT, "Invalid worker binding"
            )

    def envelope(self, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "actor": self.actor,
            "sessionRef": self.session_ref,
            "daemonEpoch": self.daemon_epoch,
            "request": request,
        }


class _RequestIdKey(str):
    """A key the daemon filled in from a request id because the caller gave none."""


class DirectSendKey(_RequestIdKey):
    """An implicit IPC key from the direct-send request ID space, never a caller's explicit key."""

    _prefix = "dm1."

    @classmethod
    def request_id(cls, method: str, params: dict[str, Any] | None, nonce: str) -> str:
        if method != "message.send" or not params or not params.get("sessionRef") or "idempotencyKey" in params:
            return nonce
        targets = params.get("to")
        if isinstance(targets, list) and any(isinstance(t, str) and t.startswith("user:") for t in targets):
            return cls._prefix + nonce
        return nonce

    @staticmethod
    def given_by_caller(key: object) -> bool:
        return bool(key) and not isinstance(key, _RequestIdKey)

    @classmethod
    def implicit(cls, request_id: str, key: str) -> str:
        key = _RequestIdKey(key)
        if not request_id.startswith(cls._prefix):
            return key
        nonce = request_id[len(cls._prefix):]
        try:
            value = UUID(nonce)
        except ValueError:
            return key
        return cls(key) if value.version == 4 and str(value) == nonce else key


def bound_request(
    request: object, binding: WorkerBinding
) -> tuple[str, dict[str, Any]]:
    """Validate on BOTH sides of the relay, then stamp the fixed identity.

    Never forward unknown fields: e.g. resourcePaths on message.send can read
    a host file even though the method itself is appropriate for a worker.
    """
    if (
        not isinstance(request, dict)
        or set(request) - {"version", "id", "method", "params"}
        or type(request.get("version")) is not int
        or request["version"] != 1
    ):
        raise WorkerChannelError(ipc_errors.INVALID_REQUEST, "Invalid worker IPC frame")
    method = request.get("method")
    if not isinstance(method, str) or method not in METHOD_PARAMS:
        raise WorkerChannelError(
            ipc_errors.METHOD_NOT_FOUND, "Method unavailable on the worker channel"
        )
    request_id = request.get("id")
    if request_id is not None and (
        not isinstance(request_id, str) or not 0 < len(request_id) <= 256
    ):
        raise WorkerChannelError(ipc_errors.INVALID_REQUEST, "Invalid request id")
    params = request.get("params", {})
    if not isinstance(params, dict):
        raise WorkerChannelError(
            ipc_errors.INVALID_ARGUMENT, "Invalid worker parameters"
        )
    for key, expected in (
        ("actor", binding.actor),
        ("sessionRef", binding.session_ref),
    ):
        if key in params and params[key] != expected:
            raise WorkerChannelError(
                ipc_errors.CALLER_NOT_AUTHORIZED,
                "Worker identity does not match channel",
            )
    if set(params) - METHOD_PARAMS[method] - {"actor", "sessionRef"}:
        raise WorkerChannelError(
            ipc_errors.INVALID_ARGUMENT, "Parameter unavailable on the worker channel"
        )
    forwarded = {**params, "actor": binding.actor, "sessionRef": binding.session_ref}
    if method == "message.send":
        if request_id is None:
            raise WorkerChannelError(
                ipc_errors.INVALID_REQUEST, "message.send requires a stable request id"
            )
        # JSON tuple avoids delimiter collisions between user-controlled IDs.
        key = json.dumps(
            [binding.actor, binding.session_ref, binding.daemon_epoch, request_id],
            separators=(",", ":"),
        )
        operation = str(uuid5(NAMESPACE_URL, "worker-channel:" + key))
        forwarded["idempotencyKey"] = DirectSendKey.implicit(request_id, operation)
    return method, forwarded
