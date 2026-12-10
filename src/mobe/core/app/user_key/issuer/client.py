"""Network client for the mobe user-key issuer endpoints.

The client never owns an access token and never logs one. A caller supplies a
JSON POST function that already carries the bearer credential; responses are
closed shapes checked before any token or key material is returned.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

KEY_ID = re.compile(r"ed25519:[0-9a-f]{32}\Z")
TEXT_LIMIT = 65536


class IssuerError(RuntimeError):
    """A sanitized issuer failure; never includes a token or body."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _text(value: object, *, maximum: int = 1024) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)
    )


def _integer(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**53


def _challenge_text(value: object) -> bool:
    """Validate the issuer's newline-separated challenge text.

    The issuer joins the version and five fields with newlines (see
    ``challengeText`` in the issuer repository); this client signs the text
    verbatim and never parses it. The accepted rule is ``char == "\n"`` or
    ``char.isprintable()``. That is deliberately stricter than the issuer's
    ``isSafeText``: it also rejects DEL/C1, separators, format characters,
    private-use and unassigned characters. This is safe for today's format
    because the client-controlled ``deviceUid`` is a 32-character lowercase
    hexadecimal UUID4 and the other fields are the issuer's base64/base64url,
    UUID and constant values. Re-evaluate this rule if any field's character
    set is widened beyond ASCII.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= TEXT_LIMIT
        and not any(
            (char != "\n" and not char.isprintable())
            or 0xD800 <= ord(char) <= 0xDFFF
            for char in value
        )
    )


def _status(payload: tuple[int, Any]) -> dict[str, Any]:
    status, value = payload
    if status != 200 or not isinstance(value, dict):
        raise IssuerError("ISSUER_UNAVAILABLE")
    return value


def _closed(value: dict[str, Any], fields: set[str]) -> None:
    if set(value) != fields:
        raise IssuerError("ISSUER_RESPONSE_INVALID")


class IssuerClient:
    """The four user-key requests over one already-authenticated transport."""

    def __init__(
        self,
        *,
        issuer: str,
        post_json: Callable[[str, Mapping[str, object]], tuple[int, Any]],
    ) -> None:
        if not _text(issuer):
            raise ValueError("issuer must be a non-empty string")
        self.issuer = issuer.rstrip("/")
        self._post_json = post_json

    def _url(self, leaf: str) -> str:
        return f"{self.issuer}/api/auth/mobe/user-key/{leaf}"

    def challenge(self, *, device_uid: str, public_key: str) -> dict[str, str]:
        if not _text(device_uid) or not _text(public_key):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        value = _status(self._post_json(self._url("challenge"), {
            "deviceUid": device_uid,
            "publicKey": public_key,
        }))
        _closed(value, {"challengeId", "challenge", "expiresAt", "keyId"})
        challenge_id = value["challengeId"]
        challenge = value["challenge"]
        key_id = value["keyId"]
        if (not _text(challenge_id, maximum=128) or not _challenge_text(challenge)
                or not _integer(value["expiresAt"])
                or not isinstance(key_id, str) or KEY_ID.fullmatch(key_id) is None):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        return {"challengeId": challenge_id, "challenge": challenge, "keyId": key_id}

    def bind(self, *, challenge_id: str, proof: str) -> dict[str, str]:
        if not _text(challenge_id, maximum=128) or not _text(proof, maximum=1024):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        value = _status(self._post_json(self._url("bind"), {
            "challengeId": challenge_id,
            "proof": proof,
        }))
        _closed(value, {"binding", "expiresAt", "keyId"})
        binding = value["binding"]
        key_id = value["keyId"]
        if (not _text(binding, maximum=TEXT_LIMIT) or not _integer(value["expiresAt"])
                or not isinstance(key_id, str) or KEY_ID.fullmatch(key_id) is None):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        return {"binding": binding, "keyId": key_id}

    def lookup(self, *, subject: str, key_id: str) -> dict[str, str | None]:
        if not _text(subject) or not isinstance(key_id, str) or KEY_ID.fullmatch(key_id) is None:
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        value = _status(self._post_json(self._url("lookup"), {
            "subject": subject,
            "keyId": key_id,
        }))
        _closed(value, {"binding", "revocations"})
        binding = value["binding"]
        revocations = value["revocations"]
        if binding is not None and not _text(binding, maximum=TEXT_LIMIT):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        if not _text(revocations, maximum=TEXT_LIMIT):
            raise IssuerError("ISSUER_RESPONSE_INVALID")
        return {"binding": binding, "revocations": revocations}
