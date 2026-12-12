from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest

from mobe.core.domain.cells.kinds.org.org_directory import InviteLink, decode_invite, encode_invite
from mobe.core.domain.cells.kinds.org.org_directory.invite import InviteError


ORG_TOKEN = "t" * 32
SERVER_KEY = "nodekey:" + "a2" * 32
FINGERPRINT = "sha256:" + sha256(bytes.fromhex(SERVER_KEY.removeprefix("nodekey:"))).hexdigest()


@pytest.fixture
def invite():
    expiration = datetime.now(timezone.utc) + timedelta(hours=1)
    workflow = "steps: []"
    tailnet = {
        "version": 2,
        "tailnetId": "space-example",
        "authority": {
            "owner": "alice", "deviceId": "authority-device", "address": "example-address",
            "masterPublic": "nodekey:" + "b" * 64, "serverPublic": SERVER_KEY, "controlPort": 7448,
        },
        "inviteId": "tailnet-invite", "token": "u" * 43, "owner": "Display only",
        "expiresAtMs": int(expiration.timestamp() * 1000),
    }
    return InviteLink(
        org="group-example", space_id="space-example", acl_space_id="space-example-acl",
        inviter="alice", inviter_device="authority-device", inviter_address="example-address",
        token=ORG_TOKEN, workflow_yaml=workflow, workflow_sha256=sha256(workflow.encode()).hexdigest(),
        expires_at=expiration.isoformat(), tailnet=tailnet,
    )


def _uid_fields(invite):
    return {
        "orgBinding": {"org": invite.org, "inviteId": sha256(invite.token.encode()).hexdigest()},
        "authorityKeyFingerprint": FINGERPRINT,
    }


def _changed_link(invite, update):
    prefix, _, encoded = encode_invite(invite).rpartition(":")
    data = json.loads(urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    data["tailnet"].update(update)
    return prefix + ":" + urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def test_uid_invite_keeps_its_full_authority_fingerprint_in_the_link(invite):
    parsed = decode_invite(encode_invite(replace(invite, tailnet={**invite.tailnet, **_uid_fields(invite)})))
    assert parsed.tailnet["authority"]["deviceId"] == "authority-device"
    assert parsed.tailnet["authorityKeyFingerprint"] == FINGERPRINT
    assert parsed.tailnet["orgBinding"] == _uid_fields(invite)["orgBinding"]


@pytest.mark.parametrize("fault", ["missing-fingerprint", "wrong-fingerprint", "truncated-fingerprint",
                                  "missing-device", "other-org", "other-token"])
def test_decoder_rejects_inconsistent_uid_invite_before_the_transport_can_run(invite, fault):
    fields = _uid_fields(invite)
    if fault == "missing-fingerprint":
        del fields["authorityKeyFingerprint"]
    elif fault == "wrong-fingerprint":
        fields["authorityKeyFingerprint"] = "sha256:" + "0" * 64
    elif fault == "truncated-fingerprint":
        fields["authorityKeyFingerprint"] = FINGERPRINT[:-1]
    elif fault == "missing-device":
        fields["authority"] = {key: value for key, value in invite.tailnet["authority"].items() if key != "deviceId"}
    elif fault == "other-org":
        fields["orgBinding"]["org"] = "group-other"
    elif fault == "other-token":
        fields["orgBinding"]["inviteId"] = "0" * 64
    with pytest.raises(InviteError) as error:
        decode_invite(_changed_link(invite, fields))
    assert error.value.code == "INVITE_MALFORMED"


@pytest.mark.parametrize("success", [False, True], ids=["rejected-by-sidecar", "verified-by-sidecar"])
def test_uid_redemption_persists_pin_and_receipt_only_after_sidecar_success(tmp_path, invite, success):
    from mobe.core.edge.services.forwarding.membership.migration import receipt_path, redeem_once
    from mobe.core.edge.services.forwarding.membership.settings import tailnet_settings
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    tailnet = {**invite.tailnet, **_uid_fields(invite)}
    path = receipt_path(tmp_path, tailnet["tailnetId"])
    test_token = "isolated-id-token-fixture"
    received = []

    def rpc(op, params):
        if op == "membership-status":
            return {"tailnets": []}
        assert op == "invite-redeem"
        assert params == {"operationId": "redeem-" + tailnet["inviteId"], "invite": tailnet, "idToken": test_token}
        assert tailnet_settings(tmp_path)["authorities"] == {}
        assert not path.exists()
        received.append(op)
        if not success:
            raise ForwardingSidecarError("authority mismatch", code="AUTHORITY_PIN_MISMATCH")
        return {"tailnetId": tailnet["tailnetId"], "authority": tailnet["authority"]}

    if success:
        redeem_once(tmp_path, tailnet, rpc, id_token=test_token)
        assert tailnet_settings(tmp_path)["authorities"] == {tailnet["tailnetId"]: tailnet["authority"]}
        raw = path.read_text()
        receipt = json.loads(raw)
        assert receipt["state"] == "complete"
        assert receipt["redemption"] == {"operationId": "redeem-" + tailnet["inviteId"], "invite": {
            "inviteId": tailnet["inviteId"], "orgBinding": tailnet["orgBinding"],
        }}
        assert test_token not in raw and tailnet["token"] not in raw
    else:
        with pytest.raises(ForwardingSidecarError, match="authority mismatch"):
            redeem_once(tmp_path, tailnet, rpc, id_token=test_token)
        assert not path.exists()
        assert tailnet_settings(tmp_path)["authorities"] == {}
    assert received == ["invite-redeem"]


def test_uid_recovery_without_in_memory_proof_cannot_pin_or_send(tmp_path, invite):
    from mobe.core.edge.services.forwarding.membership.migration import initialize_once, receipt_path, redeem_once
    from mobe.core.edge.services.forwarding.membership.settings import durable_json_write, tailnet_settings
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    tailnet = {**invite.tailnet, **_uid_fields(invite)}
    path = receipt_path(tmp_path, tailnet["tailnetId"])
    params = {"tailnetId": tailnet["tailnetId"], "authority": tailnet["authority"]}
    receipt = {"state": "pending", "params": params,
               "redemption": {"operationId": "redeem-" + tailnet["inviteId"], "invite": tailnet}}
    durable_json_write(path, receipt)

    def no_rpc(*_args):
        pytest.fail("UID redemption called the sidecar without a live authorized ID token")

    with pytest.raises(ForwardingSidecarError):
        initialize_once(tmp_path, params, no_rpc, initialized=False)
    with pytest.raises(ForwardingSidecarError):
        redeem_once(tmp_path, tailnet, no_rpc)
    assert tailnet_settings(tmp_path)["authorities"] == {}
    assert json.loads(path.read_text()) == receipt


def test_uid_redemption_checks_existing_pin_before_dispatch(tmp_path, invite):
    from mobe.core.edge.services.forwarding.membership.migration import redeem_once
    from mobe.core.edge.services.forwarding.membership.settings import pin_authority, tailnet_settings
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    tailnet = {**invite.tailnet, **_uid_fields(invite)}
    known = {**tailnet["authority"], "deviceId": "other-device"}
    pin_authority(tmp_path, tailnet["tailnetId"], known)

    def no_rpc(*_args):
        pytest.fail("UID redemption started before checking the complete local authority pin")

    with pytest.raises(ForwardingSidecarError) as error:
        redeem_once(tmp_path, tailnet, no_rpc, id_token="isolated-id-token-fixture")
    assert error.value.code == "AUTHORITY_PIN_MISMATCH"
    assert tailnet_settings(tmp_path)["authorities"] == {tailnet["tailnetId"]: known}


@pytest.mark.parametrize("phase, invalid", [("authorize", False), ("commit", False),
                                          ("authorize", True), ("commit", True)])
def test_uid_callback_correlates_opaque_ids_and_limits_proof_bytes(invite, phase, invalid):
    from queue import Queue
    from threading import Lock

    from mobe.core.edge.services.forwarding.membership.wire import MembershipWireMixin

    request_id = "request/α" if phase == "authorize" else "commit#opaque"
    uid = "u.44dd4857-b36c-4fed-81c1-862199eb5a41"
    issuer = "https://issuer.example"
    proof = "é" * (32769 if invalid else 32768)
    data = {
        "phase": phase, "tailnetId": invite.space_id, "tailnetInviteId": "tailnet-invite",
        "orgBinding": _uid_fields(invite)["orgBinding"], "authority": invite.tailnet["authority"],
        "sender": {"deviceId": "member-device"}, "peer": "nodekey:" + "c" * 64,
    }
    if phase == "authorize" or invalid:
        data["idToken"] = proof
    if phase == "commit":
        data.update(issuer=issuer, uid=uid)

    replies = Queue()
    controller = MembershipWireMixin()
    controller._write_lock = Lock()
    controller._send = replies.put
    calls = []
    result = {"issuer": issuer, "uid": uid} if phase == "authorize" else {"committed": True}

    def provider(parsed):
        calls.append(parsed)
        return result

    controller.set_org_invite_redemption_provider(provider)
    event = {"v": 7, "event": "org-invite-redeem", "requestId": request_id, "data": data}
    assert controller._reply_to_org_invite_redeem(json.dumps(event).encode())
    reply = replies.get(timeout=2)
    assert reply == {"v": 7, "op": "org-invite-redeem-result", "requestId": request_id,
                     "result": None if invalid else result}
    assert calls == ([] if invalid else [data])
    assert proof not in json.dumps(reply)


@pytest.mark.parametrize("change", ["detach", "new-receipt", "wrong-authority", "wrong-tailnet"])
def test_uid_redemption_does_not_pin_an_unsettled_result(tmp_path, invite, change):
    from mobe.core.edge.services.forwarding.membership.detach import local_detach_path
    from mobe.core.edge.services.forwarding.membership.migration import receipt_path, redeem_once
    from mobe.core.edge.services.forwarding.membership.settings import durable_json_write, tailnet_settings
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    tailnet = {**invite.tailnet, **_uid_fields(invite)}
    tailnet_id, authority = tailnet["tailnetId"], tailnet["authority"]
    path = receipt_path(tmp_path, tailnet_id)
    new_receipt = {"state": "skipped", "params": {"tailnetId": tailnet_id, "authority": authority}}

    def rpc(op, params):
        assert op == "invite-redeem"
        assert params["idToken"] == "isolated-id-token-fixture"
        if change == "detach":
            durable_json_write(local_detach_path(tmp_path, tailnet_id), {"state": "pending"})
        elif change == "new-receipt":
            durable_json_write(path, new_receipt)
        return {
            "tailnetId": "other-tailnet" if change == "wrong-tailnet" else tailnet_id,
            "authority": {} if change == "wrong-authority" else authority,
        }

    with pytest.raises(ForwardingSidecarError):
        redeem_once(tmp_path, tailnet, rpc, id_token="isolated-id-token-fixture")
    assert tailnet_settings(tmp_path)["authorities"] == {}
    if change == "new-receipt":
        assert json.loads(path.read_text()) == new_receipt
    else:
        assert not path.exists()


def test_uid_complete_receipt_still_calls_the_authority_on_explicit_retry(tmp_path, invite):
    from mobe.core.edge.services.forwarding.membership.migration import redeem_once

    tailnet = {**invite.tailnet, **_uid_fields(invite)}
    tailnet_id = tailnet["tailnetId"]
    proofs = []

    def rpc(op, params):
        if op == "membership-status":
            return {"tailnets": [{"tailnetId": tailnet_id}]}
        assert op == "invite-redeem"
        proofs.append(params["idToken"])
        return {"tailnetId": tailnet_id, "authority": tailnet["authority"]}

    redeem_once(tmp_path, tailnet, rpc, id_token="first-isolated-proof")
    redeem_once(tmp_path, tailnet, rpc, id_token="second-isolated-proof")
    assert proofs == ["first-isolated-proof", "second-isolated-proof"]


@pytest.mark.parametrize("invalid", [False, True])
def test_local_uid_redeem_request_checks_utf8_byte_limit(invite, invalid):
    from threading import Lock

    from mobe.core.edge.services.forwarding.membership.wire import MembershipWireMixin
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError

    controller = MembershipWireMixin()
    controller._write_lock = Lock()
    sent = []
    controller._send = sent.append
    controller._await_response = lambda *_args, **_kwargs: {
        "v": 7, "event": "membership-result", "requestId": sent[0]["requestId"],
        "op": "invite-redeem", "data": {},
    }
    params = {"invite": {**invite.tailnet, **_uid_fields(invite)}, "idToken": "é" * (32769 if invalid else 32768)}
    if invalid:
        with pytest.raises(ForwardingSidecarError) as error:
            controller.membership_request("invite-redeem", params)
        assert error.value.code == "INVITE_INVALID"
        assert sent == []
    else:
        controller.membership_request("invite-redeem", params)
        assert sent[0]["params"] == params


def test_uid_callback_leaves_the_stdout_reader_available(invite):
    from queue import Queue
    from threading import Event, Lock, Thread
    from types import SimpleNamespace

    from mobe.core.edge.services.forwarding.controller import ForwardingSidecarController

    callback_entered, release = Event(), Event()
    replies = Queue()
    controller = ForwardingSidecarController.__new__(ForwardingSidecarController)
    controller._events = Queue()
    controller._write_lock = Lock()
    controller._send = replies.put
    controller._admission_provider = None
    data = {
        "phase": "authorize", "tailnetId": invite.space_id, "tailnetInviteId": "tailnet-invite",
        "orgBinding": _uid_fields(invite)["orgBinding"], "authority": invite.tailnet["authority"],
        "sender": {"deviceId": "member-device"}, "peer": "nodekey:" + "c" * 64,
        "idToken": "isolated-id-token-fixture",
    }
    event = {"v": 7, "event": "org-invite-redeem", "requestId": "opaque", "data": data}
    other_reply = b'{"v":7,"event":"membership-result","requestId":"other","data":{}}'
    controller._process = SimpleNamespace(stdout=iter((json.dumps(event).encode(), other_reply)))

    def provider(_data):
        callback_entered.set()
        release.wait(timeout=3)
        return None

    controller.set_org_invite_redemption_provider(provider)
    reader = Thread(target=controller._read_stdout, daemon=True)
    reader.start()
    try:
        assert callback_entered.wait(timeout=2)
        assert controller._events.get(timeout=2) == other_reply
        assert replies.empty()
    finally:
        release.set()
        reader.join(timeout=2)
    assert replies.get(timeout=2)["result"] is None


def test_normal_uid_join_without_the_credential_port_leaves_the_invite_unconsumed(tmp_path, invite):
    from types import SimpleNamespace

    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
    from mobe.core.domain.cells.kinds.org.org_directory.bootstrap import bootstrap_yaml, default_bootstrap

    def no_rpc(*_args):
        pytest.fail("join attempted Tailnet redemption before acquiring a proof")

    service = OrgNetworkService(fs=None, home=tmp_path, node_id="member-device", owner="alice",
                                store=object(), membership_request=no_rpc)
    service._require_device_record = lambda: SimpleNamespace(
        owner="alice", device_id="member-device", device_uid="isolated-device-uid", client_public=SERVER_KEY,
    )
    workflow = bootstrap_yaml(default_bootstrap())
    uid_link = encode_invite(replace(
        invite, tailnet={**invite.tailnet, **_uid_fields(invite), "owner": "alice"},
        workflow_yaml=workflow, workflow_sha256=sha256(workflow.encode()).hexdigest(),
    ))
    with pytest.raises(OrgNetworkError) as error:
        service.join(uid_link)
    assert error.value.code == "INVITE_INVALID"
    assert not (tmp_path / "org" / "join-consumed.json").exists()


@pytest.mark.parametrize("mismatch", [None, "tailnet-invite", "fixed-authority", "target-uid"])
def test_authority_uses_the_protected_invite_before_committing_seats(tmp_path, invite, mismatch):
    from types import SimpleNamespace

    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
    from mobe.core.domain.cells.kinds.org.network.join.redemption import authorize_or_commit_org_invite
    from mobe.core.domain.cells.kinds.org.network.join.seat_records import invite_seat_fields
    from mobe.core.domain.cells.kinds.org.network.join.seats import (
        OrgInviteSeatBinding,
        OrgInviteSeatRejected,
        OrgInviteSeats,
    )
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from mobe.core.edge.services.forwarding.membership.settings import pin_authority
    from mobe.identity import ORG_META_DOC

    uid = "u.44dd4857-b36c-4fed-81c1-862199eb5a41"
    other_uid = "u.78537e73-1b86-4591-9e00-3f8b319af951"
    issuer = "https://issuer.example"
    authority = invite.tailnet["authority"]
    runtime = OrgFsRuntime(tmp_path / "orgfs", node_id=authority["deviceId"], author="user:alice")
    try:
        fs = runtime.facade
        directory = fs.create_space(invite.org).space_id
        acl = fs.create_space(invite.org + "-acl").space_id
        fs.update_space_meta(directory, {"aclSpaceId": acl})
        store = OrgFsDirectoryStore(fs)
        store.ensure_org_directory_roots(invite.org)
        fs.write_text(directory, ORG_META_DOC, json.dumps({"state": "active"}), create_only=True)
        pin_authority(tmp_path, directory, authority)
        seat = OrgInviteSeatBinding(invite.org, directory, acl, None, authority["deviceId"], "user:alice", issuer)
        invite_id = _uid_fields(invite)["orgBinding"]["inviteId"]
        expiration = datetime.fromisoformat(invite.expires_at).timestamp()
        store.put_invite(invite.org, invite_id, {
            "org": invite.org, "tokenDigest": invite_id, "expiresAt": invite.expires_at,
            **invite_seat_fields(OrgInviteSeats(invite_id, seat, expiration, target_uid=uid)),
            "tailnetBinding": {"tailnetId": directory, "inviteId": "tailnet-invite", "authority": authority},
        })
        service = OrgNetworkService(
            fs=fs, home=tmp_path, node_id=authority["deviceId"], owner="alice", store=store,
            owner_cell_binding=lambda org: {"directorySpace": directory, "tailnet": directory, "parent": None},
        )
        service._require_device_record = lambda: SimpleNamespace(
            owner="alice", device_id=authority["deviceId"],
            client_public=authority["masterPublic"], server_public=authority["serverPublic"],
        )
        data = {
            "phase": "authorize", "tailnetId": directory, "tailnetInviteId": "tailnet-invite",
            "orgBinding": _uid_fields(invite)["orgBinding"], "authority": authority,
            "sender": {"owner": "Display only", "deviceId": "member-device", "address": "member-address",
                       "masterPublic": "nodekey:" + "e" * 64, "serverPublic": "nodekey:" + "d" * 64},
            "peer": "nodekey:" + "c" * 64,
        }
        if mismatch == "tailnet-invite":
            data["tailnetInviteId"] = "unissued"
        elif mismatch == "fixed-authority":
            data["authority"] = {**authority, "address": "other-address"}
        elif mismatch == "target-uid":
            uid = other_uid
        if mismatch:
            with pytest.raises(OrgInviteSeatRejected):
                authorize_or_commit_org_invite(service, data, issuer=issuer, uid=uid, now=expiration - 10)
            assert all(row.principal != "user:" + uid for row in fs.read_space_members(acl).rows)
            return
        assert authorize_or_commit_org_invite(service, data, issuer=issuer, uid=uid, now=expiration - 10) == {
            "issuer": issuer, "uid": uid,
        }
        assert all(row.principal != "user:" + uid for row in fs.read_space_members(acl).rows)
        data["phase"] = "commit"
        for _ in range(2):
            assert authorize_or_commit_org_invite(service, data, issuer=issuer, uid=uid, now=expiration - 9) == {
                "committed": True,
            }
        for space_id, mode in ((acl, "ro"), (directory, "rw")):
            assert any(row.principal == "user:" + uid and row.mode == mode and not row.removed_at
                       for row in fs.read_space_members(space_id).rows)
    finally:
        runtime.close()
