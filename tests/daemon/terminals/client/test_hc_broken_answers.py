"""What a caller may conclude from an hc error or an answer that is not valid.

"Not sent" is reported only when it is certain. Every test compares the exact
class, because all client errors share ``HcTransportError`` as their base.
A broken answer carries the real request id unless the id is what is broken, so
that the check for another request's answer cannot hide the case under test.
The supervisor test uses a short home, because the socket path must fit the
local IPC limit.
"""

from collections.abc import Callable
from pathlib import Path
import time

import pytest

from mobe.core.app.terminals.acquisition.lock import HcLock, HcTargetSpec
from mobe.core.app.terminals.client.events import HcEventSubscription
from mobe.core.app.terminals.client.protocol import (
    HcDeliveryUnknownError,
    HcRpcError,
    HcTransportError,
)
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint

_DEPTH = 200_000
_TYPING = {
    "terminal.send": lambda client, terminal: client.terminal_send(terminal, "new message"),
    "terminal.keys": lambda client, terminal: client.terminal_keys(terminal, ["enter"]),
}
_BROKEN: dict[str, Callable[[int], bytes]] = {
    "bad_json": lambda _id: b'{"id":',
    "bad_utf8": lambda i: b'{"id":%d,"result":{"status":"\xff"}}' % i,
    "huge_number": lambda i: b'{"id":%d,"result":{"turn":%s}}' % (i, b"9" * 5000),
    "deep_nesting": lambda i: b'{"id":%d,"result":%s%s}' % (i, b"[" * _DEPTH, b"]" * _DEPTH),
    "error_null": lambda i: b'{"id":%d,"error":null}' % i,
    "error_text": lambda i: b'{"id":%d,"error":"failed"}' % i,
    "other_id": lambda i: b'{"id":%d,"result":{}}' % (i + 1),
    "no_result": lambda i: b'{"id":%d}' % i,
    "result_list": lambda i: b'{"id":%d,"result":[]}' % i,
}
_BAD_EVENT_LINES = {
    "bad_json": b'{"method":',
    "bad_utf8": b'{"method":"event","params":{"type":"\xff"}}',
    "huge_number": b'{"method":"event","params":{"seq":%s}}' % (b"9" * 5000),
    "deep_nesting": b'{"method":"event","params":%s%s}' % (b"[" * _DEPTH, b"]" * _DEPTH),
    "missed_seq_null": b'{"method":"missed","params":{"seq":null,"terminals":[]}}',
    "missed_seq_text": b'{"method":"missed","params":{"seq":"x","terminals":[]}}',
    "missed_seq_infinite": b'{"method":"missed","params":{"seq":1e999,"terminals":[]}}',
}


@pytest.mark.parametrize("kind", ["unavailable", "internal", None])
@pytest.mark.parametrize("method", _TYPING)
def test_errors_hc_can_raise_after_typing_mean_unknown_delivery(
    tmp_path: Path, method: str, kind: str | None
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, late_errors={method: kind}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError, match="delivery is unknown") as error:
            _TYPING[method](client, terminal.address)

        assert type(error.value) is HcDeliveryUnknownError
        assert type(error.value.__cause__) is HcRpcError
        assert error.value.__cause__.kind == (kind or "internal")


@pytest.mark.parametrize(
    "kind",
    ["a_newer_kind", "cancelled", "config", None, ["blocked"], {"kind": "blocked"}, 7],
    ids=["newer", "cancelled", "config", "missing", "list", "object", "number"],
)
@pytest.mark.parametrize("method", _TYPING)
def test_errors_not_listed_as_refusals_mean_unknown_delivery(
    tmp_path: Path, method: str, kind: object
) -> None:
    """The numeric code says "invalid params", which must not stand in for a kind."""
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, error_code=-32602, late_errors={method: kind}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError, match="delivery is unknown") as error:
            _TYPING[method](client, terminal.address)

        assert type(error.value) is HcDeliveryUnknownError
        assert type(error.value.__cause__) is HcRpcError


@pytest.mark.parametrize(
    "kind",
    [
        "blocked",
        "finished",
        "invalid_params",
        "machine_unknown",
        "not_found",
        "status_mismatch",
    ],
)
@pytest.mark.parametrize("method", _TYPING)
def test_errors_hc_raises_before_typing_stay_refusals(
    tmp_path: Path, method: str, kind: str
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, late_errors={method: kind}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError) as error:
            _TYPING[method](client, terminal.address)

        assert type(error.value) is HcRpcError
        assert error.value.kind == kind


def test_unavailable_stays_an_hc_error_for_a_request_that_types_nothing(
    tmp_path: Path,
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, late_errors={"terminal.kill": "unavailable"}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError) as error:
            client.terminal_kill(terminal.address)

        assert type(error.value) is HcRpcError
        assert error.value.kind == "unavailable"


@pytest.mark.parametrize("case", _BROKEN)
@pytest.mark.parametrize("method", _TYPING)
def test_broken_answer_after_typing_means_unknown_delivery(
    tmp_path: Path, method: str, case: str
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, raw_replies={method: _BROKEN[case]}) as server:
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError, match="delivery is unknown") as error:
            _TYPING[method](client, terminal.address)

        assert type(error.value) is HcDeliveryUnknownError
        assert type(error.value.__cause__) is HcTransportError
        assert "closed the connection" not in str(error.value)
        assert server.frames[-1]["method"] == method


@pytest.mark.parametrize("case", _BROKEN)
def test_broken_answer_to_another_request_is_a_transport_error(
    tmp_path: Path, case: str
) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, raw_replies={"terminal.get": _BROKEN[case]}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError) as error:
            client.terminal_get(terminal.address)

        assert type(error.value) is HcTransportError


def test_losing_the_connection_after_keys_means_unknown_delivery(tmp_path: Path) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint, drop_methods={"terminal.keys"}):
        client = HcClient(endpoint)
        terminal = client.terminal_run(["pi"])

        with pytest.raises(HcTransportError) as error:
            client.terminal_keys(terminal.address, ["enter"])

        assert type(error.value) is HcDeliveryUnknownError


@pytest.mark.parametrize("case", _BAD_EVENT_LINES)
def test_bad_event_line_is_a_transport_error(tmp_path: Path, case: str) -> None:
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    with FakeHcServer(endpoint):
        subscription = HcEventSubscription(HcClient(endpoint), read_timeout=5.0)
        try:
            subscription._buffer.extend(_BAD_EVENT_LINES[case] + b"\n")

            with pytest.raises(HcTransportError) as error:
                subscription.next_event()

            assert type(error.value) is HcTransportError
        finally:
            subscription.close()


@pytest.mark.parametrize("case", ["bad_utf8", "missed_seq_null"])
def test_event_thread_subscribes_again_after_a_bad_line(
    tmp_path_factory: pytest.TempPathFactory, case: str
) -> None:
    home = tmp_path_factory.mktemp("hc")
    endpoint = fake_hc_endpoint(home / "state" / "hc" / "core" / "hc.sock")
    lock = HcLock(
        version="0.1.22",
        generation=1,
        targets={"linux-x86_64": HcTargetSpec("https://example.test/hc", "0" * 64, 1)},
    )
    with FakeHcServer(endpoint) as server:
        supervisor = PrivateCoreSupervisor(
            home, lock=lock, active_launch_rows=[{"agent_id": "a1", "member": "m1"}]
        )
        try:
            supervisor.ensure_running_and_run_terminal(
                ["pi"], agent_id="a1", member="m1", role="tui", spec_digest="d1"
            )
            before = _subscriptions(server)
            assert before >= 1

            server.emit_raw(_BAD_EVENT_LINES[case])

            deadline = time.monotonic() + 10.0
            while _subscriptions(server) == before and time.monotonic() < deadline:
                time.sleep(0.01)
            assert _subscriptions(server) == before + 1
        finally:
            supervisor.close_for_daemon_shutdown()


def _subscriptions(server: FakeHcServer) -> int:
    return sum(frame["method"] == "events.subscribe" for frame in list(server.frames))
