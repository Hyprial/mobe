"""Credential-boundary mailbox HTTP transport, auth, capability, and error-mapping tests."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import stat
import threading

import pytest

from mobe.identity import (
    HttpTransport,
    IdentityCredential,
    IdentityTransactionLock,
    write_identity_credential,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxCapabilityMissing,
    MailboxNotLoggedIn,
    MailboxPrincipalMismatch,
    MailboxUnauthorized,
)
from mobe.identity.interface import (
    MailboxClosed,
    MailboxConflict,
    MailboxCreated,
    MailboxPrincipal,
    MailboxRequestItem,
    MailboxRequestView,
)
from mobe.core.domain.cells.kinds.user.interface import (
    MailboxClosedError,
    MailboxNotFound,
    MailboxRateLimited,
    MailboxUnavailable,
)

from .support import (
    DEVICE_PUBLIC_KEY,
    ORG_ID,
    OTHER_OWNER,
    OTHER_UID,
    OWNER,
    REQUEST_NONCE,
    SECRET_CAPABILITY_PREFIX,
    SECRET_ERROR_BODY_MARKER,
    SECRET_REPLY_CIPHERTEXT,
    UID,
    FakeBetterAuthMailboxServer,
    FakeMailboxWireContract,
    MailboxAnswerGate,
    RedirectTrapServer,
    decode_test_jwt_claims,
    make_mailbox_port,
    seed_bound_home,
)

RACE_WAIT_SECONDS = 30.0


def _assert_no_secrets(
    server: FakeBetterAuthMailboxServer,
    caplog: pytest.LogCaptureFixture,
    *objects: object,
) -> None:
    forbidden = server.secrets()
    for obj in objects:
        texts = [str(obj), repr(obj)]
        if isinstance(obj, BaseException):
            texts.extend([repr(obj.args), str(getattr(obj, "detail", ""))])
        for secret in forbidden:
            for text in texts:
                assert secret not in text
    for secret in forbidden:
        assert secret not in caplog.text


def test_full_mailbox_lifecycle_separates_user_and_authority_planes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert OWNER != UID
    caplog.set_level(logging.DEBUG)
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID)
        port = make_mailbox_port(home, issuer=server.issuer, uid=UID, owner=OWNER, generation=1)

        created = port.create_mailbox(ORG_ID)
        assert created == MailboxCreated(
            mailbox_id="mbx-1",
            issuer=server.issuer,
            created_at_ms=1800000000000,
            expires_at_ms=1900000000000,
        )
        assert SECRET_CAPABILITY_PREFIX not in repr(created)
        assert not hasattr(created, "capability")
        assert port.lookup_mailbox_for_org(ORG_ID) == created

        create_req = next(
            row for row in server.state.received if row["path"] == "/_fake/mailbox/create"
        )
        assert ORG_ID not in create_req["raw_body"]
        assert "authorization" in create_req["headers"]
        assert "x-mailbox-authority-capability" not in create_req["headers"]

        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )
        assert posted.mailbox_id == "mbx-1"
        assert posted.request_id == "req-1"
        assert posted.status == "pending"

        post_req = next(
            row for row in server.state.received if row["path"] == "/_fake/mailbox/requests"
        )
        post_body = json.loads(post_req["raw_body"])
        assert set(post_body) == {"mailboxId", "devicePublicKey", "nonce"}
        assert post_body["devicePublicKey"] == DEVICE_PUBLIC_KEY
        assert post_body["nonce"] == REQUEST_NONCE
        assert "requestJwt" not in post_body

        listed = port.list_requests(created.mailbox_id)
        assert listed.mailbox_id == "mbx-1"
        assert len(listed.items) == 1
        assert listed.items[0].request_id == "req-1"
        claims = decode_test_jwt_claims(listed.items[0].request_jwt)
        assert claims["sub"] == UID
        assert claims["preferred_username"] == OWNER
        assert claims["sub"] != claims["preferred_username"]
        assert claims["devicePublicKey"] == DEVICE_PUBLIC_KEY
        assert claims["nonce"] == REQUEST_NONCE
        assert listed.items[0].request_jwt not in repr(listed)

        list_req = next(
            row
            for row in server.state.received
            if row["path"] == "/_fake/mailbox/authority/list"
        )
        assert "authorization" not in list_req["headers"]
        assert "x-mailbox-authority-capability" in list_req["headers"]

        replied = port.reply_request(
            created.mailbox_id,
            posted.request_id,
            decision="approved",
            reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
        )
        assert replied.mailbox_id == "mbx-1"
        assert replied.request_id == "req-1"
        assert replied.status == "replied"
        assert SECRET_REPLY_CIPHERTEXT not in repr(replied)

        viewed = port.read_request(created.mailbox_id, posted.request_id)
        assert viewed.mailbox_id == "mbx-1"
        assert viewed.request_id == "req-1"
        assert viewed.status == "replied"
        assert viewed.decision == "approved"
        assert viewed.reply_ciphertext == SECRET_REPLY_CIPHERTEXT
        assert viewed.error_code is None
        assert SECRET_REPLY_CIPHERTEXT not in repr(viewed)

        rejected_post = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce="nonce-rejected",
        )
        rejected_reply = port.reply_request(
            created.mailbox_id,
            rejected_post.request_id,
            decision="rejected",
            error_code="ORG_REQUESTS_CLOSED",
            retry_after_ms=5000,
        )
        assert rejected_reply.status == "replied"
        rejected_view = port.read_request(created.mailbox_id, rejected_post.request_id)
        assert rejected_view.decision == "rejected"
        assert rejected_view.error_code == "ORG_REQUESTS_CLOSED"
        assert rejected_view.retry_after_ms == 5000
        assert rejected_view.reply_ciphertext is None

        closed = port.close_mailbox(created.mailbox_id)
        assert closed == MailboxClosed(mailbox_id="mbx-1", closed=True)
        assert port.lookup_mailbox_for_org(ORG_ID) is None
        _assert_no_secrets(
            server,
            caplog,
            created,
            posted,
            listed,
            replied,
            viewed,
            rejected_view,
            closed,
        )


def test_capability_store_uses_hashed_private_files_not_external_ids(
    tmp_path: Path,
) -> None:
    hostile_id = "../../escape/mbx:hostile/id"
    with FakeBetterAuthMailboxServer() as server:
        server.state.override_create_mailbox_id = hostile_id
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)

        created = port.create_mailbox(ORG_ID)
        assert created.mailbox_id == hostile_id

        store_dir = home / "secrets" / "org-mailboxes"
        assert store_dir.is_dir()
        assert stat.S_IMODE(store_dir.stat().st_mode) == 0o700
        files = list(store_dir.iterdir())
        assert len(files) == 1
        assert files[0].parent == store_dir
        assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
        assert "escape" not in files[0].name
        assert "hostile" not in files[0].name
        assert not (home / "escape").exists()

        recovered = port.lookup_mailbox_for_org(ORG_ID)
        assert recovered == created
        listed = port.list_requests(hostile_id)
        assert listed.mailbox_id == hostile_id


def test_redirect_refusal_fires_before_any_second_hop(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with FakeBetterAuthMailboxServer() as server, RedirectTrapServer() as trap:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)

        server.state.redirect_paths = {"/_fake/mailbox/create"}
        server.state.redirect_target = f"{trap.origin}/steal-token"
        with pytest.raises(MailboxUnavailable) as cross_origin:
            port.create_mailbox(ORG_ID)
        assert cross_origin.value.detail == "redirect-refused"
        assert trap.received == []

        server.state.redirect_target = f"{server.issuer}/_fake/mailbox/second-hop"
        with pytest.raises(MailboxUnavailable) as same_origin:
            port.create_mailbox(ORG_ID)
        assert same_origin.value.detail == "redirect-refused"
        assert not any(
            row["path"] == "/_fake/mailbox/second-hop" for row in server.state.received
        )
        _assert_no_secrets(server, caplog, cross_origin.value, same_origin.value)


def test_read_reuses_credential_layer_access_token_without_holding_lock_and_retries_401(
    tmp_path: Path,
) -> None:
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )
        refreshes_after_post = server.state.refresh_counter
        assert refreshes_after_post == 1

        with IdentityTransactionLock.acquire(home):
            view1 = port.read_request(created.mailbox_id, posted.request_id)
            view2 = port.read_request(created.mailbox_id, posted.request_id)
        assert view1.status == "pending"
        assert view2.status == "pending"
        assert server.state.refresh_counter == refreshes_after_post

        server.state.force_once_status["/_fake/mailbox/request-read"] = [
            (401, {"error": SECRET_ERROR_BODY_MARKER})
        ]
        view3 = port.read_request(created.mailbox_id, posted.request_id)
        assert view3.status == "pending"
        assert server.state.refresh_counter == refreshes_after_post + 1


def test_generation_owner_uid_and_jwt_claims_required_without_assuming_literal_equality(
    tmp_path: Path,
) -> None:
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, owner=OWNER, uid=UID, generation=2)
        port = make_mailbox_port(home, issuer=server.issuer, uid=UID, owner=OWNER)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )

        wrong_owner_port = make_mailbox_port(
            home, issuer=server.issuer, uid=UID, owner=OTHER_OWNER
        )
        with pytest.raises(MailboxPrincipalMismatch) as owner_err:
            wrong_owner_port.create_mailbox(ORG_ID)
        assert owner_err.value.detail == "owner-differs"

        stale_gen_port = make_mailbox_port(
            home, issuer=server.issuer, uid=UID, owner=OWNER, generation=1
        )
        with pytest.raises(MailboxPrincipalMismatch) as gen_err:
            stale_gen_port.create_mailbox(ORG_ID)
        assert gen_err.value.detail == "identity-changed"

        write_identity_credential(
            IdentityCredential(
                version=1,
                issuer=server.issuer,
                refresh_token=server.state.active_refresh,
                obtained_at="2026-12-09T00:00:00+00:00",
                identity_generation=3,
            ),
            home / "secrets" / "login.json",
        )
        assert (
            port.read_request(created.mailbox_id, posted.request_id).request_id
            == posted.request_id
        )

        (home / "secrets" / "login.json").unlink()
        with pytest.raises(MailboxNotLoggedIn):
            port.read_request(created.mailbox_id, posted.request_id)

    for label, mutate_state in (
        ("missing-preferred-username", lambda st: setattr(st, "token_preferred_username", None)),
        ("wrong-preferred-username", lambda st: setattr(st, "token_preferred_username", OTHER_OWNER)),
        ("missing-sub", lambda st: setattr(st, "token_sub", None)),
        ("wrong-sub", lambda st: setattr(st, "token_sub", OTHER_UID)),
    ):
        with FakeBetterAuthMailboxServer() as server:
            mutate_state(server.state)
            home = seed_bound_home(tmp_path / label, server.issuer, owner=OWNER, uid=UID)
            port = make_mailbox_port(home, issuer=server.issuer, uid=UID, owner=OWNER)
            with pytest.raises(MailboxPrincipalMismatch) as claim_err:
                port.create_mailbox(ORG_ID)
            assert claim_err.value.detail == "token-claims-invalid", label

    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path / "post-check", server.issuer, generation=5)
        port = make_mailbox_port(home, issuer=server.issuer)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )

        gate = MailboxAnswerGate()
        server.state.answer_gates["/_fake/mailbox/request-read"] = gate
        mutation_errors: list[BaseException] = []

        def mutate_generation() -> None:
            """Change the sign-in generation once the read is in flight.

            #1975: this used to sleep 0.05s against a 0.25s answer delay, so a
            busy machine could answer before the change and the expected
            mismatch never happened.  Now the server reports the request and
            holds its answer until this change has been written, so the order
            is certain however slow either side is.  The answer is released in
            the ``finally`` here and again in the caller's, and the caller
            joins this thread.
            """

            try:
                assert gate.received.wait(RACE_WAIT_SECONDS), (
                    "the read request never reached the fake mailbox server"
                )
                write_identity_credential(
                    IdentityCredential(
                        version=1,
                        issuer=server.issuer,
                        refresh_token=server.state.active_refresh,
                        obtained_at="2026-12-09T00:00:00+00:00",
                        identity_generation=6,
                    ),
                    home / "secrets" / "login.json",
                )
            except BaseException as error:
                mutation_errors.append(error)
            finally:
                gate.answer.set()

        mutator = threading.Thread(target=mutate_generation, daemon=True)
        mutator.start()
        try:
            with pytest.raises(MailboxPrincipalMismatch) as changed:
                port.read_request(
                    created.mailbox_id, posted.request_id, timeout=RACE_WAIT_SECONDS
                )
        finally:
            gate.answer.set()
            mutator.join(timeout=RACE_WAIT_SECONDS)
        assert not mutator.is_alive(), "the generation mutator did not finish"
        assert not mutation_errors, mutation_errors
        assert changed.value.detail == "identity-changed"


def test_associated_request_mismatch_and_issuer_binding_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )

        server.state.override_read_request_id = "req-other-user"
        with pytest.raises(MailboxUnavailable) as req_mismatch:
            port.read_request(created.mailbox_id, posted.request_id)
        assert req_mismatch.value.detail == "request-mismatch"
        server.state.override_read_request_id = None

        server.state.override_read_mailbox_id = "mbx-other"
        with pytest.raises(MailboxUnavailable) as box_mismatch:
            port.read_request(created.mailbox_id, posted.request_id)
        assert box_mismatch.value.detail == "mailbox-mismatch"
        server.state.override_read_mailbox_id = None

        wrong_issuer_port = make_mailbox_port(home, issuer="https://other-issuer.example")
        with pytest.raises(MailboxPrincipalMismatch) as issuer_err:
            wrong_issuer_port.create_mailbox(ORG_ID)
        assert issuer_err.value.detail == "issuer-differs"

        wrong_uid_port = make_mailbox_port(home, issuer=server.issuer, uid=OTHER_UID)
        with pytest.raises(MailboxPrincipalMismatch) as uid_err:
            wrong_uid_port.create_mailbox(ORG_ID)
        assert uid_err.value.detail == "home-binding-differs"
        _assert_no_secrets(
            server,
            caplog,
            req_mismatch.value,
            box_mismatch.value,
            issuer_err.value,
            uid_err.value,
        )


def test_http_error_mapping_bounded_wait_and_secret_hygiene(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)
        created = port.create_mailbox(ORG_ID)
        posted = port.post_request(
            created.mailbox_id,
            device_public_key=DEVICE_PUBLIC_KEY,
            nonce=REQUEST_NONCE,
        )

        with pytest.raises(MailboxCapabilityMissing):
            port.list_requests("mbx-unknown")

        server.state.force_once_status["/_fake/mailbox/requests"] = [
            (429, {"retryAfterMs": 4500, "error": SECRET_ERROR_BODY_MARKER})
        ]
        with pytest.raises(MailboxRateLimited) as limited:
            port.post_request(
                created.mailbox_id,
                device_public_key=DEVICE_PUBLIC_KEY,
                nonce="nonce-rate-limited",
            )
        assert limited.value.retry_after_ms == 4500

        server.state.force_once_status["/_fake/mailbox/request-read"] = [
            (403, {"error": SECRET_ERROR_BODY_MARKER})
        ]
        with pytest.raises(MailboxUnauthorized) as forbidden:
            port.read_request(created.mailbox_id, posted.request_id)

        with pytest.raises(MailboxNotFound) as missing:
            port.read_request(created.mailbox_id, "req-missing")

        port.reply_request(
            created.mailbox_id,
            posted.request_id,
            decision="approved",
            reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
        )
        with pytest.raises(MailboxConflict) as dup_reply:
            port.reply_request(
                created.mailbox_id,
                posted.request_id,
                decision="approved",
                reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
            )

        port.close_mailbox(created.mailbox_id, forget_capability=False)
        with pytest.raises(MailboxClosedError) as closed_err:
            port.post_request(
                created.mailbox_id,
                device_public_key=DEVICE_PUBLIC_KEY,
                nonce="nonce-closed",
            )

        server.state.delay_seconds["/_fake/mailbox/authority/list"] = 0.4
        with pytest.raises(MailboxUnavailable) as timed_out:
            port.list_requests(created.mailbox_id, timeout=0.05)

        _assert_no_secrets(
            server,
            caplog,
            limited.value,
            forbidden.value,
            missing.value,
            dup_reply.value,
            closed_err.value,
            timed_out.value,
        )


def test_unconfigured_wire_contract_refuses_without_guessing_routes(tmp_path: Path) -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox import (
        UnconfiguredMailboxWireContract,
    )
    from mobe.identity import IdentityCredentialService

    home = seed_bound_home(tmp_path, "https://issuer.example")
    port = IdentityCredentialService().create_org_request_mailbox(
        home,
        resolve_principal=lambda: MailboxPrincipal(
            issuer="https://issuer.example", uid=UID, owner=OWNER
        ),
        transport=HttpTransport(),
        wire_contract=UnconfiguredMailboxWireContract(),
    )
    with pytest.raises(MailboxUnavailable) as unconfigured:
        port.create_mailbox(ORG_ID)
    assert unconfigured.value.detail == "wire-contract-unconfigured"


def test_explicit_allowlist_dtos_and_post_reply_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        MailboxRequestItem(mailbox_id="mbx-1", request_id="req-1", status="pending", request_jwt="")
    with pytest.raises(ValueError):
        MailboxRequestView(
            mailbox_id="mbx-1", request_id="req-1", status="replied", decision="maybe"
        )
    item = MailboxRequestItem(
        mailbox_id="mbx-1",
        request_id="req-1",
        status="pending",
        request_jwt="header.payload.sig-secret",
    )
    assert "sig-secret" not in repr(item)
    view = MailboxRequestView(
        mailbox_id="mbx-1",
        request_id="req-1",
        status="replied",
        decision="approved",
        reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
    )
    assert SECRET_REPLY_CIPHERTEXT not in repr(view)

    with FakeBetterAuthMailboxServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_mailbox_port(home, issuer=server.issuer)
        with pytest.raises(ValueError):
            port.post_request("mbx-1", device_public_key="", nonce=REQUEST_NONCE)
        with pytest.raises(ValueError):
            port.post_request("mbx-1", device_public_key=DEVICE_PUBLIC_KEY, nonce="")
        with pytest.raises(ValueError):
            port.reply_request("mbx-1", "req-1", decision="approved")
        with pytest.raises(ValueError):
            port.reply_request(
                "mbx-1",
                "req-1",
                decision="approved",
                reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
                error_code="ERR",
            )
        with pytest.raises(ValueError):
            port.reply_request("mbx-1", "req-1", decision="rejected")
        with pytest.raises(ValueError):
            port.reply_request(
                "mbx-1",
                "req-1",
                decision="rejected",
                error_code="ERR",
                reply_ciphertext=SECRET_REPLY_CIPHERTEXT,
            )
        with pytest.raises(ValueError):
            port.reply_request("mbx-1", "req-1", decision="unknown", error_code="ERR")
    assert not hasattr(FakeMailboxWireContract(), "invite")
