"""Rows of an organization's signed device list: encode, sign and verify.

Pure functions over bytes that the caller passes in; no file, clock or key store
is read.  The format is in ``contract/org-network/signed-roster.md`` and the Go
side is the sidecar's Go package ``signedroster``, which alone merges lists.
Both sides read ``contract/fixtures/signed-roster/rows.json``.

``read_row`` checks the form only: use it for rows from the local sidecar, which has
verified them.  ``next_numbers`` gives ``join`` and ``n`` of the row that follows the
winning row; its cases are in ``next.json`` beside the shared rows.

``sign_change`` and ``verify_changes`` are for declarations about signing keys; their
cases are in ``signer-changes.json``.  Without ``device`` the old key confirms the next
one.  The daemon signs none of those: it has no earlier private key, so a changed key
always needs a new pinning.  With ``device`` the first managing device confirms the key
of another one.

``pair_revision`` names the current rows of two devices in one space, for direct
messages; the sidecar computes the same and ``pair.json`` holds the shared cases.

The raw bytes of a row are what is signed, stored and passed on.  Encode a row
once, when it is signed, and never again.
"""

import base64
import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

PURPOSE = b"mobe-org-roster-row-v1\0"
VERSION = 1
MAX_ROW = 64 << 10
PAIR_PURPOSE = b"mobe-dm-pair-v1\0"
CHANGE_PURPOSE = b"mobe-org-roster-signer-v1\0"
CHANGE_FIELDS = ("v", "org", "previous", "signer")
MAX_CHANGE = 4 << 10
MAX_CHANGES = 16
MAX_TEXT = 1024
MAX_NUMBER = 2**53 - 1
STATES = ("active", "device-removed", "member-removed")
FIELDS = (
    "v",
    "org",
    "device",
    "uid",
    "deviceUid",
    "masterPublic",
    "serverPublic",
    "signingPublic",
    "spaces",
    "state",
    "join",
    "n",
    "signer",
)

_DEVICE_UID = re.compile(r"[0-9a-f]{32}")
_NODE_KEY = re.compile(r"nodekey:(?!0{64})[0-9a-f]{64}")


class SignedRosterError(ValueError):
    """The row, its signer or its signature is refused."""


def encode_row(row: Mapping[str, Any]) -> bytes:
    """Return the bytes to sign for a complete row; refuse one that is not valid."""
    _check(row)
    wire = json.dumps({name: row[name] for name in FIELDS}, ensure_ascii=False, separators=(",", ":"))
    raw = wire.encode()
    if len(raw) > MAX_ROW:
        raise SignedRosterError("row is too large")
    return raw


def sign_row(raw: bytes, private_key: bytes) -> bytes:
    """Sign the bytes of a row with the raw private key of the signer it names."""
    key = Ed25519PrivateKey.from_private_bytes(private_key)
    if _decode(raw)["signer"] != base64.b64encode(key.public_key().public_bytes_raw()).decode():
        raise SignedRosterError("row names another signer")
    return key.sign(PURPOSE + raw)


def read_row(raw: bytes) -> dict[str, Any]:
    """Return the content of a row that was verified before."""
    return _decode(raw)


def next_numbers(current: Mapping[str, Any] | None, state: str, *, admit: bool = False) -> tuple[int, int]:
    """Return ``join`` and ``n`` after the winning row; ``admit`` is for a new invitation."""
    if current is None:
        return 1, 1
    if not admit and STATES.index(state) < STATES.index(current["state"]):
        raise SignedRosterError("device is removed")
    join, n = current["join"] + admit, current["n"] + 1
    if max(join, n) > MAX_NUMBER:
        raise SignedRosterError("row number cannot rise further")
    return join, n


def pair_revision(space: str, left: Mapping[str, Any], right: Mapping[str, Any]) -> tuple[str, int] | None:
    """Return the text and the number that both devices give this pair, or None when it has none.

    ``n`` and all other devices are left out, so an unrelated change keeps the value.
    """
    rows = sorted((left, right), key=lambda row: row["device"])
    if rows[0]["device"] == rows[1]["device"] or any(
        row["state"] != "active" or row["uid"] is None or space not in row["spaces"] for row in rows
    ):
        return None
    fields = [left["org"], space]
    for row in rows:
        fields += [row["device"], row["uid"], row["masterPublic"], row["serverPublic"], str(row["join"])]
    encoded = [field.encode() for field in fields]
    digest = hashlib.sha256(PAIR_PURPOSE + b"".join(len(field).to_bytes(4, "big") + field for field in encoded))
    return digest.hexdigest(), max(1, int.from_bytes(digest.digest()[:8], "big") >> 11)


def verify_row(raw: bytes, signature: bytes, trusted: Collection[str], org: str) -> dict[str, Any]:
    """Return the content of a row signed by a trusted managing device of ``org``."""
    row = _decode(raw)
    if row["org"] != org:
        raise SignedRosterError("row belongs to another organization")
    if row["signer"] not in trusted:
        raise SignedRosterError("signer is not trusted")
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(row["signer"]))
    try:
        key.verify(signature, PURPOSE + raw)
    except InvalidSignature as error:
        raise SignedRosterError("signature does not match") from error
    return row


def sign_change(org: str, signer: str, previous: bytes, device: str | None = None) -> tuple[bytes, bytes]:
    """Declare ``signer`` with the raw private key before it, or as the key of ``device``."""
    key = Ed25519PrivateKey.from_private_bytes(previous)
    old = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    if not _text(org) or not _signing_key(signer) or signer == old or not (device is None or _text(device)):
        raise SignedRosterError("declaration is not valid")
    raw = encode_change(org, old, signer, device)
    return raw, key.sign(CHANGE_PURPOSE + raw)


def encode_change(org: str, previous: str, signer: str, device: str | None = None) -> bytes:
    """Return the bytes to sign for a declaration; ``device`` names another managing device."""
    change = dict(zip(CHANGE_FIELDS, (VERSION, org, previous, signer))) | ({} if device is None else {"device": device})
    return json.dumps(change, ensure_ascii=False, separators=(",", ":")).encode()


def sign_statement(raw: bytes, private_key: bytes) -> bytes:
    """Sign a row, or a declaration for another managing device, that names this key as its signer."""
    value = _parse(raw, MAX_ROW)
    if not isinstance(value, Mapping) or "previous" not in value:
        return sign_row(raw, private_key)
    if value.get("device") is None:
        raise SignedRosterError("only the key of another device is confirmed here")
    same, signature = sign_change(value.get("org"), value.get("signer"), private_key, value["device"])
    if same != raw:
        raise SignedRosterError("declaration names another signer")
    return signature


def verify_changes(changes: Sequence[tuple[bytes, bytes]], org: str) -> tuple[list[str], dict[str, str]]:
    """Return the keys of the chain, oldest first, and the confirmed key of each other device.

    One wrong declaration refuses all of them.
    """
    if len(changes) > MAX_CHANGES:
        raise SignedRosterError("too many declarations")
    keys: list[str] = []
    confirmed: dict[str, str] = {}
    for raw, signature in changes:
        change = _parse(raw, MAX_CHANGE)
        if not isinstance(change, Mapping) or set(change) - {"device"} != set(CHANGE_FIELDS):
            raise SignedRosterError("declaration does not have exactly the known fields")
        previous, signer = change["previous"], change["signer"]
        if (
            not _number(change["v"]) or change["v"] != VERSION or change["org"] != org
            or not _signing_key(previous) or not _signing_key(signer)
            or "device" in change and not _text(change["device"])
        ):
            raise SignedRosterError("declaration is not valid")
        keys = keys or [previous]
        device = change.get("device")
        if (
            previous != keys[-1] or signer in keys or signer in confirmed.values() or device in confirmed
            or device is None and confirmed
        ):
            raise SignedRosterError("declarations are not a chain")
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(previous)).verify(signature, CHANGE_PURPOSE + raw)
        except InvalidSignature as error:
            raise SignedRosterError("signature does not match") from error
        if device is None:
            keys.append(signer)
        else:
            confirmed[device] = signer
    return keys, confirmed


def _decode(raw: bytes) -> dict[str, Any]:
    row = _parse(raw, MAX_ROW)
    _check(row)
    return row


def _parse(raw: bytes, limit: int) -> Any:
    if len(raw) > limit:
        raise SignedRosterError("row is too large")
    try:
        return json.loads(raw.decode(), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as error:
        raise SignedRosterError("row is not valid JSON") from error


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise SignedRosterError("row repeats a field")
    return found


def _check(row: Any) -> None:
    if not isinstance(row, Mapping) or set(row) != set(FIELDS):
        raise SignedRosterError("row does not have exactly the known fields")
    active = row["state"] == "active"
    device_keys = (row["deviceUid"], row["signingPublic"])
    node_keys = (row["masterPublic"], row["serverPublic"])
    spaces = row["spaces"]
    valid = (
        _number(row["v"])
        and row["v"] == VERSION
        and _text(row["org"])
        and _text(row["device"])
        and (row["uid"] is None or _text(row["uid"]))
        and (device_keys == (None, None) or _matches(_DEVICE_UID, device_keys[0]) and _signing_key(device_keys[1]))
        and (
            node_keys == (None, None)
            and not active
            or all(_matches(_NODE_KEY, key) for key in node_keys)
            and node_keys[0] != node_keys[1]
        )
        and isinstance(spaces, list)
        and all(_text(space) for space in spaces)
        and all(left < right for left, right in zip(spaces, spaces[1:]))
        and row["state"] in STATES
        and _number(row["join"])
        and _number(row["n"])
        and _signing_key(row["signer"])
    )
    if not valid:
        raise SignedRosterError("row content is not valid")


def _text(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\ufffd" in value:
        return False
    try:
        return len(value.encode()) <= MAX_TEXT
    except UnicodeEncodeError:
        return False


def _number(value: Any) -> bool:
    return type(value) is int and 1 <= value <= MAX_NUMBER


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _signing_key(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return len(raw) == 32 and base64.b64encode(raw).decode() == value


__all__ = [
    "STATES", "SignedRosterError", "encode_change", "encode_row", "next_numbers", "pair_revision", "read_row",
    "sign_change", "sign_row", "sign_statement", "verify_changes", "verify_row",
]
