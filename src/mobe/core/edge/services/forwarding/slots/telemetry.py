"""Connection close telemetry parsing helpers for forwarding sidecar status."""

from __future__ import annotations

from typing import Any

from ..policy import ForwardingSidecarError

_BASE_ERRORS = {"eof", "reset", "timeout", "canceled"}
_CLOSE_SIDES = {"local", "peer", "both"}
_MAX_OTHER_LENGTH = 40


def _integer(value: object, *, maximum: int | None = None) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 0
        and (maximum is None or value <= maximum)
    )


def _error_class(value: object) -> bool:
    if not isinstance(value, str):
        return False
    return value in _BASE_ERRORS or (
        value.startswith("other:")
        and 6 < len(value) <= 6 + _MAX_OTHER_LENGTH
        and all(character.isalnum() or character in "._-" for character in value[6:])
    )


def _invalid() -> ForwardingSidecarError:
    return ForwardingSidecarError(
        "forwarding status has invalid connection telemetry", code="FORWARD_PROTOCOL", cause="invalid-reply",
    )


def _parse_telemetry_identity(
    value: dict[str, Any],
) -> tuple[str | None, int | None]:
    slot = value.get("slot")
    if "slot" in value and (not isinstance(slot, str) or not slot):
        raise _invalid()
    port = value["mapPort"]
    if port is None:
        if slot is None:
            raise _invalid()
    elif not _integer(port, maximum=65535) or port == 0:
        raise _invalid()
    return slot, port


def _parse_close(
    value: object, *, peer: str, slot: str | None, port: int | None
) -> dict[str, Any]:
    base_keys = {
        "peer",
        "mapPort",
        "bytesIn",
        "bytesOut",
        "durationMs",
        "closeSide",
        "errors",
    }
    if not isinstance(value, dict) or set(value) not in (
        base_keys,
        base_keys | {"slot"},
    ):
        raise _invalid()
    close_slot, close_port = _parse_telemetry_identity(value)
    errors = value["errors"]
    if (
        value["peer"] != peer
        or close_slot != slot
        or close_port != port
        or not _integer(value["bytesIn"])
        or not _integer(value["bytesOut"])
        or not _integer(value["durationMs"])
        or not isinstance(value["closeSide"], str)
        or value["closeSide"] not in _CLOSE_SIDES
        or not isinstance(errors, dict)
        or set(errors) != {"in", "out"}
        or not _error_class(errors["in"])
        or not _error_class(errors["out"])
    ):
        raise _invalid()
    normalized = {
        "peer": peer,
        "mapPort": port,
        "bytesIn": value["bytesIn"],
        "bytesOut": value["bytesOut"],
        "durationMs": value["durationMs"],
        "closeSide": value["closeSide"],
        "errors": {"in": errors["in"], "out": errors["out"]},
    }
    if slot is not None:
        normalized["slot"] = slot
    return normalized
