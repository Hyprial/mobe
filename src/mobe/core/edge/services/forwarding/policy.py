# Decision notes (service grant exposing side, 2026-11-26):
# - An exposure's admission is explicit on protocol v7: "allow" admits every
#   member of the tailnet, "keys" admits exactly the listed peer public keys
#   and an empty list admits nobody. The daemon states which one it means on
#   every expose; there is no default.
# - The wire shape is validated here, before anything is written to the
#   sidecar, with the same rules the Go parser applies (canonical nodekeys,
#   no duplicates, no zero key, at most 4096). A request the sidecar would
#   reject is refused without a round trip.
# - The "exposed" reply never carries the key list, only a count in "keys"
#   mode. The caller's set is confirmed by that count, which is why the reply
#   check compares modes and counts and never expects keys back.
# - Gate fix (2026-11-27): confirmed_admission names its second argument
#   "request". It is a plain mapping, but the network reachability scan reads
#   a ".get" on a receiver named "wire" as a transport get, so the old name
#   put a pure comparison on an IPC-to-network path.
#
# Decision note (logged error codes, 2026-12-24):
# - A remote device's error code reaches this process unchanged, so any text can
#   arrive in it.  Only the fixed codes below and ALL_CODES may be written to the
#   log; everything else is logged as OTHER.  A test compares SIDECAR_CODES with
#   the sidecar source, so a new sidecar code cannot be forgotten here.
#
# Decision note (control connection lines, 2026-12-24, #2668):
# - The sidecar writes "control-log <kind> <JSON>" to stderr.  A line reaches the
#   daemon log only when it has exactly the keys and value forms listed here;
#   anything else is dropped.  The sidecar only bounds the form of op and code,
#   so these lists are the gate: an unlisted code is logged as OTHER, and an
#   unlisted op as "other" so that a new op does not vanish.  These lines never
#   enter the stderr tail, which error messages quote and which must keep its
#   real errors.
# - CONTROL_OPS is the table of membership budgets without the operations marked
#   on_device there, and with member-signing-key, which only the sidecars send.
#   A test compares it with the sidecar source.
"""Forwarding validation, typed errors and membership operation wait policy."""

from __future__ import annotations
import ipaddress
import json
import re
import socket
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

from mobe.core.edge.adapters.transport.network.tailcat.binary import SIDECAR_PROTOCOL_VERSION
from mobe.core.runtime.ports import TailnetError
from mobe.kernel import (
    EXPOSURE_KINDS,
    MEMBERSHIP_BUDGETS,
    ipc_errors,
    loopback_inbound_supported,
    private_metadata_violation,
)


FORWARD_PROTOCOL_VERSION = SIDECAR_PROTOCOL_VERSION


_UNSUPPORTED_PROXY_KEYS = frozenset(
    {
        "ALL_PROXY",
        "all_proxy",
    }
)


def _child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    return {
        key: value
        for key, value in environ.items()
        if not key.startswith("TS_") and key not in _UNSUPPORTED_PROXY_KEYS
    }


def _normalize_exposure(exposure: Mapping[str, object]) -> dict[str, object]:
    """Validate an exposure record; protocol v7 writes canonical ``"none"`` as ``""`` on the wire."""
    port = exposure.get("port")
    target = exposure.get("target")
    proxy_protocol = exposure.get("proxyProtocol")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ForwardingSidecarError(
            "exposure port must be between 1 and 65535", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if not isinstance(target, str) or not target:
        raise ForwardingSidecarError(
            "exposure target must be a non-empty string", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if proxy_protocol not in {"v2", "none", ""}:
        raise ForwardingSidecarError(
            "proxy protocol must be v2 or none", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    # Any local process can reach a loopback TCP port and forge a PROXY v2
    # header, so an identity-carrying exposure needs a unix socket in a
    # private directory.  The sidecar enforces the same rule.
    if proxy_protocol == "v2" and not target.startswith("unix:"):
        raise ForwardingSidecarError(
            "proxy protocol v2 requires a unix: target in a private (0700) directory",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    return {
        "port": port,
        "target": target,
        # Canonicalize the wire form "" back to the Python-side "none".
        "proxyProtocol": "none" if proxy_protocol == "" else proxy_protocol,
    }


def sidecar_exposure(record: Mapping[str, object]) -> dict[str, object]:
    """The part of an exposure record the sidecar is told: never its ``kind``."""

    return {key: record[key] for key in ("port", "target", "proxyProtocol")}


def normalize_exposure_record(record: Mapping[str, object]) -> dict[str, object]:
    """Validate a stored exposure: the sidecar fields plus an optional ``kind``.

    A record without ``kind`` is a general exposure. A present ``kind`` must
    be one this daemon knows; anything else, ``null`` included, is refused so
    that the entry takes part in neither grants nor forwarding.
    """

    normalized = _normalize_exposure(record)
    if "kind" in record:
        kind = record["kind"]
        if not isinstance(kind, str) or kind not in EXPOSURE_KINDS:
            raise ForwardingSidecarError(
                "exposure kind must be model-gateway or omitted",
                code="FORWARD_PROTOCOL", cause="invalid-request",
            )
        normalized["kind"] = kind
    return normalized


ADMISSION_ALLOW = "allow"
ADMISSION_KEYS = "keys"
MAX_ADMISSION_KEYS = 4096
_ADMISSION_MODES = frozenset({ADMISSION_ALLOW, ADMISSION_KEYS})
CANONICAL_NODEKEY = re.compile(r"nodekey:[0-9a-f]{64}")
ZERO_NODEKEY = "nodekey:" + "0" * 64


def normalize_admission(admission: object, keys: object) -> tuple[str, list[str]]:
    """Validate an exposure's admission; return it in wire order.

    ``"allow"`` takes no keys. ``"keys"`` takes a list of canonical peer
    public keys without duplicates, possibly empty (admit nobody).
    """

    if admission not in _ADMISSION_MODES:
        raise ForwardingSidecarError(
            "exposure admission must be allow or keys", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if admission == ADMISSION_ALLOW:
        if keys:
            raise ForwardingSidecarError(
                "exposure admission allow carries no keys", code="FORWARD_PROTOCOL", cause="invalid-request",
            )
        return ADMISSION_ALLOW, []
    if not isinstance(keys, Sequence) or isinstance(keys, (str, bytes)):
        raise ForwardingSidecarError(
            "exposure admission keys must be a list", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if len(keys) > MAX_ADMISSION_KEYS:
        raise ForwardingSidecarError(
            "exposure admission keys exceed the sidecar limit",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    for entry in keys:
        if (
            not isinstance(entry, str)
            or entry == ZERO_NODEKEY
            or not CANONICAL_NODEKEY.fullmatch(entry)
        ):
            raise ForwardingSidecarError(
                "exposure admission keys must be canonical nodekeys",
                code="FORWARD_PROTOCOL", cause="invalid-request",
            )
    if len(set(keys)) != len(keys):
        raise ForwardingSidecarError(
            "exposure admission keys must be unique", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    return ADMISSION_KEYS, list(keys)


def exposure_wire_request(
    normalized: Mapping[str, object], admission: str, keys: Sequence[str],
    *, key_expires_at_ms: Sequence[int] = (), expiry_capable: bool = False,
) -> dict[str, object]:
    """The ``expose`` request for a normalized exposure and its admission."""

    mode, ordered = normalize_admission(admission, keys)
    wire: dict[str, object] = dict(normalized, admission=mode)
    if wire["proxyProtocol"] == "none":
        wire["proxyProtocol"] = ""
    if key_expires_at_ms:
        if (
            len(key_expires_at_ms) != len(ordered)
            or any(type(ms) is not int or not 0 <= ms <= 2**63 - 1 for ms in key_expires_at_ms)
        ):
            raise ForwardingSidecarError(
                "invalid key expiry", code="FORWARD_PROTOCOL", cause="invalid-request",
            )
        if expiry_capable:
            wire["keyExpiresAtMs"] = list(key_expires_at_ms)
        else:
            ordered = [peer for peer, ms in zip(ordered, key_expires_at_ms, strict=True) if ms == 0]
    if mode == ADMISSION_KEYS:
        wire["keys"] = ordered
    return wire


def confirmed_admission(event: Mapping[str, object], request: Mapping[str, object]) -> bool:
    """Whether the ``exposed`` reply confirms exactly the ``request`` it answers.

    The reply echoes the exposure and the mode and, in ``"keys"`` mode, the
    number of keys it took. It never carries the keys themselves.
    """

    if _normalize_exposure(event) != _normalize_exposure(request):
        return False
    if event.get("admission") != request.get("admission"):
        return False
    if request.get("admission") == ADMISSION_ALLOW:
        return "keyCount" not in event
    count = event.get("keyCount")
    return type(count) is int and count == len(request.get("keys", ()))


def validate_unix_exposure_target(target: str) -> str:
    """Require a private, current-user directory for a unix socket target."""

    if not target.startswith("unix:"):
        return target
    path = Path(target.removeprefix("unix:"))
    if not path.is_absolute():
        raise ForwardingSidecarError(
            "unix exposure target must be absolute", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    try:
        info = path.parent.stat()
    except OSError as error:
        raise ForwardingSidecarError(
            f"unix exposure target directory is unavailable: {path.parent}",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        ) from error
    if not stat.S_ISDIR(info.st_mode):
        raise ForwardingSidecarError(
            f"unix exposure target directory must have mode 0700: {path.parent}",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    try:
        violation = private_metadata_violation(path.parent, info, mode=0o700)
    except OSError as error:
        raise ForwardingSidecarError(
            f"unix exposure target directory privacy cannot be inspected: {path.parent}",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        ) from error
    if violation == "unsafe-mode":
        raise ForwardingSidecarError(
            f"unix exposure target directory must have mode 0700: {path.parent}",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if violation == "wrong-owner":
        raise ForwardingSidecarError(
            f"unix exposure target directory must be owned by the current user: {path.parent}",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    if violation is not None:
        raise ForwardingSidecarError(
            f"unix exposure target directory must be account-private "
            f"({violation}): {path.parent}", code="FORWARD_PROTOCOL", cause="invalid-request"
        )
    return target


def validate_exposure_target(target: str) -> str:
    if target.startswith("unix:"):
        return validate_unix_exposure_target(target)
    if not target.startswith("tcp:"):
        raise ForwardingSidecarError(
            "exposure target must start with unix: or tcp:", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    address = target.removeprefix("tcp:")
    try:
        if address.startswith("["):
            host, separator, raw_port = address[1:].partition("]:")
            if not separator:
                raise ValueError
        else:
            host, separator, raw_port = address.rpartition(":")
            if not separator:
                raise ValueError
        parsed = ipaddress.ip_address(host)
        port = int(raw_port)
    except ValueError as error:
        raise ForwardingSidecarError(
            "tcp exposure target must be an explicit loopback IP:port",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        ) from error
    if not parsed.is_loopback or not 1 <= port <= 65535:
        raise ForwardingSidecarError(
            "tcp exposure target must be an explicit loopback IP:port",
            code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    return target


_INBOUND_TARGET_EXPECTATION = (
    "inbound target must be unix:<absolute-path> or tcp:127.0.0.1:<port>"
)


def _loopback_tcp_port(address: str) -> int:
    host, separator, raw_port = address.partition(":")
    if (
        not separator
        or host != "127.0.0.1"
        or not raw_port.isascii()
        or not raw_port.isdigit()
    ):
        raise ForwardingSidecarError(
            _INBOUND_TARGET_EXPECTATION, code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ForwardingSidecarError(
            _INBOUND_TARGET_EXPECTATION, code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    return port


def validate_inbound_target(target: str) -> str:
    """Accept only a private unix socket or explicit loopback TCP target."""

    if target.startswith("unix:"):
        return validate_unix_exposure_target(target)
    if target.startswith("tcp:"):
        _loopback_tcp_port(target.removeprefix("tcp:"))
        return target
    raise ForwardingSidecarError(
        _INBOUND_TARGET_EXPECTATION, code="FORWARD_PROTOCOL", cause="invalid-request",
    )


def inbound_target_from_listener(listener: str) -> str:
    """Convert a managed zenoh listener into its sidecar inbound target."""

    if listener.startswith("unixsock-stream/"):
        path = listener.removeprefix("unixsock-stream/")
        if not path or not Path(path).is_absolute():
            raise ForwardingSidecarError(
                _INBOUND_TARGET_EXPECTATION, code="FORWARD_PROTOCOL", cause="invalid-request",
            )
        return "unix:" + path
    if listener.startswith("tcp/"):
        address = listener.removeprefix("tcp/")
        _loopback_tcp_port(address)
        return "tcp:" + address
    raise ForwardingSidecarError(
        _INBOUND_TARGET_EXPECTATION, code="FORWARD_PROTOCOL", cause="invalid-request",
    )


def inbound_listener_from_target(target: str) -> str:
    """Convert a managed sidecar inbound target into its zenoh listener."""

    validate_inbound_target(target)
    if target.startswith("unix:"):
        return "unixsock-stream/" + target.removeprefix("unix:")
    return "tcp/" + target.removeprefix("tcp:")


def is_private_inbound_listener(listener: str) -> bool:
    """Whether a listener stays on the private unix or loopback TCP channel."""

    try:
        inbound_target_from_listener(listener)
    except ForwardingSidecarError:
        return False
    return True


def validate_managed_inbound_target(target: str) -> str:
    """Validate the managed channel grammar, then its platform capability."""

    validate_inbound_target(target)
    if target.startswith("tcp:") and not loopback_inbound_supported():
        raise ForwardingSidecarError(
            "managed inbound TCP is only supported on Windows; "
            "use unix:<absolute-path>", code="FORWARD_PROTOCOL", cause="invalid-request"
        )
    return target


def is_managed_private_inbound_listener(listener: str) -> bool:
    """Whether a listener passes managed-channel grammar and platform gates."""

    if not is_private_inbound_listener(listener):
        return False
    return not listener.startswith("tcp/") or loopback_inbound_supported()


def reserve_loopback_listener() -> str:
    """Reserve one kernel-assigned loopback port as a zenoh listener."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return f"tcp/127.0.0.1:{probe.getsockname()[1]}"


def validate_peer_key_address(address: str) -> str:
    """Validate the ``addr`` argument of the ``peer-key`` operation."""

    try:
        if address.startswith("["):
            host, separator, raw_port = address[1:].partition("]:")
            if not separator:
                raise ValueError
        else:
            host, separator, raw_port = address.rpartition(":")
            if not separator:
                raise ValueError
        ipaddress.ip_address(host)
        port = int(raw_port)
    except ValueError as error:
        raise ForwardingSidecarError(
            "addr must be an IP:port string", code="FORWARD_PROTOCOL", cause="invalid-request",
        ) from error
    if not 1 <= port <= 65535:
        raise ForwardingSidecarError(
            "addr must be an IP:port string", code="FORWARD_PROTOCOL", cause="invalid-request",
        )
    return address


def parse_derp_map(event: dict[str, object]) -> tuple[str | None, str | None]:
    """Return the sidecar-reported DERP map URL and source, if any."""

    raw_url = event.get("derpMapURL")
    raw_source = event.get("derpMapSource")
    return (
        raw_url if isinstance(raw_url, str) else None,
        raw_source if isinstance(raw_source, str) else None,
    )


class ForwardingSidecarError(TailnetError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: dict | None = None,
        cause: str | None = None,
    ) -> None:
        self.cause = cause
        super().__init__(message, code=code, details=details)


SIDECAR_CODES = frozenset({
    "ALREADY_UP",
    "AUTHORITY_PIN_MISMATCH",
    "AUTHORITY_REQUIRED",
    "AUTHORITY_UNREACHABLE",
    "BAD_REQUEST",
    "CONFIRMATION_REQUIRED",
    "DEVICE_NOT_FOUND",
    "DIAL_FAILED",
    "FORWARDING_UNAVAILABLE",
    "FORWARD_PROTOCOL",
    "INTERNAL",
    "INVITE_CONSUMED",
    "INVITE_EXPIRED",
    "INVITE_GENERATION_MISMATCH",
    "INVITE_INVALID",
    "INVITE_VERSION_UNSUPPORTED",
    "INVITE_WITHDRAWN",
    "KEY_FILE_INVALID",
    "LAST_AUTHORITY_REFUSED",
    "MAILBOX_BOX_EXPIRED",
    "MAILBOX_BOX_INVALID",
    "MEMBERSHIP_ALREADY_INITIALIZED",
    "MEMBERSHIP_BACKUP_FAILED",
    "MEMBERSHIP_LEASE_EXPIRED",
    "MEMBERSHIP_LIMIT_EXCEEDED",
    "MEMBERSHIP_NOT_INITIALIZED",
    "MEMBERSHIP_STORE_INVALID",
    "MEMBER_CONFLICT",
    "MEMBER_REVOKED",
    "MEMBER_UNKNOWN",
    "NETWORK_NOT_QUIESCENT",
    "NOT_UP",
    "OPERATION_CONFLICT",
    "ORG_ACTION_NOT_AUTHORIZED",
    "PEER_UNKNOWN",
    "PEER_UPGRADE_REQUIRED",
    "PORT_IN_USE",
    "RELAY_MAP_UNREACHABLE",
    "RELAY_MAP_UNTRUSTED",
    "REVISION_CONFLICT",
    "ROSTER_DAMAGED",
    "ROSTER_REFUSED",
    "ROSTER_ROLLBACK",
    "ROSTER_SIGNER_CONFLICT",
    "ROSTER_UNREADABLE",
    "SELF_REVOKE_REFUSED",
    "SIDECAR_EXPOSE_UNSUPPORTED",
    "SIDECAR_PROTOCOL_MISMATCH",
    "START_FAILED",
})
OTHER_CODE = "OTHER"


def logged_code(error: BaseException) -> str:
    """The error code as it may appear in the log; unknown text becomes ``OTHER``."""
    code = getattr(error, "code", None)
    if code is None:
        return type(error).__name__
    known = isinstance(code, str) and (code in SIDECAR_CODES or code in ipc_errors.ALL_CODES)
    return code if known else OTHER_CODE


CONTROL_LOG_PREFIX = "control-log "
CONTROL_OPS = frozenset(op for op, budget in MEMBERSHIP_BUDGETS.items() if not budget.on_device) | {"member-signing-key"}
_CONTROL_MARKS = frozenset({"OK", "incomplete", "unwritable", "unanswered", OTHER_CODE})
_CONTROL_KINDS = {
    "request": frozenset({"op", "id", "stage", "dialMs", "totalMs", "bytesReceived", "code"}),
    "served": frozenset({"op", "id", "frameMs", "answerMs", "code"}),
    "omitted": frozenset({"count"}),
}
_CONTROL_NUMBERS = frozenset({"dialMs", "totalMs", "bytesReceived", "frameMs", "answerMs", "count"})
_CONTROL_ID = re.compile(r"(?:[0-9a-f]{8})?")
_CONTROL_OP = re.compile(r"[a-z0-9-]{1,32}")


def control_log_entry(note: str) -> tuple[str, dict[str, object]] | None:
    """The log event and fields of a sidecar ``control-log`` line, or ``None``."""
    kind, _, body = note.removeprefix(CONTROL_LOG_PREFIX).partition(" ")
    keys = _CONTROL_KINDS.get(kind)
    if not note.startswith(CONTROL_LOG_PREFIX) or keys is None or len(body) > 512:
        return None
    try:
        fields = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict) or fields.keys() != keys:
        return None
    if any(type(fields[key]) is not int or not 0 <= fields[key] < 2**31 for key in keys & _CONTROL_NUMBERS):
        return None
    if kind != "omitted":
        op, identifier, code = fields["op"], fields["id"], fields["code"]
        if not all(isinstance(value, str) for value in (op, identifier, code)):
            return None
        if _CONTROL_OP.fullmatch(op) is None or (kind == "request" and op == "none"):
            return None
        if _CONTROL_ID.fullmatch(identifier) is None:
            return None
        if op not in CONTROL_OPS and op not in ("invalid", "none"):
            fields["op"] = "other"
        if kind == "request" and fields["stage"] not in ("dial", "send", "reply"):
            return None
        if code not in _CONTROL_MARKS and code not in SIDECAR_CODES and code not in ipc_errors.ALL_CODES:
            fields["code"] = OTHER_CODE
    return f"forwarding.control.{kind}", fields


def remote_cause(code: str) -> str | None:
    """Mark a sidecar-reported error whose code alone does not say what failed."""
    return "remote-error" if code == "FORWARD_PROTOCOL" else None


class SidecarCapabilityMissing(ForwardingSidecarError):
    """Refused before sending: this sidecar did not declare the command's capability.

    Nothing was asked of the sidecar, so the refusal says nothing about its health
    and does not replace the supervisor's last membership observation.
    """


REQUEST_MEMBERSHIP_WAIT_SECONDS = MEMBERSHIP_BUDGETS["membership-status"].seconds


def membership_wait_seconds(op: str, requested: float | None) -> float:
    """Use the operation budget unless the caller supplies a tighter bound."""

    allowance = MEMBERSHIP_BUDGETS[op].seconds
    return allowance if requested is None else min(float(requested), allowance)
