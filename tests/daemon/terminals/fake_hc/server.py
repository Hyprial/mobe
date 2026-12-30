"""In-process wire-compatible hc server for daemon unit tests.

Subscription handshake ordering:
- ``events.subscribe`` registers the new ``_Subscription`` and writes the
  subscribe response (and any coalesced ``initial_subscription_event``) under
  a single ``self._lock`` critical section.
- Broadcasters also acquire ``self._lock`` before iterating
  ``self._subscriptions`` and then acquire ``_Subscription.lock`` when writing.
  Holding ``self._lock`` across registration and response write keeps a single
  lock order (``self._lock`` -> ``_Subscription.lock``), guarantees the
  subscribe response is always the first frame on the stream, and ensures no
  broadcast started concurrently with or after the handshake is lost.
- The optional ``before_subscribe_response`` constructor hook is a test seam
  invoked for ``events.subscribe`` after registration and before writing the
  response so tests can deterministically interleave a concurrent broadcast.

Answers after the work is done:
- ``late_errors`` maps a method to an error kind. The method runs first and the
  error is sent instead of its result, as hc does when saving fails after typing.
  The kind is sent as it is, text or not; ``None`` sends an error that names none.
- ``raw_replies`` maps a method to a function from the request id to the exact
  bytes of the reply line, for answers that no correct server would send.

Endpoints:
- On POSIX the server listens on the given socket path. On Windows hc serves a
  raw named pipe, so tests pass their path through ``fake_hc_endpoint``, and a
  pipe name is served by ``raw_pipe`` with hc's own access rule.
- ``server.stop`` ends the subscriptions before it answers, and on a pipe without
  waiting until their events are read. The supervisor asks for the stop on the
  thread that reads the events, so such a wait would hold back the answer.
- ``server.stop`` also removes the socket file, as hc does at an orderly stop.
  ``close`` leaves it, like a core that died.

Programs:
- Each terminal has a ``FakeProgram`` in ``programs``. ``terminal.send`` types into it, and a framed connection shows
  its screen. ``if`` takes "idle" and "working" only, as hc's ``IdleOrWorking`` does.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from collections.abc import Callable, Container, Mapping, Sequence
from typing import Any

from mobe.kernel import hc_core_socket_path, listen_local_ipc
from tests.daemon.terminals.fake_hc.program import FakeProgram, serve_frames

_PIPE_PREFIX = "\\\\.\\pipe\\"
_CORE_SOCKET_PARTS = ("state", "hc", "core", "hc.sock")


def _is_pipe(endpoint: Path) -> bool:
    return str(endpoint).lower().startswith(_PIPE_PREFIX)


def fake_hc_endpoint(path: Path) -> Path:
    """Return where a fake core for ``path`` listens: ``path`` itself on POSIX."""
    if os.name != "nt" or _is_pipe(path):
        return path
    if path.parts[-4:] == _CORE_SOCKET_PARTS:
        return hc_core_socket_path(path.parents[3])
    digest = hashlib.sha256(str(path).encode()).hexdigest()[:12]
    return Path(f"{_PIPE_PREFIX}hc-test-{digest}.sock")


def make_fake_hc_unreachable(endpoint: Path) -> None:
    """Leave ``endpoint`` as a core that died: a dead file, or no pipe at all."""
    if _is_pipe(endpoint):
        from tests.daemon.terminals.fake_hc.raw_pipe import close_listener

        close_listener(str(endpoint))
        return
    endpoint.unlink(missing_ok=True)
    endpoint.write_text("")


def _listen(endpoint: Path) -> Any:
    if _is_pipe(endpoint):
        from tests.daemon.terminals.fake_hc.raw_pipe import RawPipeListener

        return RawPipeListener(str(endpoint))
    return listen_local_ipc(endpoint)


@dataclass
class _FakeTerminal:
    address: str
    name: str | None
    labels: dict[str, str]
    argv: tuple[str, ...]
    cwd: str
    keep: bool
    cols: int
    rows: int
    created_ms: int
    state: str = "live"
    pid: int | None = None
    exit_code: int | None = None
    signal: int | None = None
    reason: str | None = None
    status: dict[str, Any] | None = None
    status_ms: int | None = None
    finished_ms: int | None = None

    def wire(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "name": self.name,
            "labels": dict(self.labels),
            "argv": list(self.argv),
            "cwd": self.cwd,
            "state": self.state,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "signal": self.signal,
            "reason": self.reason,
            "status": dict(self.status) if self.status is not None else None,
            "status_ms": self.status_ms,
            "created_ms": self.created_ms,
            "finished_ms": self.finished_ms,
            "cols": self.cols,
            "rows": self.rows,
        }


@dataclass
class _Subscription:
    stream: Any
    lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, frame: Mapping[str, Any]) -> None:
        self.send_frames(frame)

    def send_frames(self, *frames: Mapping[str, Any]) -> None:
        data = b"".join(
            json.dumps(frame, separators=(",", ":")).encode() + b"\n"
            for frame in frames
        )
        with self.lock:
            self.stream.sendall(data)


class FakeHcServer:
    """A multi-client fake implementing the hc 0.1.22 JSON-RPC surface."""

    def __init__(
        self,
        endpoint: Path,
        *,
        version: str = "0.1.22",
        generation: int = 1,
        holders: Sequence[Mapping[str, Any]] | None = None,
        server_pid: int = 42000,
        error_code: int = -32603,
        heartbeat_interval: float | None = None,
        initial_subscription_event: Mapping[str, Any] | None = None,
        terminal_run_events: Sequence[str] | None = None,
        before_subscribe_response: Callable[[], None] | None = None,
        response_delays: Mapping[str, float] | None = None,
        drop_methods: Container[str] | None = None,
        terminal_send_result: Mapping[str, Any] | None = None,
        late_errors: Mapping[str, Any] | None = None,
        raw_replies: Mapping[str, Callable[[Any], bytes]] | None = None,
    ) -> None:
        self.endpoint = Path(endpoint)
        self.version = version
        self.generation = generation
        self.error_code = error_code
        self.heartbeat_interval = heartbeat_interval
        self.initial_subscription_event = (
            dict(initial_subscription_event)
            if initial_subscription_event is not None
            else None
        )
        self.terminal_run_events = tuple(terminal_run_events or ())
        self._before_subscribe_response = before_subscribe_response
        self._response_delays = dict(response_delays or {})
        self._drop_methods = () if drop_methods is None else drop_methods
        self._terminal_send_result = dict(
            terminal_send_result
            if terminal_send_result is not None
            else {"started": True, "turn": 7, "status": "idle", "future": "ignored"}
        )
        self._late_errors = dict(late_errors or {})
        self._raw_replies = dict(raw_replies or {})
        self._core = {"id": "fake-core-id", "name": "fake-core"}
        self._holders = [dict(holder) for holder in holders or ()]
        self.server_pid = server_pid
        self._listener = _listen(self.endpoint)
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.frames: list[dict[str, Any]] = []
        self.request_received = threading.Event()
        self._terminals: dict[str, _FakeTerminal] = {}
        self._subscriptions: list[_Subscription] = []
        self._workers: list[threading.Thread] = []
        self._seq = 0
        self._next_address = 1
        self.programs: dict[str, FakeProgram] = {}
        self.unsettled: set[str] = set()
        self._next_pid = 41000
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.stopped = False
        self._accept_thread.start()
        self._heartbeat_thread.start()

    def __enter__(self) -> FakeHcServer:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    @property
    def closing(self) -> bool:
        return self._stop.is_set()

    def answer_framed(self, frame: Mapping[str, Any]) -> dict[str, Any] | None:
        """The answer to one request on a framed connection, or None when the connection breaks instead."""
        with self._lock:
            self.frames.append(dict(frame))
        method = frame["method"]
        if self._stop.wait(self._response_delays.get(method, 0.0)) or method in self._drop_methods:
            return None
        if method in self._late_errors:
            return self._late_error(frame.get("id"), self._late_errors[method])
        return self._handle_request(frame, None)[0]

    @property
    def socket_alive(self) -> bool:
        if self._stop.is_set():
            return False
        return self._listener.alive if _is_pipe(self.endpoint) else self.endpoint.exists()

    def close(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._listener.close()
        with self._lock:
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            with suppress(BlockingIOError):
                subscription.stream.close()
        self._accept_thread.join(timeout=5)
        self._heartbeat_thread.join(timeout=5)
        for worker in list(self._workers):
            worker.join(timeout=5)

    def emit_event(
        self,
        event_type: str,
        terminal: str | None,
        data: Mapping[str, Any],
        *,
        seq: int | None = None,
    ) -> int:
        with self._lock:
            if seq is None:
                self._seq += 1
                sequence = self._seq
            else:
                sequence = seq
                self._seq = max(self._seq, sequence)
            frame = {
                "jsonrpc": "2.0",
                "method": "event",
                "params": {
                    "seq": sequence,
                    "terminal": terminal,
                    "type": event_type,
                    "data": dict(data),
                },
            }
            self._broadcast_locked(frame)
            return sequence

    def emit_status(self, terminal: str, status: Mapping[str, Any] | None) -> int:
        with self._lock:
            record = self._require_terminal(terminal)
            before = (record.status or {}).get('state')
            record.status = dict(status) if status is not None else None
            if before != (record.status or {}).get('state'):
                record.status_ms = _now_ms()
        return self.emit_event("status", terminal, {"status": status})

    def emit_missed(self, terminals: Sequence[Any], *, seq: int) -> None:
        with self._lock:
            self._seq = seq
            records = [_record_wire(item) for item in terminals]
            frame = {
                "jsonrpc": "2.0",
                "method": "missed",
                "params": {"seq": seq, "terminals": records},
            }
            self._broadcast_locked(frame)

    def emit_raw(self, line: bytes) -> None:
        with self._lock:
            for subscription in self._subscriptions:
                with subscription.lock:
                    subscription.stream.sendall(line + b"\n")

    def finish_terminal(
        self,
        terminal: str,
        *,
        exit_code: int | None = 0,
        signal: int | None = None,
        reason: str = "exited",
    ) -> None:
        with self._lock:
            record = self._require_terminal(terminal)
            record.state = "finished"
            record.exit_code = exit_code
            record.signal = signal
            record.reason = reason
            record.finished_ms = _now_ms()
            finished_ms = record.finished_ms
        self.emit_event(
            "finished",
            terminal,
            {
                "exit_code": exit_code,
                "signal": signal,
                "reason": reason,
                "finished_ms": finished_ms,
            },
        )

    def lose_holder(self, terminal: str) -> None:
        with self._lock:
            record = self._require_terminal(terminal)
            record.state = "lost"
            record.reason = "holder_lost"
            record.finished_ms = _now_ms()
        self.emit_event("lost", terminal, {"reason": "holder_lost"})

    def simulate_core_restart(self, *, new_version: str | None = None) -> None:
        with self._lock:
            if new_version is not None:
                self.version = new_version
            self._seq = 0
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            with suppress(BlockingIOError):
                subscription.stream.close()

    def _accept_loop(self) -> None:
        self._listener.settimeout(0.05)
        while not self._stop.is_set():
            try:
                stream, _peer = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            worker = threading.Thread(target=self._client_loop, args=(stream,), daemon=True)
            self._workers.append(worker)
            worker.start()

    def _client_loop(self, stream: Any) -> None:
        stream.settimeout(0.1)
        subscription: _Subscription | None = None
        try:
            frame = self._receive_frame(stream)
            if frame is None:
                return
            with self._lock:
                self.frames.append(dict(frame))
            self.request_received.set()
            if frame.get("method") == "events.subscribe":
                subscription = self._handle_subscribe_and_respond(frame, stream)
            else:
                response, subscription = self._handle_request(frame, stream)
                method = frame.get("method")
                if method in self._drop_methods:
                    return
                if method in self._raw_replies:
                    stream.settimeout(5.0)
                    stream.sendall(self._raw_replies[method](frame.get("id")) + b"\n")
                    return
                if method in self._late_errors:
                    response = self._late_error(frame.get("id"), self._late_errors[method])
                delay = self._response_delays.get(str(method), 0.0)
                if delay > 0 and self._stop.wait(delay):
                    return
                self._send_response(stream, response)
                if (response.get("result") or {}).get("framed") is True:
                    serve_frames(self, stream)
            if subscription is None:
                return
            while not self._stop.is_set():
                if self._receive_frame(stream) is None:
                    return
        finally:
            if subscription is not None:
                with self._lock:
                    if subscription in self._subscriptions:
                        self._subscriptions.remove(subscription)
            stream.close()

    def _handle_subscribe_and_respond(
        self, frame: Mapping[str, Any], stream: Any
    ) -> _Subscription | None:
        with self._lock:
            response, subscription = self._handle_request(frame, stream)
            if subscription is None:
                self._send_response(stream, response)
                return None
            try:
                if self._before_subscribe_response is not None:
                    self._before_subscribe_response()
                if self.initial_subscription_event is not None:
                    self._send_initial_subscription_locked(
                        subscription, response, self.initial_subscription_event
                    )
                else:
                    subscription.send(response)
            except BaseException:
                if subscription in self._subscriptions:
                    self._subscriptions.remove(subscription)
                raise
            return subscription

    def _handle_request(self, frame: Mapping[str, Any], stream: Any) -> tuple[dict[str, Any], _Subscription | None]:
        request_id = frame.get("id")
        method = frame.get("method")
        params = frame.get("params", {})
        if not isinstance(method, str) or not isinstance(params, Mapping):
            return self._error(request_id, "invalid_params", "invalid request"), None
        try:
            result, subscription = self._dispatch(method, params, stream)
        except _FakeError as error:
            return self._error(request_id, error.kind, error.message), None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}, subscription

    def _error(self, request_id: Any, kind: str, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {
                "code": self.error_code,
                "message": message,
                "data": {"kind": kind},
            },
        }

    def _late_error(self, request_id: Any, kind: Any) -> dict[str, Any]:
        response = self._error(request_id, "", "the operation may already have completed")
        if kind is None:
            del response["error"]["data"]
        else:
            response["error"]["data"]["kind"] = kind
        return response

    def _dispatch(
        self, method: str, params: Mapping[str, Any], stream: Any
    ) -> tuple[dict[str, Any], _Subscription | None]:
        if method == "hello":
            return {
                "generation": self.generation,
                "version": self.version,
                "core": dict(self._core),
                "framed": params.get("framed") is True,
                "methods": [
                    "hello",
                    "server.status",
                    "server.stop",
                    "terminal.run",
                    "terminal.list",
                    "terminal.get",
                    "terminal.kill",
                    "terminal.rm",
                    "terminal.label",
                    "terminal.read",
                    "terminal.send",
                    "terminal.keys",
                    "terminal.attach",
                    "events.subscribe",
                ],
                "features": ["events"],
            }, None
        if method == "server.status":
            return self._status(), None
        if method == "server.stop":
            return self._server_stop(), None
        if method == "terminal.run":
            return self._terminal_run(params), None
        if method == "terminal.list":
            return self._terminal_list(params), None
        if method == "terminal.get":
            return self._require_terminal(str(params.get("terminal"))).wire(), None
        if method == "terminal.kill":
            terminal = str(params.get("terminal"))
            self._finish(terminal, None, 1, "killed")
            return self._require_terminal(terminal).wire(), None
        if method == "terminal.rm":
            terminal = str(params.get("terminal"))
            with self._lock:
                self._require_terminal(terminal)
                del self._terminals[terminal]
            self.emit_event("removed", terminal, {})
            return {"removed": terminal}, None
        if method == "terminal.label":
            return self._terminal_label(params), None
        if method == "terminal.read":
            self._require_terminal(str(params.get("terminal")))
            return {"text": "", "lines": []}, None
        if method == "terminal.send":
            record = self._require_terminal(str(params.get("terminal")))
            if not isinstance(params.get("text"), str):
                raise _FakeError("invalid_params", "text must be a string")
            if record.state != "live":
                raise _FakeError("finished", f"{record.address} has finished")
            if (record.status or {}).get("state") == "blocked" and params.get("force") is not True:
                raise _FakeError("blocked", f"{record.address} is blocked")
            state, wanted = (record.status or {}).get("state"), params.get("if")
            if wanted not in (None, "idle", "working"):
                raise _FakeError("invalid_params", f"unknown variant {wanted!r}")
            if wanted not in (None, state):
                raise _FakeError("status_mismatch", f"{record.address} is {state}, not {wanted}")
            if record.address in self.unsettled:
                raise _FakeError("unavailable", f"{record.address} is still starting: its output has not settled")
            self.programs[record.address].write(str(params["text"]))
            return dict(self._terminal_send_result), None
        if method == "terminal.attach":
            if stream is not None:
                raise _FakeError("needs_framed", "attach needs a framed connection")
            record = self._require_terminal(str(params.get("terminal")))
            if record.state != "live":
                raise _FakeError("finished", f"{record.address} has finished")
            return {"channel": 1, "terminal": record.wire(), "resize_notifications": False,
                    "automatic_input": True}, None
        if method == "terminal.keys":
            self._require_terminal(str(params.get("terminal")))
            keys = params.get("keys")
            if not isinstance(keys, list) or any(
                not isinstance(item, str) for item in keys
            ):
                raise _FakeError("invalid_params", "keys must be a string list")
            return {"turn": 0, "status": None}, None
        if method == "events.subscribe":
            with self._lock:
                snapshot = self._snapshot_locked(params)
                subscription = _Subscription(stream)
                self._subscriptions.append(subscription)
            return snapshot, subscription
        raise _FakeError("not_found", f"unknown method {method}")

    def _terminal_run(self, params: Mapping[str, Any]) -> dict[str, Any]:
        argv = params.get("argv")
        if not isinstance(argv, list) or any(not isinstance(item, str) for item in argv):
            raise _FakeError("invalid_params", "argv must be a string list")
        env = params.get("env", {})
        labels = params.get("labels", {})
        if not _string_mapping(env) or not _string_mapping(labels):
            raise _FakeError("invalid_params", "env and labels must contain strings")
        name = params.get("name")
        if name is not None and not isinstance(name, str):
            raise _FakeError("invalid_params", "name must be a string")
        with self._lock:
            if name is not None and any(
                item.name == name and item.state == "live" for item in self._terminals.values()
            ):
                raise _FakeError("already_exists", "a live terminal has that name")
            address = f"t{self._next_address}"
            self._next_address += 1
            size = params.get("size")
            size_map = size if isinstance(size, Mapping) else {}
            record = _FakeTerminal(
                address=address,
                name=name,
                labels=dict(labels),
                argv=tuple(argv),
                cwd=str(params.get("cwd", "")),
                keep=bool(params.get("keep", False)),
                cols=int(size_map.get("cols", 120)),
                rows=int(size_map.get("rows", 40)),
                created_ms=_now_ms(),
                pid=self._next_pid,
            )
            self._next_pid += 1
            self._terminals[address] = record
            self.programs[address] = FakeProgram()
            wire = record.wire()
        self.emit_event("created", address, wire)
        for event_type in self.terminal_run_events:
            if event_type == "finished":
                self.finish_terminal(address)
            elif event_type == "lost":
                self.lose_holder(address)
            elif event_type == "removed":
                with self._lock:
                    self._terminals.pop(address, None)
                self.emit_event("removed", address, {})
        return wire

    def _terminal_list(self, params: Mapping[str, Any]) -> dict[str, Any]:
        labels = params.get("labels")
        if labels is not None and not _string_mapping(labels):
            raise _FakeError("invalid_params", "labels must contain strings")
        with self._lock:
            records = [
                item.wire()
                for item in self._terminals.values()
                if labels is None or all(item.labels.get(key) == value for key, value in labels.items())
            ]
        return {"terminals": records, "hidden_finished": 0, "machines": []}

    def _terminal_label(self, params: Mapping[str, Any]) -> dict[str, Any]:
        terminal = str(params.get("terminal"))
        labels = params.get("labels")
        if not _string_mapping(labels):
            raise _FakeError("invalid_params", "labels must contain strings")
        with self._lock:
            record = self._require_terminal(terminal)
            for key, value in labels.items():
                if value == "":
                    record.labels.pop(key, None)
                else:
                    record.labels[key] = value
            wire = record.wire()
        self.emit_event("labels", terminal, {"labels": dict(wire["labels"])})
        return wire

    def _server_stop(self) -> dict[str, Any]:
        with self._lock:
            to_finish = [
                item.address for item in self._terminals.values()
                if item.state == "live" and not item.keep
            ]
        for address in to_finish:
            self._finish(address, None, 1, "server_stop")
        self.stopped = True
        self._stop.set()
        self._listener.close()
        with self._lock:
            subscriptions = list(self._subscriptions)
            self._subscriptions.clear()
        for subscription in subscriptions:
            if _is_pipe(self.endpoint):
                subscription.stream.abort()
            else:
                with suppress(BlockingIOError):
                    subscription.stream.close()
        if not _is_pipe(self.endpoint):
            self.endpoint.unlink(missing_ok=True)
        return {"stopped": True}

    def _finish(self, address: str, exit_code: int | None, signal: int | None, reason: str) -> None:
        with self._lock:
            record = self._require_terminal(address)
            record.state = "finished"
            record.exit_code = exit_code
            record.signal = signal
            record.reason = reason
            record.finished_ms = _now_ms()
            finished_ms = record.finished_ms
        self.emit_event(
            "finished",
            address,
            {"exit_code": exit_code, "signal": signal, "reason": reason, "finished_ms": finished_ms},
        )

    def _status(self) -> dict[str, Any]:
        with self._lock:
            live = sum(item.state == "live" for item in self._terminals.values())
            finished = sum(item.state != "live" for item in self._terminals.values())
            return {
                "core": dict(self._core),
                "version": self.version,
                "generation": self.generation,
                "pid": self.server_pid,
                "uptime_ms": 1000,
                "holder": None,
                "holders": [dict(holder) for holder in self._holders],
                "live": live,
                "finished": finished,
                "installed_by": None,
            }

    def _snapshot_locked(self, params: Mapping[str, Any]) -> dict[str, Any]:
        labels = params.get("labels")
        records = [
            item.wire()
            for item in self._terminals.values()
            if labels is None or all(item.labels.get(key) == value for key, value in labels.items())
        ]
        return {"seq": self._seq, "channel": None, "terminals": records}

    def _require_terminal(self, address: str) -> _FakeTerminal:
        record = self._terminals.get(address)
        if record is None:
            raise _FakeError("not_found", f"terminal {address} was not found")
        return record

    def _broadcast_locked(self, frame: Mapping[str, Any]) -> None:
        dead: list[_Subscription] = []
        for subscription in self._subscriptions:
            try:
                subscription.send(frame)
            except OSError:
                dead.append(subscription)
        for subscription in dead:
            if subscription in self._subscriptions:
                self._subscriptions.remove(subscription)

    def _send_response(self, stream: Any, response: Mapping[str, Any]) -> None:
        stream.sendall(json.dumps(response, separators=(",", ":")).encode() + b"\n")

    def _send_initial_subscription_locked(
        self,
        subscription: _Subscription,
        response: Mapping[str, Any],
        initial_event: Mapping[str, Any],
    ) -> None:
        self._seq += 1
        event = {
            "jsonrpc": "2.0",
            "method": "event",
            "params": {
                "seq": self._seq,
                "terminal": initial_event.get("terminal"),
                "type": initial_event.get("type"),
                "data": initial_event.get("data", {}),
            },
        }
        subscription.send_frames(response, event)

    def _receive_frame(self, stream: Any) -> Mapping[str, Any] | None:
        buffer = bytearray()
        while not self._stop.is_set():
            try:
                chunk = stream.recv(64 * 1024)
            except TimeoutError:
                continue
            except OSError:
                return None
            if not chunk:
                return None
            buffer.extend(chunk)
            newline = buffer.find(b"\n")
            if newline >= 0:
                value = json.loads(buffer[:newline])
                return value if isinstance(value, Mapping) else None
        return None

    def _heartbeat_loop(self) -> None:
        if self.heartbeat_interval is None:
            return
        while not self._stop.wait(self.heartbeat_interval):
            with self._lock:
                self._broadcast_locked(
                    {"jsonrpc": "2.0", "method": "heartbeat", "params": {"seq": self._seq}}
                )


@dataclass(frozen=True)
class _FakeError(Exception):
    kind: str
    message: str


def _now_ms() -> int:
    return int(time.time() * 1000)


def _string_mapping(value: Any) -> bool:
    return isinstance(value, Mapping) and all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    )


def _record_wire(value: Any) -> dict[str, Any]:
    if isinstance(value, _FakeTerminal):
        return value.wire()
    if isinstance(value, Mapping):
        return dict(value)
    return {
        "address": value.address,
        "name": value.name,
        "labels": dict(value.labels),
        "argv": list(value.argv),
        "cwd": value.cwd,
        "state": value.state,
        "pid": value.pid,
        "exit_code": value.exit_code,
        "signal": value.signal,
        "reason": value.reason,
        "status": value.status,
        "status_ms": value.status_ms,
        "created_ms": value.created_ms,
        "finished_ms": value.finished_ms,
        "cols": value.cols,
        "rows": value.rows,
    }
