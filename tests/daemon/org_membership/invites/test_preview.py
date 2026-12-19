"""Exercise the checked invitation wire and local preview binding."""
from __future__ import annotations

import pytest

from mobe.core.edge.services.forwarding import policy
from mobe.core.edge.services.forwarding.membership import wire
from mobe.core.edge.services.tailnet.lifecycle.service import _page


def test_preview_commands_have_separate_budgets():
    for op in ("invite-preview-v1", "invite-confirm-v1", "invite-project-v1", "invite-invalidate-v1"):
        assert op in wire.OPERATIONS
        assert op in policy.MEMBERSHIP_BUDGETS[op].legs


def test_decision_preserves_checked_binding():
    row = dict(tailnetId="root", spaceId="root", generation="issue", inviteId="one",
               state="redeemed", owner="member", deviceId="device", peer="peer",
               masterPublic="master", serverPublic="server", revision=1, active=True,
               confirmedV1=dict(revision=1, inviteDigest="a"*64, aclSpaceId="acl", expiresAtMs=12))
    assert _page({"decisions": [row], "next": ""}, "root", "") == ([row], "")
    for change in ({"active": 1}, {"revision": True}, {"confirmedV1": {}}, {"revision": 2}):
        with pytest.raises(ValueError):
            _page({"decisions": [{**row, **change}], "next": ""}, "root", "")

def test_pending_authority_projection_blocks_stale_consumption(tmp_path):
    from mobe.core.domain.cells.kinds.org.network.preview import invalidate, publish, read

    calls = []

    class Port:
        def project_invitation(self, params, *, invalidate):
            calls.append((params["expectedRevision"], invalidate))
            if len(calls) == 2:
                raise TimeoutError
            return {"revision": params["expectedRevision"] + 1, "active": not invalidate}

        def invitation_decisions(self, network, after):
            return [{**key, "state": "issued", "active": len(calls) == 1,
                     "revision": 1 if len(calls) == 1 else 2}], ""

    port = Port()
    key = dict(tailnetId="root", spaceId="root", generation="issue", inviteId="one")
    publish(tmp_path, port, key, dict(name="Studio", inviteDigest="a"*64, aclSpaceId="acl"),
            authority=["device"], expires_at=123)
    assert read(tmp_path, "root")["issue"]["phase"] == "active"
    with pytest.raises(TimeoutError):
        invalidate(tmp_path, port, "root")
    assert read(tmp_path, "root")["issue"]["phase"] == "closing"
    invalidate(tmp_path, port, "root")
    assert calls == [(0, False), (1, True), (1, True)]
    assert read(tmp_path, "root")["issue"]["phase"] == "closed"

@pytest.mark.parametrize("expiry_at", [1, 2])
def test_recheck_each_membership_write(monkeypatch, tmp_path, expiry_at):
    from mobe.core.app.application.netendpoints import org_admission as admission

    calls = []
    checks = []

    def guard():
        checks.append(1)
        return len(checks) < expiry_at

    def apply(fs, space_id, principal, mode, *, expected, added_at):
        calls.append(space_id)

    monkeypatch.setattr(admission, "_cas_invite", apply)
    with pytest.raises(admission._AdmitFailure, match="INVITE_BINDING_CHANGED"):
        admission._apply_redemption_writes(
            object(), tmp_path / "pending", {"version": 2, "state": "pending"},
            principal="member", guard=guard,
            targets=tuple((space, "rw", "owner", None, False, None, "then") for space in ("root", "acl")),
        )
    assert calls == ["root"][:expiry_at-1]
    assert len(checks) == expiry_at

@pytest.mark.parametrize("change", ["epoch", "owner", "generation", "key", "peer", "expiry", "none"])
def test_checked_invite_confined_to_current_session(monkeypatch, change):
    from types import SimpleNamespace

    from mobe.core.domain.cells.kinds.org.network.preview import session
    from mobe.kernel import DaemonRequestError

    app = SimpleNamespace(epoch="first", owner="owner", user_id="uid", _ipc_peer=SimpleNamespace(pid=1))
    device = SimpleNamespace(owner="owner", device_id="one", device_uid="device", client_public="client",
                             server_public="server", key_generation=1)
    space = "42efdf96-3df5-4506-900e-d89a14211ba4"
    link = SimpleNamespace(org="group-" + space, space_id=space, parent_org=None,
                           tailnet={"version": 3, "expiresAtMs": 150})
    now = [100]
    generation = [1]
    calls = []

    def inspect(invite, digest):
        calls.append("preview")
        return dict(name="Studio", spaceId=space, expiresAtMs=150, proof="binding")

    port = SimpleNamespace(preview_invitation=inspect, confirm_invitation=lambda: calls.append("write"))
    service = SimpleNamespace(_home=None, _validate_join=lambda _: ((), device), _tailnet_port=lambda: port)
    monkeypatch.setattr(session, "_now", lambda: now[0])
    monkeypatch.setattr(session, "decode_invite", lambda _: link)
    monkeypatch.setattr(session, "encode_invite", lambda _: "synthetic")
    monkeypatch.setattr(session, "read_login_generation", lambda _: generation[0])
    result = session.preview(app, service, {"link": "synthetic"})
    assert set(result) == {"name", "spaceId", "operationId", "expiresAtMs"}
    params = {"operationId": result["operationId"]}
    if change == "epoch":
        app.epoch = "second"
    if change == "owner":
        app.owner = "another"
    if change == "generation":
        generation[0] += 1
    if change == "key":
        device.server_public = "rotated"
    if change == "peer":
        app._ipc_peer.pid += 1
    if change == "expiry":
        now[0] = 150
    if change == "none":
        assert session.take(app, service, params).link is link
    else:
        with pytest.raises(DaemonRequestError) as error:
            session.take(app, service, params)
        assert error.value.code == "INVITE_INVALID"
    with pytest.raises(DaemonRequestError):
        session.take(app, service, params)
    assert calls == ["preview"]


def test_account_invitation_never_submits(monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.preview import session
    from mobe.kernel import DaemonRequestError

    monkeypatch.setattr(session, "is_account_invitation", lambda _: True)
    with pytest.raises(DaemonRequestError) as error:
        session.preview(object(), object(), {"link": "synthetic"})
    assert error.value.code == "SERVICE_UNAVAILABLE"


def test_lost_publish_receipt_requires_the_same_withdrawn_generation(tmp_path):
    from mobe.core.domain.cells.kinds.org.network.preview import ProjectionError, invalidate, publish, read

    key = dict(tailnetId="root", spaceId="root", generation="original", inviteId="one")
    current = {**key, "state": "withdrawn", "generation": "replacement", "revision": 1, "active": False}

    class Port:
        def project_invitation(self, params, *, invalidate):
            assert not invalidate
            raise TimeoutError

        def invitation_decisions(self, network, after):
            return [current], ""

    port = Port()
    with pytest.raises(TimeoutError):
        publish(tmp_path, port, key, dict(name="Studio", inviteDigest="a" * 64, aclSpaceId="acl"),
                authority=["device"], expires_at=123)
    with pytest.raises(ProjectionError):
        invalidate(tmp_path, port, "root")
    assert read(tmp_path, "root")["original"]["phase"] == "closing"
    current["generation"] = "original"
    invalidate(tmp_path, port, "root")
    assert read(tmp_path, "root")["original"]["phase"] == "closed"


def test_receipt_does_not_reactivate_superseded_binding(tmp_path):
    from mobe.core.domain.cells.kinds.org.network.preview import ProjectionError, publish, read

    key = dict(tailnetId="root", spaceId="root", generation="issue", inviteId="one")

    class Port:
        def project_invitation(self, params, *, invalidate):
            return dict(revision=1, active=True)

        def invitation_decisions(self, network, after):
            return [{**key, "state": "issued", "revision": 2, "active": False}], ""

    with pytest.raises(ProjectionError):
        publish(tmp_path, Port(), key, dict(name="Studio", inviteDigest="a"*64, aclSpaceId="acl"),
                authority=["device"], expires_at=123)
    assert read(tmp_path, "root")["issue"]["phase"] != "active"
