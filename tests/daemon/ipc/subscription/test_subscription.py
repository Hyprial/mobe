"""Dedicated daemon subscriptions over isolated local IPC and durable history."""

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from mobe.core.app.application.messaging.subscription import hub as subscription_hub
from mobe.core.app.application.onboarding.bootstrap import wire as bootstrap_wire
from mobe.core.edge.api.ipc import server as ipc_server
from mobe.kernel import connect_local_ipc, mint_group_id
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    group_daemon,
    handle,
    history,
    make_group,
    send_params,
)
from tests.daemon.delivery.message.history_support import _cell, _deliver, harness as harness
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, ServedWire
from tests.daemon.transport.inbox.test_direct_peer import people as people
from tests.daemon.transport.inbox.test_user_direct import ALICE, BOB
from tests.support.golden.app import golden_daemon as golden_daemon
from tests.support.runtime._tmp import mobe_test_tmp_root


@contextmanager
def serving(app):
    def accept():
        while not app.stop_event.is_set():
            try:
                connection, peer = app._server.accept()
            except TimeoutError:
                continue
            app._start_ipc_client(connection, peer)

    with TemporaryDirectory(prefix="sse-", dir=mobe_test_tmp_root()) as root, pytest.MonkeyPatch.context() as patch:
        patch.setattr(app, "socket_path", Path(root) / "daemon.sock")
        app._start_server()
        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        try:
            yield
        finally:
            app.stop_event.set()
            thread.join(2)
            app._close_ipc_clients()
            app._server.close()
            app._server = None
            assert not thread.is_alive()


def read_frame(connection):
    data = bytearray()
    while not data.endswith(b"\n"):
        chunk = connection.recv(1)
        assert chunk, "IPC closed before a complete frame arrived"
        data.extend(chunk)
    return json.loads(data)


@contextmanager
def request(app, method="daemon.subscribe", params=None, **extra):
    payload = {"version": 1, "id": "request-1", "method": method,
               "params": {"from": OWNER} if params is None else params, **extra}
    with connect_local_ipc(app.socket_path, timeout=2) as connection:
        connection.sendall(json.dumps(payload).encode() + b"\n")
        yield connection


def test_group_append_wakes_only_its_document_and_leaves_unary_ipc_available(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    app = daemon.app
    first = make_group(daemon, key="first")
    second = make_group(daemon, key="second")
    with serving(app), request(app, params={"from": OWNER, "conversationId": first}, serverStream=True) as stream:
        started = read_frame(stream)
        assert started == {"version": 1, "id": "request-1", "result": {
            "seq": 1, "type": "reset", "epoch": app.epoch, "phase": "serving", "reason": "open",
        }}
        with request(app, method="ping", params={}) as unary:
            assert read_frame(unary)["result"]["epoch"] == app.epoch
        handle(daemon, "conversations.post", "alpha", **send_params(second, "other", "b" * 24))
        posted = handle(daemon, "conversations.post", "alpha", **send_params(first, "visible", "a" * 24))
        event = read_frame(stream)["result"]
        assert event == {"seq": 2, "type": "history", "epoch": app.epoch, "phase": "serving",
                         "conversationId": first, "version": event["version"]}
        assert event["version"]
        assert posted["messageId"] in {row["messageId"] for row in history(daemon, first)["entries"]}


def test_frames_arrive_in_order_until_the_client_leaves_and_the_server_still_stops(golden_daemon, monkeypatch):
    daemon = group_daemon(golden_daemon, monkeypatch)
    app = daemon.app
    document = make_group(daemon, key="live")
    left = threading.Event()

    def keep_notifying():
        while not left.wait(0.002):
            app._subscriptions.history(document)

    notifier = threading.Thread(target=keep_notifying, daemon=True)
    with serving(app), request(app, serverStream=True) as parked:
        assert read_frame(parked)["result"]["reason"] == "open"
        with request(app, params={"from": OWNER, "conversationId": document}, serverStream=True) as stream:
            frames = [read_frame(stream)["result"]]
            for index in range(5):
                handle(daemon, "conversations.post", "alpha",
                       **send_params(document, f"message {index}", f"{index}" * 24))
                frames.append(read_frame(stream)["result"])
            assert [(frame["seq"], frame["type"]) for frame in frames] == [
                (1, "reset"), *((seq, "history") for seq in range(2, 7))]
            notifier.start()
            assert [read_frame(stream)["result"]["seq"] for _ in range(20)] == list(range(7, 27))
        deadline = time.monotonic() + 2
        while len(app._ipc_clients) > 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        left.set()
        notifier.join(2)
        assert len(app._ipc_clients) == 1
    assert not app._ipc_clients


@pytest.mark.parametrize(("params", "operator", "code"), [
    ({"from": "user:someone-else"}, True, "SENDER_NOT_AUTHENTICATED"),
    ({"from": OWNER}, False, "SENDER_NOT_AUTHENTICATED"),
    ({"from": OWNER, "sessionRef": "agent"}, True, "INVALID_ARGUMENT"),
    ({"from": OWNER, "conversationId": mint_group_id(b"other"), "directPeer": ALICE}, True, "INVALID_ARGUMENT"),
    ({"from": OWNER, "conversationId": "../file"}, True, "INVALID_ARGUMENT"),
    ({"from": OWNER, "conversationId": mint_group_id(b"missing")}, True, "CONVERSATION_NOT_MEMBER"),
])
def test_stream_refuses_selectors_unknown_documents_and_unauthenticated_peers(golden_daemon, monkeypatch, params, operator, code):
    app = group_daemon(golden_daemon, monkeypatch).app
    monkeypatch.setattr(ipc_server, "same_user_peer", lambda _peer: operator)
    with serving(app), request(app, params=params, serverStream=True) as stream:
        response = read_frame(stream)
        assert response["id"] == "request-1"
        assert response["version"] == 1
        assert response["error"]["code"] == code
        assert set(response["error"]) == {"code", "message"}
        assert stream.recv(1) == b""


def test_binding_revocation_ends_a_parked_stream(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    admitted = threading.Event()
    admitted.set()
    monkeypatch.setattr(ipc_server, "same_user_peer", lambda _peer: admitted.is_set())
    with serving(app), request(app, serverStream=True) as stream:
        assert read_frame(stream)["result"]["reason"] == "open"
        admitted.clear()
        assert stream.recv(1) == b""


def test_catalog_change_closes_after_the_new_phase(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    with serving(app), request(app, serverStream=True) as stream:
        assert read_frame(stream)["result"]["phase"] == "serving"
        app._readiness_first_round.set()
        app._subscriptions.catalog_changed()
        assert read_frame(stream)["result"] == {
            "seq": 2, "type": "catalog", "epoch": app.epoch, "phase": "reconciled",
        }
        assert stream.recv(1) == b""


def test_disconnected_client_releases_the_slot(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    hub = app._subscriptions
    monkeypatch.setattr(hub, "_capacity", 1)
    with serving(app):
        with request(app, serverStream=True) as first:
            assert read_frame(first)["result"]["reason"] == "open"
            with request(app, serverStream=True) as rejected:
                assert read_frame(rejected)["error"]["code"] == "DAEMON_UNAVAILABLE"
        with hub._changed:
            assert hub._changed.wait_for(lambda: not hub._active, timeout=2)
        with request(app, serverStream=True) as reopened:
            assert read_frame(reopened)["result"]["seq"] == 1


def test_ownerless_bootstrap_only_accepts_directory_and_closes_on_promotion(monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    home = OwnerlessHome()
    try:
        with bootstrap_wire.BootstrapWireHost.open(home.home) as host:
            running = ServedWire(host)
            try:
                with request(host, serverStream=True) as wrong_owner:
                    assert read_frame(wrong_owner)["error"]["code"] == "INVALID_ARGUMENT"
                with request(host, params={"directPeer": ALICE}, serverStream=True) as peer:
                    assert read_frame(peer)["error"]["code"] == "INVALID_ARGUMENT"
                with request(host, params={}, serverStream=True) as stream:
                    assert read_frame(stream)["result"] == {
                        "seq": 1, "type": "reset", "reason": "open",
                        "epoch": host.dispatcher.epoch, "phase": "bootstrap",
                    }
                    host._finish(bootstrap_wire.PROMOTE)
                    assert stream.recv(1) == b""
                assert running.wait(2) == bootstrap_wire.PROMOTE
            finally:
                running.stop()
    finally:
        home.cleanup()


def test_direct_receive_wakes_after_the_backfill_is_readable(harness, monkeypatch):
    app = harness.app
    owner = "user:op"
    app._restore_done.set()
    monkeypatch.setattr(harness.inbox, "_on_history_commit", app._notify_inbox_history)
    _deliver(harness, "first", recipient=owner, created_at_ms=2000)
    document = _cell(harness.reader, owner)
    params = {"from": owner, "conversationId": document}
    with serving(app), request(app, params=params, serverStream=True) as stream:
        assert read_frame(stream)["result"]["reason"] == "open"
        _deliver(harness, "backfill", recipient=owner, created_at_ms=1000)
        assert read_frame(stream)["result"]["reason"] == "resync"
        result = app.handle("conversations.history", {**params, "mode": "tail"}, _trusted_message_origin="ipc")
        assert [entry["messageId"] for entry in result["entries"]] == ["backfill", "first"]


def test_heartbeat_does_not_read_history_and_expiry_closes():
    hub = subscription_hub.SubscriptionHub()
    checks = []
    with hub.open(document="doc", root=None, state=lambda: ("test", "serving"),
                  authorize=lambda: None, authorize_document=lambda: checks.append(True)) as stream:
        assert stream.next_frame(lambda: False)["result"]["reason"] == "open"
        assert len(checks) == 2
        stream._heartbeat = 0
        assert stream.next_frame(lambda: False) == {"heartbeat": True}
        assert len(checks) == 2
        stream._expiry = 0
        assert stream.next_frame(lambda: False)["result"]["reason"] == "expiry"
        assert stream.next_frame(lambda: False) is None


def test_first_incoming_commit_resets_only_its_operator_pair(people, monkeypatch):
    from tests.daemon.transport.inbox.test_history_receipt import send

    first, second = people
    service = second._inbox_coordinator._active_handler._service
    monkeypatch.setattr(service, "_on_history_commit", second._notify_inbox_history)
    owner = "user:" + second.owner
    peer = {"from": owner, "directPeer": ALICE}
    other = {"from": owner, "directPeer": "user:u.00000000-0000-4000-8000-000000000003"}
    with (
        serving(second),
        request(second, params=peer, serverStream=True) as stream,
        request(second, params=other, serverStream=True) as unrelated,
        request(second, params={"from": owner}, serverStream=True) as catalog,
    ):
        for connection in (stream, unrelated, catalog):
            assert read_frame(connection)["result"]["reason"] == "open"
        receipt = send(first)
        assert read_frame(stream)["result"] == {
            "type": "reset", "reason": "resync", "seq": 2, "epoch": second.epoch, "phase": "serving",
        }
        assert [row.message_id for row in second._inbox.pending_messages(BOB)] == [receipt["messageId"]]
        second._readiness_first_round.set()
        second._subscriptions.catalog_changed()
        for connection in (unrelated, catalog):
            assert read_frame(connection)["result"]["type"] == "catalog"


@pytest.mark.parametrize("peer", [None, "", "user:alias", "agent:owner:node:worker", BOB, ALICE + " "])
def test_peer_subscription_rejects_invalid_self_or_unbound_selectors(people, monkeypatch, peer):
    app = people[1]
    params = {"from": "user:" + app.owner, "directPeer": peer}
    with serving(app), request(app, params=params, serverStream=True) as stream:
        assert read_frame(stream)["error"]["code"] == "INVALID_ARGUMENT"


def test_peer_subscription_requires_an_active_bound_operator(people, monkeypatch):
    app = people[1]
    monkeypatch.setattr(app, "_bound_inbox_uid", lambda: None)
    params = {"from": "user:" + app.owner, "directPeer": ALICE}
    with serving(app), request(app, params=params, serverStream=True) as stream:
        assert read_frame(stream)["error"]["code"] == "SENDER_NOT_AUTHENTICATED"


@pytest.mark.parametrize("change", ["logout", "relogin"])
def test_peer_subscription_drops_notices_after_binding_changes(people, monkeypatch, change):
    from mobe.core.app.application.messaging.inbox_surface.history import receipts

    app = people[1]
    params = {"from": "user:" + app.owner, "directPeer": ALICE}
    with serving(app), request(app, params=params, serverStream=True) as stream:
        assert read_frame(stream)["result"]["reason"] == "open"
        if change == "relogin":
            generation = receipts.read_login_generation(app.mobe_home)
            monkeypatch.setattr(receipts, "read_login_generation", lambda _: generation + 1)
        else:
            monkeypatch.setattr(app, "_bound_inbox_uid", lambda: None)
        assert stream.recv(1) == b""
