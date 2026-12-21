"""Check the installed mailbox operations from the daemon composition root."""

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.domain.cells.kinds.org.interface import RequestMailboxPorts


def test_daemon_installs_authority_mailbox_ports(tmp_path, own_daemon_application):
    app = own_daemon_application(DaemonApplication(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock",
        mobe_home=tmp_path / "home", node_id="node-test", owner="test-owner",
        **daemon_dependencies(),
    ))
    ports = app._request_mailbox_ports
    assert isinstance(ports, RequestMailboxPorts)
    assert callable(ports.mailbox.list_requests)
    assert callable(ports.issuer.issue_and_encrypt)
    assert callable(ports.verifier.verify_request)
    assert callable(ports.precheck.precheck_admission)


def test_only_definite_create_failures_are_translated_at_the_authority_port(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import pytest

    from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
    from mobe.core.domain.cells.kinds.org.interface import MailboxCapacityReached, MailboxCreationThrottled
    from mobe.core.domain.cells.kinds.user.interface import MailboxConflict, MailboxRateLimited

    mailbox = Mock()
    ports = OrgRequestAdmission(SimpleNamespace(mobe_home=tmp_path), lambda *_: mailbox, None).authority_ports
    mailbox.create_mailbox.side_effect = MailboxConflict(status_code=409, remote_error="mailbox_limit_reached")
    with pytest.raises(MailboxCapacityReached):
        ports.mailbox.create_mailbox("invite:space", timeout=2)
    mailbox.create_mailbox.assert_called_once_with("invite:space", timeout=2)
    for milliseconds, expected in ((None, 5000), (0, 5000), (2001, 2001)):
        mailbox.create_mailbox.side_effect = MailboxRateLimited(retry_after_ms=milliseconds)
        with pytest.raises(MailboxCreationThrottled) as limited:
            ports.mailbox.create_mailbox("space")
        mailbox.create_mailbox.assert_called_with("space")
        assert limited.value.retry_after_ms == expected
    for status, code in ((409, "request_not_pending"), (400, "mailbox_limit_reached"), (409, None)):
        error = MailboxConflict(status_code=status, remote_error=code)
        mailbox.create_mailbox.side_effect = error
        with pytest.raises(MailboxConflict) as other:
            ports.mailbox.create_mailbox("space")
        assert other.value is error
    assert mailbox.create_mailbox.call_count == 7
    mailbox.close_mailbox.assert_not_called()


def test_authority_refuses_unrepresentable_owner_before_membership_access():
    from mobe.core.app.application.netendpoints.org_admission import precheck_org_member_admission

    for owner in ("historical:name", " leading", "trailing "):
        assert precheck_org_member_admission(
            None, owner=owner, verified_sub="stable-uid", space_id="space", tailnet_id="tailnet",
        ) == "ORG_REQUEST_OWNER_UNSUPPORTED"


def test_registered_request_polls_the_credential_mailbox(tmp_path, own_daemon_application, monkeypatch):
    import ssl
    import time
    from types import SimpleNamespace

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    import pytest

    from mobe.core.domain.cells.kinds.org.interface import OrgAddressV2, encode_address_v2
    from mobe.core.domain.cells.kinds.org.network.request.invitations import AccountInvitation, register_invitation
    from mobe.core.domain.cells.kinds.org.network.request.invitations.ledger import resolve_proof
    from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
    from mobe.kernel import DaemonRequestError
    from tests.daemon.identity.org_request_mailbox import test_betterauth_wire_and_jwks as wire
    from tests.daemon.identity.org_request_mailbox.support import seed_bound_home
    from tests.identity.devices.binding.support import make_ca, issue_leaf

    ca = make_ca()
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = issue_leaf(ca, tls_key.public_key(), common_name="localhost", ip_addresses=("127.0.0.1",))
    cert_path, key_path, root = (tmp_path / name for name in ("cert.pem", "key.pem", "ca.pem"))
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(tls_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
    root.write_bytes(ca.pem)
    monkeypatch.setenv("SSL_CERT_FILE", str(root))
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    server = wire.BetterAuthV1StubServer()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server._server.socket = context.wrap_socket(server._server.socket, server_side=True)
    server.issuer = server.issuer.replace("http://", "https://", 1)
    uid = "00000000-0000-4000-8000-000000000001"
    monkeypatch.setattr(wire, "UID", uid)
    with server:
        home = seed_bound_home(tmp_path, server.issuer, uid=uid)
        app = own_daemon_application(DaemonApplication(
            state_dir=home / "state", socket_path=home / "daemon.sock", mobe_home=home,
            node_id="node-test", **daemon_dependencies(),
        ))
        mailbox = app._request_mailbox_ports.mailbox.create_mailbox("group-test")
        pin = "nodekey:" + "11" * 32
        address = encode_address_v2(OrgAddressV2("12345678-1234-4234-8234-123456789abc", server.issuer, mailbox.mailbox_id, pin))
        monkeypatch.setattr(app, "_forwarding_supervisor", SimpleNamespace(
            derive_client_key=lambda *_args, **_kwargs: wire.V1_NODEKEY, mailbox_open=None,
        ))
        for _ in range(2):
            with pytest.raises(DaemonRequestError) as caught:
                METHOD_REGISTRY.invoke(app, "org.request", {"address": address})
            assert caught.value.code == "REQUEST_PENDING"
            assert caught.value.data["requestId"] in server.requests
        posts = [row for row in server.received if row["path"] == f"{wire.V1_BASE}/request"]
        reads = [row for row in server.received if row["path"].startswith(f"{wire.V1_BASE}/request/")]
        assert len(posts) == len(reads) == 1

        private = app._request_mailbox_ports.mailbox.create_mailbox("invite:group-test")
        ticket = AccountInvitation.create(
            OrgAddressV2("12345678-1234-4234-8234-123456789abc", server.issuer, private.mailbox_id, pin),
            int(time.time() * 1000) + 60_000,
        )
        with pytest.raises(DaemonRequestError) as invalid:
            METHOD_REGISTRY.invoke(app, "org.join", {"link": "v4.truncated"})
        assert invalid.value.code == "INVITE_INVALID"
        with pytest.raises(DaemonRequestError) as pending:
            METHOD_REGISTRY.invoke(app, "org.join", {"link": ticket.link})
        assert pending.value.code == "REQUEST_PENDING"
        assert pending.value.data["requestId"] in server.requests
        assert pending.value.data["retryAfterMs"] > 0
        assert len([row for row in server.received if row["path"] == f"{wire.V1_BASE}/request"]) == 2

        ports = app._request_mailbox_ports
        item, = ports.mailbox.list_requests(private.mailbox_id).items
        now_ms = int(time.time() * 1000)
        verified = ports.verifier.verify_request(
            item, expected_issuer=server.issuer, expected_mailbox_id=private.mailbox_id, now_ms=now_ms,
        )
        assert verified.request_id == pending.value.data["requestId"]
        assert (verified.sub, verified.preferred_username, verified.device_public_key) == (uid, wire.OWNER, wire.V1_NODEKEY)
        assert verified.nonce == ticket.nonce(uid, wire.OWNER, wire.V1_NODEKEY)
        authority = tmp_path / "authority"
        space = ticket.address.org_id
        with mailbox_space_lock(authority, space):
            register_invitation(authority, ticket, tailnet_id=space, now_ms=now_ms)
            assert resolve_proof(
                authority, space, space, verified, now_ms=now_ms, reserve=True,
            ) == ticket.expires_at_ms
