from pathlib import Path
import sys
import threading

import pytest

from mobe.core.app.terminals.client.events import HcEventSubscription
from mobe.core.app.terminals.client.protocol import HcRpcError
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.kernel import connect_foreign_local_ipc
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint


def test_fake_server_supports_multiple_clients_and_configurable_status(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(
        endpoint,
        version="0.1.21",
        generation=1,
        holders=[{"pid": 41, "instance": "holder-a", "current": True, "terminals": 0}],
    ) as server:
        first = HcClient(endpoint)
        second = HcClient(endpoint)
        assert first.hello().version == "0.1.21"
        status = second.server_status()
        assert status.generation == 1
        assert status.holders[0].instance == "holder-a"
        terminal = first.terminal_run(["pi"], name="member")
        server.emit_status(terminal.address, {"state": "working"})
        assert second.terminal_get(terminal.address).status.state == "working"


def test_fake_server_lifecycle_helpers_mark_lost_terminals(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"], name="member")
        server.lose_holder(terminal.address)
        lost = client.terminal_get(terminal.address)
        assert lost.state == "lost"
        assert lost.reason == "holder_lost"


def test_subscribe_response_precedes_concurrent_broadcast(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    seam_calls = 0
    terminal_address: list[str] = []
    broadcast_threads: list[threading.Thread] = []
    broadcast_started = threading.Event()
    broadcast_errors: list[BaseException] = []
    server_ref: list[FakeHcServer] = []

    def trigger_broadcast() -> None:
        nonlocal seam_calls
        seam_calls += 1
        server = server_ref[0]
        address = terminal_address[0]

        def run_broadcast() -> None:
            broadcast_started.set()
            try:
                server.emit_status(address, {"state": "working"})
            except BaseException as error:
                broadcast_errors.append(error)

        broadcaster = threading.Thread(target=run_broadcast, daemon=True)
        broadcast_threads.append(broadcaster)
        broadcaster.start()
        assert broadcast_started.wait(timeout=2.0)
        broadcaster.join(timeout=0.1)

    with FakeHcServer(endpoint, before_subscribe_response=trigger_broadcast) as server:
        server_ref.append(server)
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"], name="member")
        terminal_address.append(terminal.address)
        subscription = HcEventSubscription(HcClient(endpoint), read_timeout=1.0)
        try:
            assert seam_calls == 1
            assert len(broadcast_threads) == 1
            broadcast_threads[0].join(timeout=2.0)
            assert not broadcast_threads[0].is_alive()
            assert broadcast_errors == []
            assert [item.address for item in subscription.snapshot.terminals] == [
                terminal.address
            ]
            assert subscription.snapshot.terminals[0].status is None
            event = subscription.next_event()
            assert event.type == "status"
            assert event.terminal == terminal.address
            assert event.data == {"status": {"state": "working"}}
            assert event.seq > subscription.snapshot.seq
        finally:
            subscription.close()


def test_fake_server_rejects_terminal_keys_as_a_string(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcRpcError) as error:
            client._request(
                "terminal.keys", {"terminal": terminal.address, "keys": "enter"}
            )

        assert error.value.kind == "invalid_params"
        assert server.frames[-1]["params"]["keys"] == "enter"


def test_a_stopping_core_does_not_wait_for_a_subscriber_that_never_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        from tests.daemon.terminals.fake_hc import raw_pipe

        monkeypatch.setattr(raw_pipe, "_FLUSH_SECONDS", 30.0)
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint):
        client = HcClient(endpoint, timeout=10.0)
        client.terminal_run(["pi"])
        subscription = HcEventSubscription(HcClient(endpoint))
        try:
            assert client.server_stop()["stopped"] is True
        finally:
            subscription.close()


@pytest.mark.skipif(sys.platform != "win32", reason="requires a Windows named pipe")
def test_closing_a_pipe_does_not_wait_for_a_client_that_never_reads(tmp_path: Path) -> None:
    from tests.daemon.terminals.fake_hc.raw_pipe import RawPipeListener

    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    listener = RawPipeListener(str(endpoint))
    try:
        listener.settimeout(5.0)
        with connect_foreign_local_ipc(endpoint, 5.0) as client:
            served, _peer = listener.accept()
            served.sendall(b"never read")
            assert client.peer_disconnected() is False
            served.close()
            assert client.peer_disconnected() is True
    finally:
        listener.close()
    RawPipeListener(str(endpoint)).close()
