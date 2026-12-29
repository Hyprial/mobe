"""Fake Codex app-server over a Unix socket, plus a carrier-level daemon stub.

The fake speaks the real transport (RFC 6455 over ``unix://``) so tests exercise
the production connection, request and notification paths. It is a protocol
fixture, never a model: it answers app-server RPC and sends notifications when a
test asks it to.

Decisions (S9): the Codex carrier runs in member mode only, so every carrier
test builds it through ``member_carrier`` with two doubles.
``MemberReports`` stands in for the member relay where its own semantics are
not under test (the pattern of ``tests/daemon/channels/member_rig.py``): it
records each private report and answers from a script or from defaults.
``SubmissionPort`` stands in for the bound inbox submission ledger; ``seed``
writes the ledger row a restarted carrier needs to keep a cached delivery.
"""
from __future__ import annotations
from tests.support.actor_hosts import module_actor_host_registry

import asyncio
import json
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import websockets
from websockets.exceptions import ConnectionClosed

from mobe.core.edge.adapters.harness.codex import carrier as adapter
from mobe.core.edge.adapters.harness.codex.transport import open_app_server_connection
from mobe.core.runtime.harness import MemberCarrierBinding

THREAD_ID = "thread-whole-terminal"
ACTOR = "agent:op:node-1:codex-whole-terminal"
HELLO = "agent.member.carrier.hello"


class FakeAppServer:
    """One in-process app-server; tests drive notifications explicitly."""

    def __init__(self, socket_path: Path, *, thread_id: str = THREAD_ID, cwd: Path | None = None) -> None:
        self.cwd = cwd
        self.socket_path = Path(socket_path)
        self.thread_id = thread_id
        self.open_turn: str | None = None
        self.turns: list[dict[str, object]] = []
        self.requests: list[tuple[str, dict[str, object]]] = []
        self.start_request_ids: list[object] = []
        self.clients: set[object] = set()
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: object | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        #: Emit a native turn/started before answering turn/start, so a client
        #: that starts the turn is raced by its own notification.
        self.emit_native_events = False
        #: optional hook: called on the server thread for turn/start requests.
        self.on_turn_start: Callable[[str], None] | None = None

    def start(self) -> Path:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self._server is not None:
                return self.socket_path
            time.sleep(0.01)
        raise TimeoutError("fake app-server did not start")

    def stop(self) -> None:
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        self._thread.join(timeout=10.0)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)

        async def serve() -> None:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            self.socket_path.unlink(missing_ok=True)
            self._server = await websockets.serve(
                self._handle, unix=True, path=str(self.socket_path)
            )

        loop.run_until_complete(serve())
        loop.run_forever()
        server = self._server
        self._server = None
        try:
            if server is not None:
                server.close(close_connections=True)
                loop.run_until_complete(server.wait_closed())
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()

    async def _handle(self, socket: object) -> None:
        with self._lock:
            self.clients.add(socket)
        try:
            async for raw in socket:  # type: ignore[attr-defined]
                message = json.loads(raw)
                await self._dispatch(socket, message)
        finally:
            with self._lock:
                self.clients.discard(socket)

    async def _dispatch(self, socket: object, message: dict[str, object]) -> None:
        method = message.get("method")
        identifier = message.get("id")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        with self._lock:
            if isinstance(method, str):
                self.requests.append((method, params))
                if method == 'turn/start':
                    self.start_request_ids.append(identifier)
        if identifier is None:
            return
        result = self._result(method, params)
        if method == "turn/start" and self.emit_native_events:
            turn = result["turn"]
            await self._broadcast(json.dumps({
                "method": "turn/started",
                "params": {"threadId": self.thread_id, "turn": turn},
            }))
        await socket.send(json.dumps({"id": identifier, "result": result}))

    def thread_payload(self) -> dict[str, object]:
        return {
            "id": self.thread_id,
            **({"cwd": str(self.cwd.resolve()), "canAcceptDirectInput": True} if self.cwd else {}),
            "status": (
                {"type": "active", "activeFlags": []}
                if self.open_turn is not None
                else {"type": "idle"}
            ),
            "turns": list(self.turns),
        }

    def _result(self, method: object, params: dict[str, object]) -> object:
        if method == "initialize":
            return {"userAgent": "fake-codex-app-server", "codexHome": "/isolated"}
        if method == "thread/loaded/list":
            return {"data": [self.thread_id]}
        if method == "thread/start":
            return {"thread": self.thread_payload()}
        if method == "thread/resume":
            return {"thread": self.thread_payload()}
        if method == "thread/read":
            return {"thread": self.thread_payload()}
        if method == "turn/start":
            turn_id = f"turn-native-{len(self.turns) + 1}"
            self.open_turn = turn_id
            self.turns.append({"id": turn_id, "status": "inProgress", "items": []})
            hook = self.on_turn_start
            if hook is not None:
                hook(turn_id)
            return {"turn": {"id": turn_id, "status": "inProgress", "items": []}}
        if method == "turn/interrupt":
            return {}
        raise AssertionError(f"fake app-server does not implement {method!r}")

    def broadcast(self, method: str, params: dict[str, object]) -> None:
        assert self._loop is not None
        payload = json.dumps({"method": method, "params": params})
        future = asyncio.run_coroutine_threadsafe(self._broadcast(payload), self._loop)
        future.result(timeout=10.0)

    async def _broadcast(self, payload: str) -> None:
        with self._lock:
            clients = list(self.clients)
        for client in clients:
            try:
                await client.send(payload)
            except ConnectionClosed:
                continue

    def begin_tui_turn(self, turn_id: str) -> None:
        self.open_turn = turn_id
        self.turns.append({"id": turn_id, "status": "inProgress", "items": []})
        self.broadcast("thread/status/changed", {
            "threadId": self.thread_id,
            "status": {"type": "active", "activeFlags": []},
        })
        self.broadcast("turn/started", {
            "threadId": self.thread_id,
            "turn": {"id": turn_id, "status": "inProgress", "items": []},
        })

    def end_turn(self, turn_id: str, status: str = "completed") -> None:
        self.open_turn = None
        for turn in self.turns:
            if turn["id"] == turn_id:
                turn["status"] = status
                if status == "completed":
                    turn["items"] = [
                        {
                            "id": f"{turn_id}-final",
                            "type": "agentMessage",
                            "text": "probe final",
                            "phase": "final_answer",
                        }
                    ]
        self.broadcast("turn/completed", {
            "threadId": self.thread_id,
            "turn": {"id": turn_id, "status": status, "items": []},
        })
        self.broadcast("thread/status/changed", {
            "threadId": self.thread_id,
            "status": {"type": "idle"},
        })

    def methods(self) -> list[str]:
        with self._lock:
            return [method for method, _ in self.requests]

    def wait_for_request(self, method: str, *, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if method in self.methods():
                return True
            time.sleep(0.01)
        return False


class RecordingDaemon:
    """Minimal daemon_request stub recording interactive carrier traffic."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._pending: list[dict[str, object]] = []
        self._acknowledged: set[str] = set()
        self._lock = threading.Lock()

    def request(self, method: str, params: dict[str, object]) -> dict[str, object]:
        with self._lock:
            self.calls.append((method, dict(params)))
        if method == "message.pending.list":
            return {"ok": True, "messages": self.pending_rows()}
        if method == "message.pending.batch":
            rows = self.pending_rows()
            text = "\n".join(str(row["messageId"]) for row in rows) or "empty"
            return {
                "ok": True,
                "schemaVersion": 1,
                "format": "inbox-batch-v1",
                "cursor": "fake-codex-cursor",
                "daemonEpoch": "fake-epoch",
                "actor": ACTOR,
                "itemCount": len(rows),
                "totalBodyBytes": 0,
                "inlineLimitBytes": 16384,
                "items": rows,
                "delivery": {
                    "mode": "inline",
                    "text": text,
                    "spillPath": None,
                    "spillBytes": None,
                    "spillSha256": None,
                },
            }
        if method == "message.settle_hint":
            return {"ok": True, "hint": "ack", "pending": False}
        if method == "message.ack":
            with self._lock:
                self._acknowledged.add(str(params.get("messageId")))
            return {"ok": True, "acknowledged": True}
        raise AssertionError(f"unexpected daemon method {method!r}")

    def add_pending(self, *messages: dict[str, object]) -> None:
        with self._lock:
            self._pending.extend(dict(message) for message in messages)

    def pending_rows(self) -> list[dict[str, object]]:
        with self._lock:
            return [
                dict(row)
                for row in self._pending
                if str(row["messageId"]) not in self._acknowledged
            ]

    def of(self, method: str) -> list[dict[str, object]]:
        with self._lock:
            return [params for name, params in self.calls if name == method]

    def wait_for(self, predicate: Callable[[], bool], *, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False


def carrier_app_server(socket_path: Path, *, cwd: Path, external: bool = False):
    """A connected app-server; daemon-side attachment owns no subprocess."""

    from mobe.core.edge.adapters.harness.codex import CodexInteractiveAppServer

    class _CarrierServer(CodexInteractiveAppServer):
        pid = 4242

    if external:
        from mobe.core.edge.adapters.harness.codex.interface.member import CodexMemberClient

        server = CodexMemberClient(socket_path.parent, cwd=cwd, expected_home=cwd)
    else:
        server = _CarrierServer(socket_path, cwd=cwd)
    server._socket = open_app_server_connection(socket_path, timeout=5.0)
    server._discovered_thread_id = THREAD_ID
    return server


class MemberReports:
    """Record a member carrier's private reports and answer them.

    ``script[method]`` (full ``agent.member.*`` name) may be an exception to
    raise, a callable taking the params, or a dict answer; otherwise the
    handshake is ready at ``epoch`` and every turn report is applied.
    """

    def __init__(self, epoch: str = "epoch-1") -> None:
        self.epoch = epoch
        self.script: dict[str, object] = {}
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._lock = threading.Lock()

    def __call__(self, method: str, params: dict[str, object]) -> dict[str, object]:
        with self._lock:
            self.calls.append((method, dict(params)))
        answer = self.script.get(method)
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return answer(params)
        if answer is not None:
            return dict(answer)
        if method == HELLO:
            return {"ok": True, "ready": True, "daemonEpoch": self.epoch}
        return {"ok": True, "applied": True}

    def of(self, phase: str) -> list[dict[str, object]]:
        """Params of every ``agent.member.turn.<phase>`` report, in order."""

        with self._lock:
            return [p for m, p in self.calls if m == f"agent.member.turn.{phase}"]

    def methods(self) -> list[str]:
        with self._lock:
            return [m for m, _ in self.calls]


class SubmissionPort:
    def submission(self, delivery_id, attempt):
        return nullcontext()

    def admission(self, delivery_id, attempt):
        return nullcontext()

    def __init__(self, launch='launch-a'):
        self.launch = launch
        self.rows = {}
        self.lock = threading.Lock()
        self.confirmations = []

    def seed(self, delivery_id, message_ids, cursor, *, state='confirmed', attempt=1, turn_id=None):
        with self.lock:
            self.rows[delivery_id] = dict(seq=len(self.rows) + 1, deliveryId=delivery_id, launchId=self.launch,
                                          messageIds=list(message_ids), batchCursor=cursor, attempt=attempt,
                                          state=state, turnId=turn_id)

    def reserve(self, delivery_id, message_ids, cursor, *, expected_attempt=0):
        assert delivery_id == message_ids[0] and cursor
        with self.lock:
            row = self.rows.get(delivery_id)
            if row is None:
                assert expected_attempt == 0
                assert not any(set(message_ids).intersection(r['messageIds']) for r in self.rows.values())
                row = self.rows[delivery_id] = dict(seq=len(self.rows) + 1, deliveryId=delivery_id,
                    launchId=self.launch, messageIds=list(message_ids), batchCursor=cursor, attempt=0)
            elif (row['state'] != 'retry_authorized' or row['attempt'] != expected_attempt
                  or row['messageIds'] != list(message_ids) or row['batchCursor'] != cursor):
                return {'reserved': False, 'attempt': None}
            row.update(state='unknown', attempt=expected_attempt + 1, turnId=None)
            return {'reserved': True, 'attempt': row['attempt']}

    def confirm(self, delivery_id, attempt, turn_id):
        with self.lock:
            row = self.rows[delivery_id]
            self.confirmations.append((delivery_id, attempt, turn_id))
            if row['state'] != 'unknown' or row['attempt'] != attempt:
                return False
            row.update(state='confirmed', turnId=turn_id)
            return True

    def deliveries(self, *, after=0, limit=100):
        with self.lock:
            return [dict(r) for r in self.rows.values() if r.get('member', 'primary') == 'primary' and r['seq'] > after][:limit]

    def worker_params(self, method, params):
        if method == 'message.pending.batch':
            assert not params or set(params) == {'cursor'}
            with self.lock:
                if not params and self.rows:
                    return {'afterCursor': next(reversed(self.rows.values()))['batchCursor']}
        return params


def member_carrier(server, *, daemon_request, state_path, actor=ACTOR, session_ref=THREAD_ID,
                   reports=None, port=None, **kwargs):
    """A carrier bound to ``reports`` and ``port`` (fresh doubles when omitted)."""

    port = SubmissionPort() if port is None else port
    binding = MemberCarrierBinding(actor, 'primary', port.launch, session_ref, 4242, 'birth')
    return adapter.CodexInteractiveCarrier(
        server, actor=actor, session_ref=session_ref, daemon_request=daemon_request, state_path=state_path,
        member_channel=adapter.MemberTurnChannel(binding, MemberReports() if reports is None else reports, server),
        member_submissions=adapter.MemberSubmissions(port, binding), actor_host_fallback=module_actor_host_registry, **kwargs,
    )
