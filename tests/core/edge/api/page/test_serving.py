"""Page windows on the full daemon's client code, over real local sockets.

Only the domain call (``_timed_handle``) and the readiness of the catalog are stand-ins.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from mobe.core.edge.api.ipc import server as server_module
from mobe.kernel import LocalIpcPeer, PageMethod, daemon_request_declarations, daemon_request_examples

OWNER = "owner@example.test"
METHODS = PageMethod.from_catalog(
    [{**entry, "state": "available", "callable": True, "reason": None} for entry in daemon_request_declarations()]
)[0]


def _readable() -> tuple[str, dict[str, Any], Any]:
    for name, rows in sorted(daemon_request_examples().items()):
        method = METHODS.get(name)
        if method is None or method.mode != "unary" or method.mutates or method.binding["identity"]["mode"] != "none":
            continue
        for row in rows:
            if row.get("params") == {} and isinstance(row.get("result"), dict):
                return name, {}, row["result"]
    raise AssertionError("no plain read among the page's methods")


READ, PARAMS, RESULT = _readable()


class Daemon(server_module._IpcServerMixin):
    def __init__(self) -> None:
        self._ipc_clients_lock = threading.Lock()
        self._ipc_closing = self._ipc_force_closing = False
        self._ipc_client_slots = threading.BoundedSemaphore(server_module._IPC_MAX_CLIENTS)
        self._ipc_clients: set[Any] = set()
        self._ipc_clients_high_water = 0
        self._ipc_client_states: dict[Any, Any] = {}
        self._ipc_client_threads: set[threading.Thread] = set()
        self._ipc_peer = threading.local()
        self.stop_event = threading.Event()
        self.owner = OWNER
        self.epoch = "e1"
        self.restored = True
        self._restore_thread: threading.Thread | None = None
        self._restore_error: BaseException | None = None
        self.calls: list[str] = []
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.opened: list[socket.socket] = []

    def _page_catalog(self):
        return METHODS

    def is_restore_complete(self) -> bool:
        return self.restored

    def _timed_handle(self, method, params, **_kwargs):
        self.calls.append(method)
        self.entered.set()
        self.gate.wait(10)
        return RESULT

    def _log(self, *_args, **_fields) -> None:
        return None

    def connect(self, uid: int | None = None) -> socket.socket:
        server, client = socket.socketpair()
        client.settimeout(5)
        self.opened.append(client)
        self._start_ipc_client(server, LocalIpcPeer(pid=os.getpid(), uid=os.getuid() if uid is None else uid, same_user_enforced=False))
        return client

    def ask(self, request: dict[str, Any], client: socket.socket | None = None) -> dict[str, Any]:
        client = client or self.connect()
        client.sendall(json.dumps(request).encode() + b"\n")
        return read(client)

    def window(self, name: str = "a") -> tuple[socket.socket, dict[str, Any]]:
        client = self.connect()
        return client, self.ask(opening(name), client)


def read(client: socket.socket) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        chunk = client.recv(65536)
        if not chunk:
            break
        data.extend(chunk)
    return json.loads(data) if data else {}


def opening(name: str, **extra: Any) -> dict[str, Any]:
    return {"version": 1, "id": "open", "method": "page.open",
            "params": {"compat": 1, "appVersion": "1", "window": name}, **extra}


def reading(session: Any, **extra: Any) -> dict[str, Any]:
    return {"version": 2, "id": "r", "method": READ, "params": PARAMS, "page": session, **extra}


def eventually(check) -> None:
    deadline = time.monotonic() + 5
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.fixture
def daemon() -> Iterator[Daemon]:
    owner = Daemon()
    yield owner
    owner.gate.set()
    owner.stop_event.set()
    for client in owner.opened:
        client.close()
    for thread in tuple(owner._ipc_client_threads):
        thread.join(5)
    assert not owner._ipc_client_threads


def test_a_window_opens_and_its_calls_are_answered(daemon: Daemon) -> None:
    _client, reply = daemon.window()
    result = reply["result"]
    assert (reply["version"], result["phase"], result["owner"], result["compat"]) == (1, "serving", OWNER, 1)
    answer = daemon.ask(reading(result["session"]))
    assert answer["version"] == 2 and "error" not in answer, answer
    assert daemon.calls == [READ]


@pytest.mark.parametrize("session", ["unknown", "", None, 7, [], {}])
def test_a_call_without_a_live_session_never_runs(daemon: Daemon, session: Any) -> None:
    assert daemon.ask(reading(session))["error"]["code"] == "PAGE_SESSION_ENDED"
    assert daemon.calls == []


def test_a_malformed_page_request_never_runs(daemon: Daemon) -> None:
    session = daemon.window()[1]["result"]["session"]
    for request, code in (
        (reading(session, version=1), "VERSION_MISMATCH"),
        (reading(session, version=True), "VERSION_MISMATCH"),
        (reading(session, actor="someone"), "INVALID_ARGUMENT"),
        (reading(session, method=None), "INVALID_ARGUMENT"),
        (reading(session, params=[]), "INVALID_ARGUMENT"),
        (opening("b", page=session), "INVALID_ARGUMENT"),
        (opening("b", version=2), "VERSION_MISMATCH"),
    ):
        assert daemon.ask(request)["error"]["code"] == code, request
    assert daemon.calls == []


def test_another_user_can_neither_open_nor_call(daemon: Daemon) -> None:
    session = daemon.window()[1]["result"]["session"]
    for request in (opening("b"), reading(session)):
        assert daemon.ask(request, daemon.connect(uid=os.getuid() + 1))["error"]["code"] == "CALLER_NOT_AUTHORIZED"
    assert daemon.calls == []


def test_closing_the_window_ends_its_session(daemon: Daemon) -> None:
    client, reply = daemon.window()
    client.close()
    eventually(lambda: daemon.ask(reading(reply["result"]["session"])).get("error", {}).get("code") == "PAGE_SESSION_ENDED")


def test_open_windows_leave_every_ordinary_slot_free(daemon: Daemon) -> None:
    replies = [daemon.window(f"w{number}")[1] for number in range(32)]
    assert all("result" in reply for reply in replies)
    assert daemon.window("one-more")[1]["error"]["code"] == "PAGE_SESSION_LIMIT"
    eventually(lambda: daemon._ipc_client_status()["active"] == 0)
    daemon.gate.clear()
    plain = {"version": 1, "id": "cli", "method": READ, "params": {}}
    clients = [daemon.connect() for _ in range(server_module._IPC_MAX_CLIENTS)]
    for client in clients:
        client.sendall(json.dumps(plain).encode() + b"\n")
    eventually(lambda: len(daemon.calls) == len(clients))
    assert daemon._ipc_client_status()["active"] == server_module._IPC_MAX_CLIENTS
    assert daemon.connect().recv(1) == b""
    daemon.gate.set()
    assert all("result" in read(client) for client in clients)
    assert "result" in daemon.ask(reading(replies[0]["result"]["session"]))


def test_closed_windows_do_not_change_the_number_of_slots(daemon: Daemon) -> None:
    for number in range(80):
        client, reply = daemon.window(f"w{number}")
        assert "result" in reply
        client.close()
        eventually(lambda: not daemon._ipc_clients)
    taken = 0
    while daemon._ipc_client_slots.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        daemon._ipc_client_slots.release()
    assert taken == server_module._IPC_MAX_CLIENTS


def test_an_admitted_call_answers_before_its_window_is_closed(daemon: Daemon) -> None:
    client, reply = daemon.window()
    daemon.gate.clear()
    caller = daemon.connect()
    caller.sendall(json.dumps(reading(reply["result"]["session"])).encode() + b"\n")
    assert daemon.entered.wait(5)
    table = daemon._page_table()
    table.end(table._sessions[reply["result"]["session"]])
    client.settimeout(1.5)
    with pytest.raises(TimeoutError):
        client.recv(1)
    daemon.gate.set()
    assert "result" in read(caller)
    client.settimeout(5)
    assert client.recv(1) == b""


def test_stopping_does_not_wait_long_for_idle_windows(daemon: Daemon) -> None:
    for number in range(32):
        daemon.window(f"w{number}")
    started = time.monotonic()
    daemon.stop_event.set()
    daemon._close_ipc_clients()
    print(f"closed 32 windows in {time.monotonic() - started:.2f}s")
    assert time.monotonic() - started < 3


@pytest.fixture
def real_catalog(daemon: Daemon, monkeypatch: pytest.MonkeyPatch) -> Daemon:
    from mobe.core.edge.api.request_catalog.daemon import catalog

    monkeypatch.setattr(catalog, "READINESS_PROBES", {name: lambda _app: True for name in catalog.READINESS_PROBES})
    monkeypatch.setattr(Daemon, "_page_catalog", server_module.PageServingMixin._page_catalog)
    monkeypatch.setattr(Daemon, "has_onboarding_host", True, raising=False)
    return daemon


def test_the_page_follows_the_state_of_the_daemon(real_catalog: Daemon) -> None:
    daemon = real_catalog
    session = daemon.window()[1]["result"]["session"]
    assert "result" in daemon.ask(reading(session))
    first = daemon._page_catalog()
    assert daemon._page_catalog() is first
    daemon.restored = False
    assert daemon.ask(reading(session))["error"]["code"] == "DAEMON_NOT_READY"
    daemon.restored = True
    assert "result" in daemon.ask(reading(session))
    assert daemon.calls == [READ, READ]


def test_the_page_reaches_the_exposed_methods_and_no_other(real_catalog: Daemon) -> None:
    from mobe.core.edge.api.request_catalog.daemon.declared import declared_only_names

    exposed = {entry["name"] for entry in daemon_request_declarations() if entry["httpExposed"]}
    names = set(real_catalog._page_catalog())
    assert names and names == exposed - declared_only_names()
    for name in ("onboarding.initialize", "onboarding.device.ensure"):
        assert not real_catalog._page_catalog()[name].ready


def _listed(daemon: Daemon, session: str) -> dict[str, Any]:
    reply = daemon.ask({"version": 2, "id": "m", "method": "page.methods", "params": {}, "page": session})
    return reply["result"]


def test_the_list_settles_by_itself_after_the_restore(real_catalog: Daemon) -> None:
    daemon = real_catalog
    daemon.restored = False
    session = daemon.window()[1]["result"]["session"]
    before = _listed(daemon, session)
    row = next(item for item in before["methods"] if item["name"] == READ)
    assert (before["settling"], row["callable"], row["reason"]) == (True, False, "RESTORE_IN_PROGRESS")
    daemon.restored = True
    after = _listed(daemon, session)
    assert after["settling"] is False
    assert next(item for item in after["methods"] if item["name"] == READ)["callable"] is True
    assert before["catalogDigest"] != after["catalogDigest"] == _listed(daemon, session)["catalogDigest"]
    assert (after["phase"], after["daemonEpoch"]) == ("serving", "e1")
    assert daemon.calls == []


def test_methods_that_never_become_ready_do_not_make_the_window_ask_again(
    real_catalog: Daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.edge.api.request_catalog.daemon import catalog
    from mobe.core.edge.api.request_catalog.daemon.declared import declared_only_names

    monkeypatch.setattr(catalog, "READINESS_PROBES", {name: lambda _app: False for name in catalog.READINESS_PROBES})
    listed = _listed(real_catalog, real_catalog.window()[1]["result"]["session"])
    waiting = {item["reason"] for item in listed["methods"] if not item["callable"]}
    assert waiting == {"BOOTSTRAP_ONLY", "SERVICE_NOT_READY", "PAGE_STREAM_UNAVAILABLE"}
    assert listed["settling"] is False
    assert not {item["name"] for item in listed["methods"]} & declared_only_names()


def test_the_list_is_what_the_page_needs_to_start(real_catalog: Daemon) -> None:
    listed = _listed(real_catalog, real_catalog.window()[1]["result"]["session"])
    names = [item["name"] for item in listed["methods"]]
    assert names == sorted(set(names)) and listed["catalogDigest"].startswith("sha256:")
    for item in listed["methods"]:
        assert type(item["callable"]) is bool and type(item["mutates"]) is bool and item["state"].strip()
        assert item.get("mode", "server-stream") == "server-stream"
    streams = [item for item in listed["methods"] if "mode" in item]
    assert streams and not any(item["callable"] for item in streams)
    refused = real_catalog.ask({"version": 2, "id": "m", "method": "page.methods", "params": {"x": 1},
                                "page": real_catalog.window("b")[1]["result"]["session"]})
    assert refused["error"]["code"] == "INVALID_ARGUMENT"


def test_a_restore_that_will_not_finish_stops_the_asking_and_says_why(
    real_catalog: Daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.core.edge.api.ipc.page import serving

    daemon, release = real_catalog, threading.Event()
    daemon.restored = False
    daemon._restore_thread = worker = threading.Thread(target=release.wait, daemon=True)
    worker.start()
    daemon._restore_started_at = time.monotonic()
    session = daemon.window()[1]["result"]["session"]

    def seen() -> tuple[bool, str | None]:
        listed = _listed(daemon, session)
        return listed["settling"], listed["problem"]

    try:
        assert seen() == (True, None)
        monkeypatch.setattr(serving, "RESTORE_STALL_SECONDS", 0.0)
        assert seen() == (False, "RESTORE_STALLED")
        daemon.restored = True
        assert seen() == (False, None)
        daemon.restored = False
        daemon._restore_error = RuntimeError("private detail")
        assert seen() == (False, "RESTORE_FAILED")
        daemon._restore_error = None
    finally:
        release.set()
        worker.join(5)
    assert seen() == (False, "RESTORE_FAILED")


def test_the_stall_limit_is_the_wait_of_the_command_line() -> None:
    from mobe.core.edge.api.ipc.page.serving import RESTORE_STALL_SECONDS
    from mobe.kernel.impl.ipc import client

    assert RESTORE_STALL_SECONDS == client._RESTORE_WAIT_DEFAULT_SECONDS


@pytest.mark.parametrize("key", [b'"page"', b'"\\u0070age"', b'"p\\u0061ge"'])
@pytest.mark.parametrize("version", [1, 2])
def test_no_spelling_of_the_page_field_reaches_the_ordinary_entry(daemon: Daemon, key: bytes, version: int) -> None:
    client = daemon.connect()
    client.sendall(b'{"version":%d,"id":"x","method":"agent.create","params":{},%s:"nobody"}\n' % (version, key))
    assert read(client)["error"]["code"] == ("VERSION_MISMATCH" if version == 1 else "PAGE_SESSION_ENDED")
    assert daemon.calls == []


def test_a_failure_outside_the_method_says_nothing_about_the_inside(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = daemon.window()[1]["result"]["session"]

    def broken() -> None:
        raise RuntimeError("secret /path")

    monkeypatch.setattr(daemon, "_page_catalog", broken)
    assert daemon.ask(reading(session))["error"] == {
        "code": "DAEMON_ERROR", "message": "the daemon did not return a usable result"}


def test_every_method_listed_as_callable_can_be_called(real_catalog: Daemon) -> None:
    session = real_catalog.window()[1]["result"]["session"]
    names = [item["name"] for item in _listed(real_catalog, session)["methods"] if item["callable"]]
    assert names
    for name in names:
        reply = real_catalog.ask({"version": 2, "id": "c", "method": name, "params": {}, "page": session})
        assert reply.get("error", {}).get("code") not in {"METHOD_NOT_FOUND", "DAEMON_NOT_READY"}, name


def test_a_restore_that_finishes_while_it_is_looked_at_is_no_failure(daemon: Daemon) -> None:
    class Finishing:
        def is_alive(self) -> bool:
            daemon.restored = True
            return False

    daemon.restored = False
    daemon._restore_thread = Finishing()  # type: ignore[assignment]
    assert daemon._restore_problem() is None


def test_a_subscription_with_the_page_field_does_not_reach_the_ordinary_stream(daemon: Daemon) -> None:
    reply = daemon.ask({"version": 1, "id": "s", "method": "daemon.subscribe", "params": {}, "page": "nobody"})
    assert reply["error"]["code"] == "VERSION_MISMATCH"
