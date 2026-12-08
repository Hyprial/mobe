"""UC11 commits a selected-device copy receipt separately from the local UID inbox."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.user_key.ipc import signer_for
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry, ReceivingDevice
from mobe.core.domain.cells.model import CellBinding
from mobe.core.domain.cells.ports import CellSpec
from mobe.identity import (
    DeviceRecord, IdentityCredential, identity_credential_path, write_device_record, write_identity_credential,
)
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.user_target.push.test_push_resources import Posts
from tests.support.golden.app import ADAPTER, OWNER_UID, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, push_cell


@pytest.fixture
def selected(golden_daemon, monkeypatch):
    daemon = golden_daemon(bound_issuer="https://issuer.test")
    app = daemon.app
    runtime = cell_runtime(app)
    assert runtime is not None and runtime.identity.home_bound
    write_identity_credential(
        IdentityCredential(1, app.user_issuer, "fixture-only", "2026-01-01T00:00:00Z", 1),
        identity_credential_path(mobe_home=app.mobe_home),
    )
    device_uid = "11111111111141118111111111111111"
    device = "d." + device_uid
    write_device_record(app.mobe_home, DeviceRecord(app.node_id, app.owner, "nodekey:server", "nodekey:client",
                                                    device_uid=device_uid, name="fixture"))
    store = signer_for(app).store
    store.ensure()
    key = store.load_for_signing()
    event = DeviceEvent.sign(runtime.identity, device, 1, "active", key.key_id, key.public_key, key.private_key)
    registry = DeviceRegistry(runtime.identity, [event])
    cell = runtime.ensure(CellSpec(kind="user", binding=CellBinding.subject("u." + OWNER_UID),
                                   members=registry.members(), params={"user.issuer": app.user_issuer}))
    service = app._user_device_delivery(lambda: registry)
    policy = ReceivingDevice(device, 1, ADAPTER, "group")
    vote = service.approve_initial(policy, expect_revision=cell.revision)
    service.select_initial(policy, {device: vote}, expect_revision=cell.revision)
    edit_gateway(app, defaultRoute="dm")
    posts = Posts(daemon.gateway, monkeypatch)
    return daemon, posts, registry


def _send(daemon, *paths, on_behalf_of=None):
    return daemon.app._send_local_user_message("user:u." + OWNER_UID, {
        "from": OWNER_USER, "message": "report", "summary": "report", "idempotencyKey": "one-operation",
        **({"onBehalfOf": on_behalf_of} if on_behalf_of is not None else {}),
        "resourcePaths": [{"path": str(path), "kind": "file"} for path in paths],
    })["deliveries"][0]


def test_selected_copy_reopens_original_receipt_after_sender_settlement_interrupt(selected, monkeypatch, tmp_path):
    daemon, posts, registry = selected
    path = tmp_path / "report.txt"
    path.write_bytes(b"original")
    with monkeypatch.context() as fault:
        def interrupted(*args):
            raise OSError("sender receipt not committed")

        fault.setattr(daemon.app._user_push_attempts, "settle", interrupted)
        first = _send(daemon, path)
    assert first["accepted"] and first["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert [row.message_id for row in daemon.app._inbox.pending_messages("user:u." + OWNER_UID)] == [first["messageId"]]
    daemon.app._user_device_delivery(lambda: registry)
    del daemon.app._user_push_attempts
    replay = _send(daemon, path)
    assert replay["messageId"] == first["messageId"]
    assert replay["pushed"] and replay["via"] == "selected-device"
    assert replay["resourceDeliveries"][0]["nativeMessageId"] == "om-file-1"
    assert posts.order == ["text:oc_group_chat", "file:oc_group_chat"]


def test_replay_cannot_claim_a_new_content_fingerprint(selected, tmp_path):
    daemon, posts, _ = selected
    path = tmp_path / "report.txt"
    path.write_bytes(b"original")
    assert _send(daemon, path)["pushed"]
    path.write_bytes(b"replaced")
    with pytest.raises(DaemonRequestError) as error:
        _send(daemon, path)
    assert error.value.code == "INVALID_ARGUMENT"
    assert posts.order == ["text:oc_group_chat", "file:oc_group_chat"]


def test_binding_loss_after_reservation_keeps_the_original_copy_pending(selected, monkeypatch):
    daemon, posts, _ = selected
    app = daemon.app
    attempts = app._user_push_attempts
    reserve = attempts.reserve
    recorded = []
    with monkeypatch.context() as fault:
        def lose_binding(operation, fingerprint, destination):
            result = reserve(operation, fingerprint, destination)
            recorded.append((operation, fingerprint, destination))
            fault.setattr(app, "_bound_inbox_uid", lambda: None)
            return result

        fault.setattr(attempts, "reserve", lose_binding)
        first = _send(daemon)

    assert first["accepted"] and first["pushCode"] == "TARGET_UNRESOLVED"
    (operation, fingerprint, destination), = recorded
    del app._user_push_attempts
    assert app._user_push_attempts.lookup(operation, fingerprint) == (destination, None)
    replay = _send(daemon)
    assert replay["messageId"] == first["messageId"] and replay["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert not posts.order


def test_unsettled_sender_cell_copy_does_not_move_to_the_new_default_route(selected, tmp_path, monkeypatch):
    daemon, posts, _ = selected
    app = daemon.app
    agent = app.agents.require("alpha")
    runtime = cell_runtime(app)
    original = runtime.lookup(agent.cell_id)
    document = push_cell(agent, {agent.uri: ("harness", None), "im": ("adapter", ADAPTER)})
    runtime.update(agent.cell_id, params={**original.params, **document.params}, members=document.members,
                   expect_revision=original.revision)
    path = tmp_path / "report.txt"
    path.write_bytes(b"original")
    with monkeypatch.context() as fault:
        def interrupted(*args):
            raise OSError("sender receipt not committed")

        fault.setattr(app._user_push_attempts, "settle", interrupted)
        first = _send(daemon, path, on_behalf_of=agent.uri)
    assert first["accepted"] and first["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
    edit_gateway(app, defaultRoute="group")
    del app._user_push_attempts
    assert _send(daemon, path, on_behalf_of=agent.uri) == first
    assert posts.order == ["text:oc_dm_chat", "file:oc_dm_chat"]


def test_selected_copy_checks_named_route_again_between_attachments(selected, monkeypatch, tmp_path):
    daemon, posts, _ = selected
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    original = daemon.gateway.send_chat_file

    def change_route(*args, **kwargs):
        result = original(*args, **kwargs)
        edit_gateway(daemon.app, defaultRoute="group", routes=[{"name": "group", "type": "direct", "nativeId": "oc_replacement"}])
        return result

    monkeypatch.setattr(daemon.gateway, "send_chat_file", change_route)
    delivery = _send(daemon, first, second)
    assert delivery["accepted"] and delivery["pushed"]
    assert delivery["pushCode"] == "TARGET_UNRESOLVED"
    assert [row["fileName"] for row in delivery["resourceDeliveries"]] == ["first.txt"]
    assert _send(daemon, first, second) == delivery
    assert posts.order == ["text:oc_group_chat", "file:oc_group_chat"]


def test_selected_copy_replay_while_original_post_is_in_flight(selected, tmp_path, monkeypatch):
    daemon, posts, _ = selected
    path = tmp_path / "report.txt"
    path.write_bytes(b"one copy")
    entered, resume = Event(), Event()
    send_chat = daemon.gateway.send_chat

    def block(*args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return send_chat(*args, **kwargs)

    monkeypatch.setattr(daemon.gateway, "send_chat", block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        original = pool.submit(_send, daemon, path)
        try:
            assert entered.wait(5)
            overlap = _send(daemon, path)
            assert overlap["accepted"] and overlap["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
        finally:
            resume.set()
        committed = original.result(timeout=5)
    assert committed["pushed"] and committed["messageId"] == overlap["messageId"]
    assert _send(daemon, path) == committed
    assert posts.order == ["text:oc_group_chat", "file:oc_group_chat"]


def test_selected_copy_pins_the_resolved_route_before_opening_the_gateway(selected, tmp_path, monkeypatch):
    from mobe.core.edge.adapters.transport.network import route_push

    daemon, posts, _ = selected
    original = route_push.push_to_adapter_route
    snapshots = []

    def replace_named_route(app, **kwargs):
        snapshots.append(kwargs["expected_route"])
        edit_gateway(app, defaultRoute="group", routes=[{"name": "group", "type": "direct", "nativeId": "oc_replacement"}])
        return original(app, **kwargs)

    monkeypatch.setattr(route_push, "push_to_adapter_route", replace_named_route)
    path = tmp_path / "report.txt"
    path.write_bytes(b"stay on original route")
    receipt = _send(daemon, path)
    assert receipt["accepted"] and not receipt["pushed"] and receipt["pushCode"] == "TARGET_UNRESOLVED"
    assert snapshots == [("cli_golden_app", (("group", "oc_group_chat"),))]
    assert not posts.order
