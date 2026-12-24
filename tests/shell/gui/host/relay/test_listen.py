"""Decision record (KP-380, 2026-12-11): ``serve --port 0`` must not land on a Fetch bad port.

The kernel hands ``bind(0)`` any port of the host's ephemeral range. On a host
whose range covers a Fetch bad port (6665-6669, 6697, 10080 and others) the host
started and announced a port that browsers refuse, so the GUI did not open
(KP-380). ``_bind_listener`` now binds again while holding the refused listener
open, so the kernel cannot hand the same port back, and fails after
``REFUSED_PORT_ATTEMPTS``. The Contract Mock does the same in
``gui/contract-mock/serve.ts`` (``bindAvoidingRefusedPorts``); one test here
pins both tables to each other, because the tables are copied by hand from the
Fetch standard and are not generated.

The development host's ephemeral range (32768-60999) holds no bad port, so the
loop is driven by an injected bind that returns a scripted port sequence. The
end-to-end cases run ``serve`` in this process with real sockets: the injected
bind binds the first real listener on an explicit bad port, which needs no
privilege, and then lets the kernel choose.

The listener also turns off Nagle's algorithm, and accepted connections inherit
that. asyncio does it only for a socket whose ``proto`` is ``IPPROTO_TCP``, which
these are not; without it Linux held each response for about 40 ms.
"""

from __future__ import annotations

import asyncio
import contextlib
from ipaddress import ip_address
import json
import re
import socket
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from mobe.gui.host import __main__ as host
from tests.shell.gui.host import support
from tests.shell.gui.host import test_process as process

REPOSITORY = Path(__file__).resolve().parents[5]
CONTRACT_MOCK = REPOSITORY / "gui" / "contract-mock" / "serve.ts"
GOOD_PORT = 41234
REFUSED_IN_ORDER = [1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061]


class Listener:
    """A scripted listener: records whether it was closed and what port it reports."""

    def __init__(self, port: int, closed: list[int]) -> None:
        self.port = port
        self._closed = closed

    def getsockname(self) -> tuple:
        return ("127.0.0.1", self.port)

    def close(self) -> None:
        self._closed.append(self.port)


def scripted(ports: Sequence[int], closed: list[int], *, fail_at: int | None = None) -> Callable[..., Listener]:
    """A bind that hands out ``ports`` in order and raises OSError at ``fail_at``."""
    calls: list[int] = []

    def bind(host: str, port: int) -> Listener:
        calls.append(port)
        if fail_at is not None and len(calls) == fail_at:
            raise OSError(98, "Address already in use")
        return Listener(ports[len(calls) - 1], closed)

    bind.calls = calls  # type: ignore[attr-defined]
    return bind


def test_a_free_port_is_taken_as_it_is() -> None:
    closed: list[int] = []
    bind = scripted([GOOD_PORT], closed)
    listener = host._bind_listener("127.0.0.1", 0, bind=bind)
    assert listener.getsockname()[1] == GOOD_PORT
    assert bind.calls == [0] and closed == []


def test_port_zero_that_lands_on_a_bad_port_binds_again_and_holds_the_first() -> None:
    closed: list[int] = []
    bind = scripted([6666, GOOD_PORT], closed)
    listener = host._bind_listener("127.0.0.1", 0, bind=bind)
    assert (listener.getsockname()[1], bind.calls, closed) == (GOOD_PORT, [0, 0], [6666])
    listener.close()
    assert closed == [6666, GOOD_PORT]


def test_the_table_has_the_bad_ports_a_port_zero_bind_can_land_on() -> None:
    """The Fetch list has 82 ports; only those above 1023 can be handed out for port 0."""
    assert sorted(port for port in host.FETCH_REFUSED_PORTS if port >= 1024) == [
        1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
        6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080,
    ]
    assert len(host.FETCH_REFUSED_PORTS) == 82


def test_every_bad_port_above_1023_is_refused() -> None:
    """Each one in turn: the loop holds it and binds again; the next port is accepted."""
    refused = sorted(port for port in host.FETCH_REFUSED_PORTS if port >= 1024)
    assert len(refused) == 19
    for port in refused:
        closed: list[int] = []
        bind = scripted([port, GOOD_PORT], closed)
        listener = host._bind_listener("127.0.0.1", 0, bind=bind)
        assert (bind.calls, listener.getsockname()[1], closed) == ([0, 0], GOOD_PORT, [port]), port


def test_a_fixed_port_is_bound_as_asked_even_when_it_is_a_bad_port() -> None:
    closed: list[int] = []
    bind = scripted([6666], closed)
    listener = host._bind_listener("127.0.0.1", 6666, bind=bind)
    assert (listener.getsockname()[1], bind.calls, closed) == (6666, [6666], [])
    listener.close()
    assert closed == [6666]


def test_the_attempts_are_bounded_and_every_held_listener_is_released() -> None:
    closed: list[int] = []
    bind = scripted([6665] * host.REFUSED_PORT_ATTEMPTS, closed)
    with pytest.raises(host.RefusedPortError):
        host._bind_listener("127.0.0.1", 0, bind=bind)
    assert len(bind.calls) == host.REFUSED_PORT_ATTEMPTS
    assert closed == [6665] * host.REFUSED_PORT_ATTEMPTS


def test_a_listener_held_before_a_failed_bind_is_released() -> None:
    closed: list[int] = []
    bind = scripted([6667, 0], closed, fail_at=2)
    with pytest.raises(OSError):
        host._bind_listener("127.0.0.1", 0, bind=bind)
    assert closed == [6667]


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_an_accepted_connection_sends_small_writes_at_once(address: str) -> None:
    async def accepted_nodelay() -> int:
        seen: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        def accepted(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            connection = writer.get_extra_info("socket")
            seen.set_result(connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
            writer.close()

        listener = host._listen(address, 0)
        async with await asyncio.start_server(accepted, sock=listener):
            _reader, writer = await asyncio.open_connection(address, listener.getsockname()[1])
            try:
                return await asyncio.wait_for(seen, 10)
            finally:
                writer.close()

    assert asyncio.run(accepted_nodelay()) != 0


def _contract_mock_values(name: str) -> list[int]:
    source = CONTRACT_MOCK.read_text(encoding="utf-8")
    match = re.search(rf"(?:export )?const {name}[^=]*=\s*(?:new Set\(\[)?(.*?)\]?[);]", source, re.DOTALL)
    assert match is not None, f"{name} not found in serve.ts"
    return [int(value) for value in re.findall(r"\d+", match.group(1))]


def test_the_bad_port_table_is_the_contract_mock_table() -> None:
    assert sorted(host.FETCH_REFUSED_PORTS) == sorted(_contract_mock_values("FETCH_REFUSED_PORTS"))


def test_the_attempt_limit_is_the_contract_mock_limit() -> None:
    assert host.REFUSED_PORT_ATTEMPTS == _contract_mock_values("REFUSED_PORT_ATTEMPTS")[0]


@contextlib.contextmanager
def _held_then_kernel(held: list[socket.socket], refused: int) -> Iterator[None]:
    """The first bind returns a real listener on ``refused``; later binds are the host's own."""
    real = host._listen
    state = {"first": True}

    def bind(host: str, port: int) -> socket.socket:
        if state["first"]:
            state["first"] = False
            listener = real(host, refused)
            held.append(listener)
            return listener
        assert held and held[0].getsockname()[1] == refused, "the refused listener must still be held"
        with pytest.raises(OSError):
            socket.socket().bind(("127.0.0.1", refused))
        return real(host, port)

    previous = host._LISTEN
    host._LISTEN = bind
    try:
        yield
    finally:
        host._LISTEN = previous


def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOBE_GUI_BACKEND_DRIVER", "daemon")
    monkeypatch.setenv("MOBE_BACKEND_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("MOBE_GUI_UPSTREAM_TOKEN", support.UPSTREAM_TOKEN)
    monkeypatch.setenv("MOBE_GUI_LAUNCH_GRANT", support.GRANT)


def _stop_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop the server once it is serving, so ``serve`` returns as it does on a stop signal."""
    make_server = host._make_server

    def make_and_stop(app: Any, listener: socket.socket, announce: Callable[[], None], **options: Any) -> Any:
        server = make_server(app, listener, announce, **options)
        serve = server.serve

        async def serving(sockets: list[socket.socket] | None = None) -> None:
            async def stop() -> None:
                await asyncio.sleep(0.2)
                server.should_exit = True

            stopper = asyncio.get_running_loop().create_task(stop())
            try:
                await serve(sockets=sockets)
            finally:
                stopper.cancel()

        server.serve = serving
        return server

    monkeypatch.setattr(host, "_make_server", make_and_stop)


@pytest.mark.parametrize(("requested", "redirected"), [("127.0.0.1", None), ("localhost", None), ("localhost", "::1")])
def test_ready_line_reports_a_real_loopback_bind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    requested: str, redirected: str | None,
) -> None:
    _environment(monkeypatch)
    _stop_soon(monkeypatch)
    bound: list[tuple[str, int]] = []

    def bind(address: str, port: int) -> socket.socket:
        listener = host._listen(redirected or address, port)
        actual_host, actual_port = listener.getsockname()[:2]
        if not ip_address(actual_host).is_loopback:
            listener.close()
            pytest.fail(f"actual GUI socket is not loopback: {actual_host}")
        bound.append((actual_host, actual_port))
        return listener

    monkeypatch.setattr(host, "_LISTEN", bind)
    code = host.serve(["serve", "--host", requested, "--port", "0", "--root", str(process.asset_root(tmp_path))])
    assert code == 0
    ready = next(line.removeprefix(host.READY_PREFIX) for line in capsys.readouterr().out.splitlines()
                 if line.startswith(host.READY_PREFIX))
    payload = json.loads(ready)
    actual_host, actual_port = bound[-1]
    assert (payload["host"], payload["port"]) == (actual_host, actual_port)
    url_host = f"[{actual_host}]" if ":" in actual_host else actual_host
    assert payload["url"] == f"http://{url_host}:{actual_port}"


def test_serve_announces_a_port_that_is_not_refused_and_releases_the_held_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Port 0 lands on 6666 first; the host binds again, announces the second port and closes 6666."""
    _environment(monkeypatch)
    _stop_soon(monkeypatch)
    announced: list[int] = []
    original = host._ready_payload

    def payload(config: Any, h: str, port: int, **options: Any) -> dict[str, Any]:
        announced.append(port)
        return original(config, h, port, **options)

    monkeypatch.setattr(host, "_ready_payload", payload)
    held: list[socket.socket] = []
    with _held_then_kernel(held, 6666):
        code = host.serve(["serve", "--port", "0", "--root", str(process.asset_root(tmp_path))])
    assert code == 0
    assert len(announced) == 1 and announced[0] not in host.FETCH_REFUSED_PORTS
    assert held[0].fileno() == -1
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 6666))
        probe.listen(1)


def test_serve_fails_loudly_when_port_zero_keeps_landing_on_refused_ports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _environment(monkeypatch)
    announced: list[int] = []
    monkeypatch.setattr(host, "_ready_payload", lambda *a, **k: announced.append(1))
    real = host._listen
    calls: list[int] = []

    def always_refused(host: str, port: int) -> socket.socket:
        calls.append(port)
        return real(host, REFUSED_IN_ORDER[len(calls) - 1])

    monkeypatch.setattr(host, "_LISTEN", always_refused)
    code = host.serve(["serve", "--port", "0", "--root", str(process.asset_root(tmp_path))])
    assert code == host.EXIT_BIND_FAILED and announced == []
    assert len(calls) == host.REFUSED_PORT_ATTEMPTS
    for port in range(6665, 6670):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
            probe.listen(1)
