"""Cross-device Agent returns require a verified organization roster."""

from contextlib import contextmanager
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.direct_users import owner, peer
from mobe.core.app.composition.cell_delivery import approval
from mobe.core.domain.cells.kinds.org.network.create.recovery import write_default_acl_policy
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.member_agents import MemberAgentDirectory
from mobe.core.runtime.ports import KeySpace, TailnetError
from mobe.identity import EncryptionKey, ORG_META_DOC
from mobe.kernel import DaemonRequestError, MachineIdentity, canonical_user_uri, ipc_errors
from tests.daemon.acceptance.acceptance_support import attach_cell_orgfs
from tests.daemon.transport.inbox.test_direct_peer import Box, Bus
from tests.support.golden.app import OWNER, SESSIONS, golden_daemon
from tests.support.user_keys import drop_encryption, OldEncryptionFile


CODES = ("MEMBERSHIP_SIDECAR_TIMEOUT", "FORWARD_PROTOCOL", "AUTHORITY_UNREACHABLE")
SPACE_ID = "00000000-0000-4000-8000-000000000192"
SHARED_UID = "u.ou_" + "c" * 32
SHARED_USER = canonical_user_uri(SHARED_UID)
NODE_A = "d.aaaaaaaaaaaa4aaa8aaaaaaaaaaaaaaa"
NODE_B = "d.bbbbbbbbbbbb4bbb8bbbbbbbbbbbbbbb"


@contextmanager
def _login(app):
    yield 1


def _device(app):
    device_uid = app.node_id.removeprefix("d.")
    store = EncryptionKey.Store(
        state_dir=app.state_dir,
        kind="user",
        subject=app.user_id,
        device_uid=device_uid,
        identity=MachineIdentity("known", "test", "test"),
    )
    drop_encryption(app.state_dir, OldEncryptionFile(app.state_dir, "user", app.user_id, device_uid).locator)
    key = store.ensure()
    from mobe.core.domain.cells.kinds.org.org_directory.models import DirectoryDevice

    suffix = "a" if app.node_id == NODE_A else "b"
    return DirectoryDevice(
        device_id=app.node_id,
        owner=OWNER,
        server_public="nodekey:" + suffix * 64,
        client_public="nodekey:" + ("b" if suffix == "a" else "a") * 64,
        address="address-" + app.node_id,
        key_generation=1,
        updated_at="2026-12-22T00:00:00Z",
        device_uid=device_uid,
        encryption_key_id=key["keyId"],
        encryption_public_key=key["publicKey"],
    )


def _agent_row(agent):
    return {
        "agentId": agent.agent_id,
        "agent": agent.uri,
        "name": agent.actor,
        "owner": canonical_user_uri(OWNER),
        "deviceId": agent.machine,
    }


def _prepare_org(app):
    fs = app._require_orgfs_runtime().facade
    fs.create_space("group-org", space_id=SPACE_ID)
    acl_id = "00000000-0000-4000-8000-000000000193"
    fs.create_space("group-org-acl", space_id=acl_id)
    write_default_acl_policy(fs, acl_id)
    fs.update_space_meta(SPACE_ID, {"aclSpaceId": acl_id})
    fs.mkdir(SPACE_ID, "directory")
    fs.write_text(
        SPACE_ID,
        ORG_META_DOC,
        json.dumps({"state": "active", "tailnetId": SPACE_ID}, sort_keys=True),
    )


def _roster_view():
    revision = "a" * 64
    return {
        "tailnetId": SPACE_ID,
        "spaceId": SPACE_ID,
        "tailnetRevision": 1,
        "revision": revision,
        "members": [
            {
                "uid": SHARED_UID,
                "owner": OWNER,
                "deviceId": node,
                "masterPublic": "nodekey:" + ("b" if node == NODE_A else "a") * 64,
                "serverPublic": "nodekey:" + ("a" if node == NODE_A else "b") * 64,
                "state": "active",
                "revision": revision,
                "addedAt": "seat",
                "aclAddedAt": "acl",
            }
            for node in (NODE_A, NODE_B)
        ],
    }


@pytest.fixture
def roster_pair(request, monkeypatch):
    golden = request.getfixturevalue(golden_daemon.__name__)
    first = golden(bound_owner=True, node=NODE_A, id_form=True).app
    second = golden(bound_owner=True, node=NODE_B, id_form=True).app
    for app in (first, second):
        attach_cell_orgfs(app, monkeypatch)
        _prepare_org(app)
        monkeypatch.setattr(app, "user_id", SHARED_UID[2:])
        monkeypatch.setattr(app, "_bound_inbox_uid", lambda: SHARED_UID)

    devices = [_device(app) for app in (first, second)]
    for app in (first, second):
        directory = OrgFsDirectoryStore(app._require_orgfs_runtime().facade)
        directory.ensure_org_directory_roots("group-org")
        for device in devices:
            directory.put_device("group-org", device)
        for source in (first, second):
            agent_name = "alpha" if source is first else "beta"
            MemberAgentDirectory(app._require_orgfs_runtime().facade).publish(
                "group-org", OWNER, source.node_id, [_agent_row(source.agents.require(agent_name))],
            )
        monkeypatch.setattr(app, "_dm_roster", lambda _network, _space: _roster_view())

    session = Bus()
    box = Box()
    for app in (first, second):
        service = app._device_keys
        monkeypatch.setattr(service, "dm_seal", box.dm_seal)
        monkeypatch.setattr(service, "dm_open", box.dm_open)
        app._direct_messages = peer.DirectMessages(app, session, KeySpace())
        app._direct_messages.bind_receiver(app._inbox.receive)
        app._direct_messages.start()
        app._local_delivery._direct_user = app._direct_messages.deliver
        app._direct_messages.access = approval.OwnerTransferAccess(app)
        app._direct_messages.owner_exchange = owner.OwnerExchange(app._direct_messages)

    monkeypatch.setattr(approval, "owner_login", _login)
    monkeypatch.setattr(owner, "machine_identity", lambda: MachineIdentity("known", "test", "test"))
    import mobe.core.domain.cells.kinds.org.network.member_agents as inventory
    monkeypatch.setattr(inventory, "for_app", lambda app, **_: SimpleNamespace(active={"group-org": None}))
    yield first, second


@pytest.mark.parametrize(
    ("code", "failure_side"),
    [(None, None), *((code, side) for code in CODES for side in ("a", "b"))],
)
def test_roster_failure_recovers_owner_return_once(roster_pair, monkeypatch, code, failure_side):
    first, second = roster_pair
    traces = []
    for app in (first, second):
        monkeypatch.setattr(
            app,
            "_log_trace",
            lambda *args, app=app, **fields: traces.append((app.node_id, args, fields)),
        )

    target = first.agents.require("alpha").uri
    second.handle(
        "message.send",
        {
            "from": SHARED_USER,
            "to": [target],
            "summary": "question",
            "message": "question",
            "idempotencyKey": "cross-device-question",
        },
    )
    queued, = second._inbox.outbox_items()
    transport = SimpleNamespace(
        online=True,
        is_online=lambda recipient: True,
        deliver=lambda message: first._inbox.receive(replace(message, origin_node=second.node_id)).acknowledged,
        online_mailboxes=lambda: (),
        transfer_custody=lambda mailbox, message: False,
        deliver_notice=lambda node, message: False,
        deliver_progress=lambda node, message: False,
    )
    second._inbox._coordinator._io_worker._transport = transport
    second._inbox.retry_due(now_ms=queued.next_attempt_ms + 1)
    pending = first._inbox.pending_messages(target)
    assert pending
    replied = first.handle(
        "message.reply",
        {
            "from": target,
            "sessionRef": SESSIONS["alpha"],
            "messageId": pending[0].message_id,
            "summary": "answer",
            "message": "answer",
        },
    )
    assert replied["replied"]

    if code is not None:
        failed = second if failure_side == "b" else first
        monkeypatch.setattr(
            failed,
            "_dm_roster",
            lambda _network, _space, code=code: (_ for _ in ()).throw(
                TailnetError("private sidecar diagnostic", code=code)
            ),
        )
        first._direct_messages.owner_exchange.sync()
        second._direct_messages.owner_exchange.sync()
        assert not any(
            item.message_id == replied["replyMessageId"]
            for item in second._inbox.pending_messages(SHARED_USER)
        )
        failed._dm_roster = lambda _network, _space: _roster_view()

    first._direct_messages.owner_exchange.sync()
    second._direct_messages.owner_exchange.sync()
    replies = [
        item for item in second._inbox.pending_messages(SHARED_USER)
        if item.message_id == replied["replyMessageId"]
    ]
    assert len(replies) == 1
    for _ in range(5):
        first._direct_messages.owner_exchange.sync()
        second._direct_messages.owner_exchange.sync()
    assert sum(
        item.message_id == replied["replyMessageId"]
        for item in second._inbox.pending_messages(SHARED_USER)
    ) == 1
    if code is None:
        assert not any(fields.get("reason") in CODES for _node, _args, fields in traces)
    else:
        matching = [
            (node, fields)
            for node, _args, fields in traces
            if fields.get("reason") == code
        ]
        assert len(matching) == 1
        assert any(fields.get("reason") == "clear" for _node, _args, fields in traces)


@pytest.mark.parametrize(
    ("code", "reason"), [("ROSTER_ROLLBACK", "roster-updating"), ("AUTHORITY_UNREACHABLE", None), (None, None)],
)
def test_a_refused_direct_message_says_when_the_roster_is_still_loading(roster_pair, monkeypatch, code, reason):
    first, _ = roster_pair
    recipient = canonical_user_uri("u.ou_" + "d" * 32)
    if code is not None:
        def unread(_network, _space):
            raise TailnetError("private sidecar diagnostic", code=code)

        monkeypatch.setattr(first, "_dm_roster", unread)

    with pytest.raises(DaemonRequestError) as refused:
        peer.recipient_pin(first, recipient)

    assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
    assert refused.value.data == {"target": recipient, **({"reason": reason} if reason else {})}
