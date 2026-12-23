"""Contract v1.1 regression tests for BetterAuth wire boundaries and JWKS verifier."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from mobe.core.app.daemon_wiring import (
    org_request_mailbox_factory,
    org_request_verifier_factory,
)
from mobe.core.app.identity.jwks import (
    MailboxRequestInvalid,
    MailboxVerifierUnavailable,
)
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import (
    BetterAuthMailboxWireContract,
)
from mobe.identity.interface import (
    MailboxPrincipal,
    MailboxRequestItem,
)
from mobe.core.domain.cells.kinds.user.interface import MailboxUnavailable

from .support import ORG_ID, OWNER, UID, seed_bound_home
from .test_betterauth_wire_and_jwks import (
    V1_BASE,
    V1_NODEKEY,
    V1_NONCE,
    V1_WIRE_DEVICE_KEY,
    BetterAuthV1StubServer,
    _b64url,
    _sign_rs256_jwt,
)


def test_user_401_after_refresh_requires_login_and_proof_signing_failure_is_retryable(tmp_path):
    from mobe.core.domain.cells.kinds.user.interface import MailboxNotLoggedIn

    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = org_request_mailbox_factory(home, lambda: MailboxPrincipal(server.issuer, UID, OWNER, 1))
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE)
        list_path = f"{V1_BASE}/mailbox/requests"
        server.force_once[list_path] = [(500, {"error": "internal_error"}, {})]
        with pytest.raises(MailboxUnavailable) as unavailable:
            port.list_requests(created.mailbox_id)
        assert unavailable.value.detail == "server-error"
        assert server.requests[posted.request_id]["status"] == "pending"
        listed, = port.list_requests(created.mailbox_id).items
        assert listed.request_id == posted.request_id and listed.request_jwt

        read_path = f"{V1_BASE}/request/{posted.request_id}"
        server.force_once[read_path] = [(401, {"error": "invalid_token"}, {})] * 2
        before = server.refresh_counter
        with pytest.raises(MailboxNotLoggedIn) as expired:
            port.read_request(created.mailbox_id, posted.request_id)
        assert expired.value.remote_error == "invalid_token"
        assert server.refresh_counter == before + 1
        assert sum(call["path"] == read_path for call in server.received) == 2


def _canonical_ct_of_len(chars: int) -> str:
    raw_len = (chars * 3) // 4
    encoded = _b64url(b"\x5a" * raw_len)
    assert len(encoded) == chars
    return encoded


def test_v1_1_completed_status_32768_ciphertext_pending_idempotency_and_lowercase_reason(
    tmp_path: Path,
) -> None:
    max_ct = _canonical_ct_of_len(32768)
    over_ct = _canonical_ct_of_len(32772)
    short_ct = _canonical_ct_of_len(12)
    non_canonical_ct = "uR2yXzAbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home,
            lambda: MailboxPrincipal(issuer=server.issuer, uid=UID, owner=OWNER, generation=1),
        )
        created = port.create_mailbox(ORG_ID)

        first = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        for bad_ct in (over_ct, short_ct, non_canonical_ct):
            with pytest.raises(ValueError):
                port.reply_request(
                    created.mailbox_id,
                    first.request_id,
                    decision="approve",
                    reply_ciphertext=bad_ct,
                )

        approved = port.reply_request(
            created.mailbox_id,
            first.request_id,
            decision="approve",
            reply_ciphertext=max_ct,
        )
        assert approved.status == "replied"

        reposted_live = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert reposted_live.request_id == first.request_id
        assert reposted_live.status == "replied"

        replied_view = port.read_request(created.mailbox_id, reposted_live.request_id)
        assert replied_view.status == "replied"
        assert replied_view.decision == "approved"
        assert replied_view.reply_ciphertext == max_ct

        server.requests[first.request_id]["status"] = "completed"
        server.requests[first.request_id]["replyCiphertext"] = None
        completed_view = port.read_request(created.mailbox_id, first.request_id)
        assert completed_view.status == "completed"
        assert completed_view.decision is None
        assert completed_view.reply_ciphertext is None
        assert completed_view.reason is None

        server.force_once[f"{V1_BASE}/request/{first.request_id}"] = [
            (
                200,
                {
                    "requestId": first.request_id,
                    "mailboxId": created.mailbox_id,
                    "status": "consumed",
                    "createdAt": server.now_sec * 1000,
                    "expiresAt": (server.now_sec + 86_400) * 1000,
                    "repliedAt": server.now_sec * 1000,
                    "replyCiphertext": None,
                    "reason": None,
                },
                {},
            )
        ]
        with pytest.raises(MailboxUnavailable) as legacy_status:
            port.read_request(created.mailbox_id, first.request_id)
        assert legacy_status.value.detail == "response-invalid"

        second = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert second.request_id != first.request_id
        assert second.status == "pending"

        port.reply_request(
            created.mailbox_id,
            second.request_id,
            decision="refuse",
            reason="org_action_not_authorized",
        )
        refused_view = port.read_request(created.mailbox_id, second.request_id)
        assert refused_view.status == "refused"
        assert refused_view.decision == "rejected"
        assert refused_view.reason == "org_action_not_authorized"
        assert refused_view.error_code == "org_action_not_authorized"

        third = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert third.request_id not in (first.request_id, second.request_id)
        assert third.status == "pending"

        repeated_pending = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )
        assert repeated_pending.request_id == third.request_id
        assert repeated_pending.status == "pending"

        port.close_mailbox(created.mailbox_id, forget_capability=False)
        with pytest.raises(MailboxUnavailable):
            BetterAuthMailboxWireContract().parse_post_request(
                created.mailbox_id,
                201,
                {
                    "requestId": first.request_id,
                    "mailboxId": created.mailbox_id,
                    "status": "replied",
                    "createdAt": server.now_sec * 1000,
                    "expiresAt": (server.now_sec + 86_400) * 1000,
                },
            )
        with pytest.raises(MailboxUnavailable):
            BetterAuthMailboxWireContract().parse_post_request(
                created.mailbox_id,
                200,
                {
                    "requestId": first.request_id,
                    "mailboxId": created.mailbox_id,
                    "status": "completed",
                    "createdAt": server.now_sec * 1000,
                    "expiresAt": (server.now_sec + 86_400) * 1000,
                },
            )
        with pytest.raises(Exception) as closed_reply:
            port.reply_request(
                created.mailbox_id,
                third.request_id,
                decision="approve",
                reply_ciphertext=max_ct,
            )
        assert getattr(closed_reply.value, "remote_error", None) == "mailbox_closed"
        assert getattr(closed_reply.value, "status_code", None) == 410


def test_v1_1_wire_id_nonce_key_boundaries_outbound_and_inbound() -> None:
    wire = BetterAuthMailboxWireContract()
    good_id = "q8Xkz2V0dG5vY0FJc2xQbw"

    for bad_id in ("short-id", "a" * 21, "a" * 23, "q8Xkz2V0dG5vY0FJc2xQb="):
        with pytest.raises(ValueError):
            wire.build_post_request(bad_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE)
        with pytest.raises(ValueError):
            wire.build_read_request(good_id, bad_id)

    for bad_nonce in (
        _b64url(b"\x01" * 15),
        _b64url(b"\x01" * 17),
        "6C4x3t3oY0VprR2oFc1nAh",
        "6C4x3t3oY0VprR2oFc1nAg==",
    ):
        with pytest.raises(ValueError):
            wire.build_post_request(
                good_id, device_public_key=V1_NODEKEY, nonce=bad_nonce
            )

    for bad_key in (
        V1_WIRE_DEVICE_KEY,
        "nodekey:" + "a" * 63,
        "nodekey:" + "A" * 64,
        "nodekey:" + "a" * 66,
    ):
        with pytest.raises(ValueError):
            wire.build_post_request(
                good_id, device_public_key=bad_key, nonce=V1_NONCE
            )

    with pytest.raises(MailboxUnavailable):
        wire.parse_list_requests(
            good_id,
            200,
            {
                "mailboxId": good_id,
                "requests": [
                    {
                        "requestId": "too-short-id",
                        "uid": UID,
                        "devicePublicKey": V1_WIRE_DEVICE_KEY,
                        "nonce": V1_NONCE,
                        "status": "pending",
                        "createdAt": 1765290000000,
                        "expiresAt": 1765376400000,
                        "repliedAt": None,
                        "proof": "a.b.c",
                    }
                ],
            },
        )
    with pytest.raises(MailboxUnavailable):
        wire.parse_list_requests(
            good_id,
            200,
            {
                "mailboxId": good_id,
                "requests": [
                    {
                        "requestId": good_id,
                        "uid": UID,
                        "devicePublicKey": _b64url(b"\x01" * 33),
                        "nonce": V1_NONCE,
                        "status": "pending",
                        "createdAt": 1765290000000,
                        "expiresAt": 1765376400000,
                        "repliedAt": None,
                        "proof": "a.b.c",
                    }
                ],
            },
        )
    with pytest.raises(MailboxUnavailable):
        wire.parse_list_requests(
            good_id,
            200,
            {
                "mailboxId": good_id,
                "requests": [
                    {
                        "requestId": good_id,
                        "uid": UID,
                        "devicePublicKey": V1_WIRE_DEVICE_KEY,
                        "nonce": _b64url(b"\x01" * 15),
                        "status": "pending",
                        "createdAt": 1765290000000,
                        "expiresAt": 1765376400000,
                        "repliedAt": None,
                        "proof": "a.b.c",
                    }
                ],
            },
        )


def test_v1_1_jwks_opaque_preferred_username_mandatory_item_fields_and_5m_ttl_cap(
    tmp_path: Path,
) -> None:
    opaque_name = "Alice Smith:ops-v2@example.com"
    with BetterAuthV1StubServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = org_request_mailbox_factory(
            home,
            lambda: MailboxPrincipal(issuer=server.issuer, uid=UID, owner=OWNER),
        )
        verifier = org_request_verifier_factory(home=home)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id, device_public_key=V1_NODEKEY, nonce=V1_NONCE
        )

        server.override_proof_username = opaque_name
        opaque_item = port.list_requests(created.mailbox_id).items[0]
        verified = verifier.verify_request(
            opaque_item,
            expected_issuer=server.issuer,
            expected_mailbox_id=created.mailbox_id,
            now_ms=server.now_sec * 1000,
        )
        assert verified.preferred_username == opaque_name
        assert verified.device_public_key == V1_NODEKEY
        server.override_proof_username = None

        live_item = port.list_requests(created.mailbox_id).items[0]
        for field_name, bad_item in (
            (
                "missing-uid",
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=live_item.request_jwt,
                    uid=None,
                    device_public_key=V1_WIRE_DEVICE_KEY,
                    nonce=V1_NONCE,
                    expires_at_ms=live_item.expires_at_ms,
                ),
            ),
            (
                "missing-device-key",
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=live_item.request_jwt,
                    uid=UID,
                    device_public_key=None,
                    nonce=V1_NONCE,
                    expires_at_ms=live_item.expires_at_ms,
                ),
            ),
            (
                "missing-nonce",
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=live_item.request_jwt,
                    uid=UID,
                    device_public_key=V1_WIRE_DEVICE_KEY,
                    nonce=None,
                    expires_at_ms=live_item.expires_at_ms,
                ),
            ),
        ):
            with pytest.raises(MailboxRequestInvalid) as missing_err:
                verifier.verify_request(
                    bad_item,
                    expected_issuer=server.issuer,
                    expected_mailbox_id=created.mailbox_id,
                    now_ms=server.now_sec * 1000,
                )
            assert missing_err.value.code == "INVALID_REQUEST", field_name

        overlong_proof = _sign_rs256_jwt(
            server.active_key,
            {"alg": "RS256", "typ": "mobe-org-request-proof+jwt", "kid": server.active_kid},
            {
                "iss": server.issuer,
                "aud": "mobe-org-request-authority",
                "sub": UID,
                "preferred_username": OWNER,
                "requestId": posted.request_id,
                "mailboxId": created.mailbox_id,
                "devicePublicKey": V1_WIRE_DEVICE_KEY,
                "nonce": V1_NONCE,
                "jti": "jti-ttl-too-long",
                "iat": server.now_sec,
                "exp": server.now_sec + 301,
            },
        )
        with pytest.raises(MailboxRequestInvalid) as ttl_err:
            verifier.verify_request(
                MailboxRequestItem(
                    mailbox_id=created.mailbox_id,
                    request_id=posted.request_id,
                    status="pending",
                    request_jwt=overlong_proof,
                    uid=UID,
                    device_public_key=V1_WIRE_DEVICE_KEY,
                    nonce=V1_NONCE,
                    expires_at_ms=live_item.expires_at_ms,
                ),
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=server.now_sec * 1000,
            )
        assert ttl_err.value.code == "INVALID_REQUEST"
        assert ttl_err.value.label == "proof-ttl-exceeded"

        with pytest.raises(MailboxVerifierUnavailable) as proof_exp:
            verifier.verify_request(
                live_item,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=(server.now_sec + 300) * 1000,
            )
        assert proof_exp.value.label == "proof-expired"

        with pytest.raises(MailboxRequestInvalid) as req_exp:
            verifier.verify_request(
                live_item,
                expected_issuer=server.issuer,
                expected_mailbox_id=created.mailbox_id,
                now_ms=(server.now_sec + 86_400) * 1000,
            )
        assert req_exp.value.code == "REQUEST_EXPIRED"
        assert base64.urlsafe_b64decode(V1_NONCE + "==")
