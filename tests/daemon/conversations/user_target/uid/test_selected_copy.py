"""UC11 commits a selected-device copy receipt separately from the local UID inbox."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.domain.cells.kinds.user.interface import ReceivingDevice
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.user_target.push.test_push_resources import Posts
from tests.support.golden.app import ADAPTER, OWNER_UID, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import edit_gateway, push_cell
from tests.support.identity.receiving import propose_receiving_device


@pytest.fixture
def selected(golden_daemon, monkeypatch):
    daemon = golden_daemon(bound_owner=True)
    app = daemon.app
    runtime = cell_runtime(app)
    assert runtime is not None and runtime.identity.home_bound
    service, registry, policy, approvals, revision = propose_receiving_device(app, runtime, ADAPTER, "group")
    service.select_initial(policy, approvals, expect_revision=revision)
    edit_gateway(app, defaultRoute="dm")
    posts = Posts(daemon.gateway, monkeypatch)
    return daemon, posts, registry


def test_signed_selection_replay_finishes_an_interrupted_install(golden_daemon, monkeypatch):
    daemon = golden_daemon(bound_owner=True)
    app = daemon.app
    runtime = cell_runtime(app)
    service, registry, policy, approvals, revision = propose_receiving_device(app, runtime, ADAPTER, "group")
    with monkeypatch.context() as fault:
        def interrupt(*args, **kwargs):
            raise OSError("journal did not commit")

        fault.setattr(service.journal, "install", interrupt)
        with pytest.raises(OSError, match="journal did not commit"):
            service.select_initial(policy, approvals, expect_revision=revision)
    retry = app._user_device_delivery(lambda: registry)
    target = "user:u." + OWNER_UID
    assert retry is not service
    assert retry.local_copy_permit(target) is None
    committed = retry.select_initial(policy, approvals, expect_revision=revision)
    assert ReceivingDevice.from_cell(runtime.lookup(committed.cell_id)) == policy
    assert committed.revision == revision + 1
    assert retry.local_copy_permit(target).selection == policy


def _send(daemon, *paths, on_behalf_of=None, ipc=False):
    target = "user:u." + OWNER_UID
    params = {
        "from": OWNER_USER, "message": "report", "summary": "report", "idempotencyKey": "one-operation",
        **({"onBehalfOf": on_behalf_of} if on_behalf_of is not None else {}),
        "resourcePaths": [{"path": str(path), "kind": "file"} for path in paths],
    }
    if ipc:
        result = daemon.app.handle("message.send", {**params, "to": [target]}, _trusted_message_origin="ipc")
    else:
        result = daemon.app._send_local_user_message(target, params)
    return result["deliveries"][0]


@pytest.mark.parametrize("ipc", [False, True], ids=["internal", "ipc"])
def test_selected_copy_reopens_original_receipt_after_sender_settlement_interrupt(selected, monkeypatch, tmp_path, ipc):
    daemon, posts, registry = selected
    path = tmp_path / "report.txt"
    path.write_bytes(b"original")
    with monkeypatch.context() as fault:
        def interrupted(*args):
            raise OSError("sender receipt not committed")

        fault.setattr(daemon.app._user_push_attempts, "settle", interrupted)
        first = _send(daemon, path, ipc=ipc)
    assert first["accepted"] and first["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert [row.message_id for row in daemon.app._inbox.pending_messages("user:u." + OWNER_UID)] == [first["messageId"]]
    old = daemon.app._owner_device_installation.receiver
    assert daemon.app._user_device_delivery(lambda: registry) is not old
    del daemon.app._user_push_attempts
    replay = _send(daemon, path, ipc=ipc)
    assert replay["messageId"] == first["messageId"]
    assert replay["pushed"] and replay["via"] == "selected-device"
    assert replay["resourceDeliveries"][0]["kind"] == "file"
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


@pytest.mark.parametrize("ipc", [False, True], ids=["internal", "ipc"])
def test_selected_copy_replay_while_original_post_is_in_flight(selected, tmp_path, monkeypatch, ipc):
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
        original = pool.submit(_send, daemon, path, ipc=ipc)
        try:
            assert entered.wait(5)
            overlap = _send(daemon, path, ipc=ipc)
            assert overlap["accepted"] and overlap["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
        finally:
            resume.set()
        committed = original.result(timeout=5)
    assert committed["pushed"] and committed["messageId"] == overlap["messageId"]
    assert _send(daemon, path, ipc=ipc) == committed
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
