"""One look at a terminal over hc's framed connection."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from mobe.core.app.terminals.client import HcClient, HcDeliveryUnknownError, HcRpcError, HcTransportError
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint


@pytest.fixture
def hc(tmp_path: Path):
    endpoint = fake_hc_endpoint(tmp_path / "hc.sock")
    dropped: set[str] = set()
    with FakeHcServer(endpoint, drop_methods=dropped, response_delays={"terminal.send": 1.0}) as server:
        yield server, HcClient(endpoint), dropped


def test_a_look_has_the_state_and_the_screen_and_only_watches(hc) -> None:
    server, client, _ = hc
    terminal = client.terminal_run(["claude"])
    server.emit_status(terminal.address, {"state": "done"})
    server.programs[terminal.address].add("x" * 40_000)
    record, paint = client.terminal_screen(terminal.address)
    assert record.status.state == "done" and paint == server.programs[terminal.address].paint()
    attach = next(frame["params"] for frame in server.frames if frame["method"] == "terminal.attach")
    assert attach == {"terminal": terminal.address, "observe": True, "cols": 0, "rows": 0}


def test_a_terminal_that_ended_or_a_broken_connection_is_an_error(hc) -> None:
    server, client, dropped = hc
    terminal = client.terminal_run(["claude"])
    dropped.add("terminal.attach")
    with pytest.raises(HcTransportError):
        client.terminal_screen(terminal.address)
    dropped.clear()
    server.finish_terminal(terminal.address)
    with pytest.raises(HcRpcError) as error:
        client.terminal_screen(terminal.address)
    assert error.value.kind == "finished"
    client.close()
    with pytest.raises(HcTransportError):
        client.terminal_screen(terminal.address)


def test_a_send_with_a_time_limit_ends_its_connection(hc) -> None:
    """hc gives up a send that it still holds back when the connection closes (server.rs, input.rs)."""
    server, client, _ = hc
    terminal = client.terminal_run(["claude"])
    started = time.monotonic()
    with pytest.raises(HcDeliveryUnknownError):
        client.terminal_send(terminal.address, "text", timeout=0.2)
    assert time.monotonic() - started < 0.9
