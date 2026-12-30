from pathlib import Path
import threading

import pytest

from mobe.core.app.terminals.client.protocol import (
    HcDeliveryUnknownError,
    HcRpcError,
    HcTransportError,
)
from mobe.core.app.terminals.client.rpc import HcClient, probe_socket_alive
from mobe.kernel import connect_foreign_local_ipc
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint


@pytest.fixture
def patient_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a client with a very short read limit still connect on a busy machine."""
    monkeypatch.setattr(
        "mobe.core.app.terminals.client.rpc.connect_foreign_local_ipc",
        lambda path, _timeout: connect_foreign_local_ipc(path, 10.0),
    )


def test_probe_only_connects_and_round_trips_terminal_lifecycle(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    assert probe_socket_alive(endpoint) is False
    with FakeHcServer(endpoint) as server:
        assert probe_socket_alive(endpoint) is True
        client = HcClient(endpoint)
        hello = client.hello()
        assert hello.generation == 1
        assert hello.framed is False
        assert hello.version == "0.1.22"
        assert hello.core.name == "fake-core"
        assert client.server_status().version == "0.1.22"
        terminal = client.terminal_run(
            ["claude", "--model", "demo"],
            cwd=str(tmp_path),
            env={"TERM": "xterm"},
            labels={"agent": "a1"},
            name="member-1",
        )
        assert terminal.argv == ("claude", "--model", "demo")
        assert terminal.labels == {"agent": "a1"}
        assert terminal.state == "live"
        assert client.terminal_get(terminal.address) == terminal
        assert client.terminal_list(labels={"agent": "a1"})[0] == terminal
        updated = client.terminal_label(terminal.address, {"role": "tui", "agent": ""})
        assert updated.labels == {"role": "tui"}
        killed = client.terminal_kill(terminal.address)
        assert killed.state == "finished"
        assert killed.reason == "killed"
        assert client.terminal_rm(terminal.address) == {"removed": terminal.address}
        run_frame = next(frame for frame in server.frames if frame["method"] == "terminal.run")
        assert run_frame["params"]["argv"] == ["claude", "--model", "demo"]
        assert run_frame["params"]["keep"] is False
        assert run_frame["params"]["no_parent"] is True
        assert run_frame["params"]["no_notify"] is True
        assert run_frame["params"]["env"] == {"TERM": "xterm"}


def test_terminal_run_validates_values_and_reuses_finished_names(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint):
        client = HcClient(endpoint)
        with pytest.raises(ValueError, match="env values"):
            client.terminal_run(["pi"], env={"BAD": 1})
        with pytest.raises(ValueError, match="name"):
            client.terminal_run(["pi"], name="Bad Name")
        first = client.terminal_run(["pi"], name="same-name")
        with pytest.raises(HcRpcError) as duplicate:
            client.terminal_run(["pi"], name="same-name")
        assert duplicate.value.kind == "already_exists"
        client.terminal_kill(first.address)
        reused = client.terminal_run(["pi"], name="same-name")
        assert reused.address != first.address


def test_server_stop_finishes_non_kept_terminals_and_closes_socket(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"], keep=False)
        kept = client.terminal_run(["pi"], keep=True)
        result = client.server_stop()
        assert result == {"stopped": True}
        assert server.stopped is True
        assert server.socket_alive is False
        assert not endpoint.exists()
        assert server._terminals[terminal.address].reason == "server_stop"
        assert server._terminals[terminal.address].signal == 1
        assert server._terminals[kept.address].state == "live"


def test_rpc_error_uses_data_kind_over_numeric_code(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, error_code=-32000):
        client = HcClient(endpoint)
        with pytest.raises(HcRpcError) as error:
            client.terminal_get("missing")
        assert error.value.kind == "not_found"
    with FakeHcServer(endpoint, error_code=-32603):
        client = HcClient(endpoint)
        with pytest.raises(HcRpcError) as error:
            client.terminal_get("missing")
        assert error.value.kind == "not_found"


def test_client_does_not_expose_server_restart() -> None:
    assert not hasattr(HcClient, "server_restart")


def test_terminal_keys_uses_an_array_and_send_returns_typed_fields(
    tmp_path: Path,
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        result = client.terminal_send(terminal.address, "new message")
        client.terminal_keys(terminal.address, ["ctrl+c", "enter"])

        assert (result.started, result.turn, result.status) == (True, 7, "idle")
        send_frame = next(
            frame for frame in server.frames if frame["method"] == "terminal.send"
        )
        keys_frame = next(
            frame for frame in server.frames if frame["method"] == "terminal.keys"
        )
        assert send_frame["params"] == {
            "terminal": terminal.address,
            "text": "new message",
        }
        assert keys_frame["params"]["keys"] == ["ctrl+c", "enter"]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, (None, None, None)),
        ({"turn": 4}, (None, 4, None)),
        (
            {"started": False, "turn": 5, "status": None, "future": "ignored"},
            (False, 5, None),
        ),
        (
            {"started": "yes", "turn": "6", "status": {"state": "idle"}},
            (None, None, None),
        ),
    ],
)
def test_terminal_send_missing_or_unknown_fields_are_not_started(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, object],
    expected: tuple[bool | None, int | None, str | None],
) -> None:
    client = HcClient(Path("unused"))
    monkeypatch.setattr(
        client, "_request", lambda _method, _params, **_kwargs: payload
    )

    result = client.terminal_send("t1", "new message")

    assert (result.started, result.turn, result.status) == expected


def test_terminal_send_reports_not_started_over_the_wire(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(
        endpoint,
        terminal_send_result={"started": None, "turn": 3, "status": "working"},
    ):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        result = client.terminal_send(terminal.address, "new message")

        assert (result.started, result.turn, result.status) == (None, 3, "working")


def test_terminal_send_has_no_client_read_deadline(
    tmp_path: Path, patient_connect: None
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, response_delays={"terminal.send": 0.5}):
        terminal = HcClient(endpoint).terminal_run(["pi"])
        client = HcClient(endpoint, timeout=0.05)

        result = client.terminal_send(terminal.address, "wait for my draft")

        assert result.started is True


def test_other_requests_keep_the_client_read_deadline(
    tmp_path: Path, patient_connect: None
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, response_delays={"terminal.get": 30.0}) as server:
        terminal = HcClient(endpoint).terminal_run(["pi"])
        server.request_received.clear()
        client = HcClient(endpoint, timeout=0.05)

        with pytest.raises(HcTransportError, match="timed out") as error:
            client.terminal_get(terminal.address)

        assert type(error.value) is HcTransportError
        assert server.request_received.wait(timeout=10.0)


def test_terminal_keys_past_its_deadline_reports_unknown_delivery(
    tmp_path: Path, patient_connect: None
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, response_delays={"terminal.keys": 30.0}) as server:
        terminal = HcClient(endpoint).terminal_run(["pi"])
        server.request_received.clear()
        client = HcClient(endpoint, timeout=0.05)

        with pytest.raises(HcTransportError, match="timed out") as error:
            client.terminal_keys(terminal.address, ["enter"])

        assert type(error.value) is HcDeliveryUnknownError
        assert server.request_received.wait(timeout=10.0)
        assert server.frames[-1]["method"] == "terminal.keys"


def test_terminal_keys_refuses_a_bare_string_before_connecting(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="sequence of strings"):
        HcClient(tmp_path / "missing.sock").terminal_keys("t1", "enter")


@pytest.mark.parametrize(
    "call",
    [
        lambda client: client.terminal_send("t1", "\ud800"),
        lambda client: client.terminal_keys("t1", ["\ud800"]),
    ],
    ids=["send", "keys"],
)
def test_text_that_cannot_be_encoded_is_refused_before_connecting(
    tmp_path: Path, call
) -> None:
    with pytest.raises(ValueError, match="cannot be encoded") as error:
        call(HcClient(tmp_path / "missing.sock"))

    assert type(error.value) is ValueError


def test_closing_client_interrupts_send_with_unknown_delivery(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(
        endpoint,
        response_delays={"terminal.send": 30.0},
    ) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])
        errors: list[BaseException] = []
        server.request_received.clear()

        def send() -> None:
            try:
                client.terminal_send(terminal.address, "wait for my draft")
            except BaseException as error:
                errors.append(error)

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        assert server.request_received.wait(timeout=10.0)
        client.close()
        sender.join(timeout=10.0)

        assert not sender.is_alive()
        assert len(errors) == 1
        assert isinstance(errors[0], HcDeliveryUnknownError)
        assert "delivery is unknown" in str(errors[0])


def test_losing_hc_connection_reports_unknown_delivery(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, drop_methods={"terminal.send"}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcDeliveryUnknownError, match="delivery is unknown"):
            client.terminal_send(terminal.address, "new message")


def test_terminal_send_connect_failure_is_certain_non_delivery(
    tmp_path: Path,
) -> None:
    client = HcClient(fake_hc_endpoint(tmp_path / "missing.sock"), timeout=0.01)

    with pytest.raises(HcTransportError) as error:
        client.terminal_send("t1", "new message")

    assert not isinstance(error.value, HcDeliveryUnknownError)


def test_terminal_send_on_closed_client_is_certain_non_delivery(
    tmp_path: Path,
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint):
        client = HcClient(endpoint)
        client.close()

        with pytest.raises(HcTransportError, match="client is closed") as error:
            client.terminal_send("t1", "new message")

        assert not isinstance(error.value, HcDeliveryUnknownError)
