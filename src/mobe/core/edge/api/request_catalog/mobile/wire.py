"""Length-prefixed UTF-8 JSON framing, envelope validation, and catalog digests for mobile RPC."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .codec import _no_dup_keys, canonical_json_bytes

WIRE_PROTOCOL = "mobe-mobile/1"
WIRE_PROTOCOL_PREFIX = "mobe-mobile/"
INTERFACE_VERSION = 1

MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_REQUEST_PARAMS_BYTES = 1 * 1024 * 1024
MAX_RESPONSE_RESULT_BYTES = 8 * 1024 * 1024

PAIR_REQUEST_ID_RE = re.compile(r"^p_[A-Za-z0-9_-]{22}$")
HELLO_REQUEST_ID_RE = re.compile(r"^h_[A-Za-z0-9_-]{22}$")
RPC_REQUEST_ID_RE = re.compile(r"^r_[A-Za-z0-9_-]{22}$")
OPERATION_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{22,128}$")
CONFIRMATION_FIELDS = ("confirmation", "preview", "previewOf")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_PATH_TOKEN_RE = re.compile(r"(?:[A-Za-z]:\\|/)[^\s\"']+")
_DATA_PATH_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9._-])(?:[A-Za-z]:\\|/)[^\s\"']+")
_ENV_TOKEN_RE = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)")
_SECRET_TOKEN_RE = re.compile(r"\b(?:tc[A-Za-z0-9_-]{8,}|code:[0-9]{8})\b")
_SENSITIVE_DATA_KEY_RE = re.compile(
    r"(?:path|file|dir|env|home|socket|secret|token|bearer|password|credential|keyfile|cookie|auth)",
    re.IGNORECASE,
)


class FrameProtocolError(ValueError):
    """Raised when a stream frame violates section 2 length, UTF-8, or JSON rules."""


def _reject_json_constant(token: str) -> Any:
    raise FrameProtocolError(f"unsupported JSON constant: {token}")


def _read_exact(stream: Any, count: int, *, allow_eof_at_start: bool = False) -> bytes | None:
    buf = bytearray()
    while len(buf) < count:
        chunk = stream.recv(count - len(buf))
        if not chunk:
            if allow_eof_at_start and not buf:
                return None
            raise FrameProtocolError("unexpected EOF while reading frame")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(stream: Any) -> dict[str, Any] | None:
    """Read one bounded u32_be length-prefixed UTF-8 JSON object frame."""

    header = _read_exact(stream, 4, allow_eof_at_start=True)
    if header is None:
        return None
    length = int.from_bytes(header, "big")
    if length < 1 or length > MAX_FRAME_BYTES:
        raise FrameProtocolError(f"invalid frame length: {length}")
    payload = _read_exact(stream, length)
    assert payload is not None
    if payload.startswith(b"\xef\xbb\xbf"):
        raise FrameProtocolError("UTF-8 BOM is not allowed")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise FrameProtocolError("frame payload is not valid UTF-8") from error
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_dup_keys,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError) as error:
        raise FrameProtocolError(str(error)) from error
    if not isinstance(parsed, dict):
        raise FrameProtocolError("frame payload must be a JSON object")
    return parsed


def encode_frame(payload: Mapping[str, Any]) -> bytes:
    """Encode a JSON object into a u32_be length-prefixed UTF-8 frame."""

    try:
        body = json.dumps(
            payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise FrameProtocolError(f"frame payload is not JSON-serializable: {error}") from error
    if not 1 <= len(body) <= MAX_FRAME_BYTES:
        raise FrameProtocolError(f"encoded frame length out of bounds: {len(body)}")
    return len(body).to_bytes(4, "big") + body


def write_frame(stream: Any, payload: Mapping[str, Any]) -> None:
    """Serialize and write one frame onto a local IPC stream."""

    stream.sendall(encode_frame(payload))


def compute_method_revision(
    name: str,
    mutates: bool,
    params_schema: Mapping[str, Any],
    result_schema: Mapping[str, Any],
    mode: str = "unary",
    confirmation: Mapping[str, Any] | None = None,
) -> str:
    """Compute the section 7.4 sha256 revision digest for one mobile method entry.

    ``confirmation`` holds the published ``CONFIRMATION_FIELDS`` of an entry that carries them.
    """

    document: dict[str, Any] = {
        "mutates": bool(mutates),
        "name": name,
        "paramsSchema": params_schema,
        "resultSchema": result_schema,
    }
    if mode != "unary":
        document["mode"] = mode
    document.update(confirmation or {})
    return "sha256:" + hashlib.sha256(canonical_json_bytes(document)).hexdigest()


def compute_catalog_digest(entries: Iterable[Mapping[str, Any]]) -> str:
    """Compute the section 4.1 catalogDigest over the sorted method projection."""

    ordered = sorted(entries, key=lambda item: str(item["name"]))
    projected: list[dict[str, Any]] = []
    for entry in ordered:
        item: dict[str, Any] = {
            "mutates": bool(entry["mutates"]),
            "name": str(entry["name"]),
            "paramsSchema": entry["paramsSchema"],
            "resultSchema": entry["resultSchema"],
        }
        mode = entry.get("mode", "unary")
        if mode != "unary":
            item["mode"] = str(mode)
        item.update({field: entry[field] for field in CONFIRMATION_FIELDS if field in entry})
        projected.append(item)
    document = {"methods": projected, "schemaVersion": INTERFACE_VERSION}
    return "sha256:" + hashlib.sha256(canonical_json_bytes(document)).hexdigest()


def _parse_client_version(wire: object, interface_version: object) -> Any:
    if type(interface_version) is int:
        return interface_version
    if isinstance(wire, str) and wire.startswith(WIRE_PROTOCOL_PREFIX):
        suffix = wire[len(WIRE_PROTOCOL_PREFIX) :]
        if suffix.isdigit():
            return int(suffix)
        return wire
    return interface_version if interface_version is not None else wire


def check_protocol_version(
    frame: Mapping[str, Any], *, require_interface_version: bool
) -> dict[str, Any] | None:
    """Return VERSION_MISMATCH data when wire or interfaceVersion is incompatible."""

    wire = frame.get("wire")
    has_iv = "interfaceVersion" in frame
    iv = frame.get("interfaceVersion")
    wire_ok = wire == WIRE_PROTOCOL
    iv_ok = (type(iv) is int and iv == INTERFACE_VERSION) if (require_interface_version or has_iv) else True
    if wire_ok and iv_ok:
        return None
    client_ver = _parse_client_version(wire, iv)
    return {"reason": "protocol-version", "client": client_ver, "daemon": INTERFACE_VERSION}


def safe_request_id(frame: Mapping[str, Any]) -> str:
    """Echo a bounded printable requestId when readable, else empty string."""

    raw = frame.get("requestId")
    if isinstance(raw, str) and _SAFE_ID_RE.fullmatch(raw):
        return raw
    return ""


def sanitize_error_message(message: str) -> str:
    """Redact filesystem paths, env references, and secret-like tokens from wire error messages."""

    cleaned = _PATH_TOKEN_RE.sub("<redacted>", message)
    cleaned = _ENV_TOKEN_RE.sub("<redacted>", cleaned)
    cleaned = _SECRET_TOKEN_RE.sub("<redacted>", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:240] if cleaned else "request failed"


def sanitize_error_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively drop sensitive keys and redact path/env/secret tokens from wire error data."""

    if value is None or isinstance(value, (bool, int, float)):
        return value
    if _depth >= 4:
        return "<redacted>"
    if isinstance(value, str):
        cleaned = _DATA_PATH_TOKEN_RE.sub("<redacted>", value)
        cleaned = _ENV_TOKEN_RE.sub("<redacted>", cleaned)
        cleaned = _SECRET_TOKEN_RE.sub("<redacted>", cleaned)
        return cleaned[:240]
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _SENSITIVE_DATA_KEY_RE.search(key_text):
                continue
            sanitized[key_text] = sanitize_error_data(item, _depth=_depth + 1)
        return sanitized if (sanitized or not value) else None
    if isinstance(value, (list, tuple)):
        return [sanitize_error_data(item, _depth=_depth + 1) for item in value]
    return "<redacted>"


def error_frame(
    *,
    request_id: str,
    code: str,
    message: str,
    dispatch: str = "not-dispatched",
    data: Any = None,
    method: str | None = None,
) -> dict[str, Any]:
    """Construct a section 5 wire error envelope."""

    payload: dict[str, Any] = {
        "wire": WIRE_PROTOCOL,
        "type": "response",
        "requestId": request_id,
        "ok": False,
        "dispatch": dispatch,
        "code": code,
        "message": sanitize_error_message(message),
        "data": sanitize_error_data(data),
    }
    if method is not None:
        payload["method"] = method
    return payload
