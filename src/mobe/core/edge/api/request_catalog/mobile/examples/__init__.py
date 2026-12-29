"""Synthetic contract examples for the local owner ``mobile.pair.*`` methods (#1478).

The values are placeholders that satisfy the declared patterns; none is a real Tailcat address,
node key or secret. The first ``mobile.pair.status`` success shows a phone waiting for the owner
to allow it next to one paired phone, which is what the GUI pairing dialog needs to render.
"""

from __future__ import annotations

from mobe.kernel import MethodExample, MethodExampleError, MethodExampleSet, ipc_errors

from ..codec import encode_intro_code, encode_pairing_code, encode_pairing_link

_HOST = "h.g6emb5da7ocvmy7ms74nhhexwz"
_ADDRESS = "tcEXAMPLEADDRESS"
_SERVER = "nodekey:" + "0" * 63 + "1"
_PHONE = "nodekey:" + "a" * 64
_OTHER_PHONE = "nodekey:" + "b" * 64
_SECRET = "EXAMPLE" + "x" * 36
_EXPIRES = 1_794_412_800_000
_PORT = 7449
_PAIRING_ID = "1" * 32

_CREATED = {
    "pairingId": _PAIRING_ID,
    "targetHost": _HOST,
    "expiresAtMs": _EXPIRES,
    "generation": 2,
    "pairingCode": encode_pairing_code(target_host=_HOST, secret=_SECRET, expires_at_ms=_EXPIRES),
    "shortCode": "48213057",
    "introCode": encode_intro_code(target_host=_HOST, address=_ADDRESS, server_public=_SERVER, port=_PORT),
    "pairingLink": encode_pairing_link(
        target_host=_HOST, address=_ADDRESS, server_public=_SERVER, port=_PORT,
        secret=_SECRET, expires_at_ms=_EXPIRES,
    ),
}
_BINDING = {
    "bindingId": "mb_example_1", "clientPublic": _OTHER_PHONE, "installationName": "iPhone 15",
    "status": "ACTIVE", "createdAtMs": _EXPIRES - 86_400_000, "revokedAtMs": None,
}
_PENDING = {
    "pairingId": _PAIRING_ID,
    "status": "PENDING_CONFIRM", "targetHost": _HOST, "expiresAtMs": _EXPIRES,
    "clientPublic": _PHONE, "installationName": "Pixel 8", "requestId": _PHONE[8:16],
}
_REASON = {"reason": "pending pairing expired"}


def _unexpected(method: str) -> MethodExample:
    return MethodExample(
        "unexpected-param", "invalid-params", f"Reject unexpected parameters on {method}.", {"extra": True},
        error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, f"{method} params do not match the declared schema at <root>"),
    )


EXAMPLES = (
    MethodExampleSet(
        "mobile.pair.create",
        cases=(
            MethodExample("created", "success", "Start a pairing session and return its QR link and short code.", {}, result=_CREATED),
            _unexpected("mobile.pair.create"),
            MethodExample(
                "forwarding-unavailable", "domain-error", "Refuse while the forwarding sidecar is not ready.", {},
                error=MethodExampleError("FORWARDING_UNAVAILABLE", "forwarding sidecar is not ready"),
            ),
        ),
        empty_not_applicable="Creating a pairing session always returns a new session.",
    ),
    MethodExampleSet(
        "mobile.pair.status",
        cases=(
            MethodExample(
                "phone-waiting", "success", "A phone waits for the owner to allow it; one phone is already paired.", {},
                result={"targetHost": _HOST, "generation": 2, "pending": _PENDING, "bindings": [_BINDING]},
            ),
            MethodExample(
                "no-phones", "empty", "No pairing session and no paired phones.", {},
                result={"targetHost": _HOST, "generation": 0, "pending": None, "bindings": []},
                reason="A home that never paired a phone has no session and no bindings.",
            ),
            _unexpected("mobile.pair.status"),
            MethodExample(
                "restoring", "domain-error", "Refuse while the daemon restores.", {},
                error=MethodExampleError(ipc_errors.DAEMON_RESTORING, "daemon restore is in progress"),
            ),
        ),
    ),
    MethodExampleSet(
        "mobile.pair.confirm",
        cases=(
            MethodExample(
                "allowed", "success", "Allow this pairing request.", {"clientPublic": _PHONE, "pairingId": _PAIRING_ID},
                result={"status": "confirmed", "targetHost": _HOST, "clientPublic": _PHONE, "installationName": "Pixel 8", "expiresAtMs": _EXPIRES, "generation": 3},
            ),
            _unexpected("mobile.pair.confirm"),
            MethodExample(
                "allowed-by-request-id", "success", "Allow the pending phone by the short id that status lists.", {"requestId": _PHONE[8:16]},
                result={"status": "confirmed", "targetHost": _HOST, "clientPublic": _PHONE, "installationName": "Pixel 8", "expiresAtMs": _EXPIRES, "generation": 3},
            ),
            MethodExample(
                "expired", "domain-error", "The pending request expired before the owner allowed it.", {"clientPublic": _PHONE},
                error=MethodExampleError(ipc_errors.PREVIEW_EXPIRED, "pending pairing expired", _REASON),
            ),
        ),
        empty_not_applicable="Confirming always names one pending phone.",
    ),
    MethodExampleSet(
        "mobile.pair.reject",
        cases=(
            MethodExample(
                "rejected", "success", "Reject this pairing request without revoking existing bindings.",
                {"clientPublic": _PHONE, "pairingId": _PAIRING_ID}, result={"rejected": True, "pairingId": _PAIRING_ID},
            ),
            _unexpected("mobile.pair.reject"),
            MethodExample(
                "expired", "domain-error", "The pairing request is no longer active.",
                {"clientPublic": _PHONE, "pairingId": _PAIRING_ID},
                error=MethodExampleError(ipc_errors.PREVIEW_EXPIRED, "no pending pairing", {"reason": "pairing-expired"}),
            ),
        ),
        empty_not_applicable="Rejection always names one pending request.",
    ),
    MethodExampleSet(
        "mobile.pair.revoke",
        cases=(
            MethodExample(
                "revoked", "success", "Revoke one paired phone.", {"bindingId": "mb_example_1"},
                result={"revoked": True, "bindingId": "mb_example_1", "clientPublic": _OTHER_PHONE, "generation": 4},
            ),
            _unexpected("mobile.pair.revoke"),
            MethodExample(
                "unknown-phone", "domain-error", "No binding matches the given phone.", {"bindingId": "mb_missing"},
                error=MethodExampleError(ipc_errors.TARGET_NOT_FOUND, "mobile binding not found", {"reason": "binding not found"}),
            ),
        ),
        empty_not_applicable="Revoking always names one binding.",
    ),
)
