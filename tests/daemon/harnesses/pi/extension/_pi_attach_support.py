"""Shared member-mode rig for the pi interactive attach carrier extension tests.

Decisions (S9, docs/design/hc-terminal-backend-plan-2026-11-27.md):
- The extension runs in member mode only, so every ``Carrier`` loads a member
  launch configuration (``MOBE_PI_MEMBER_CONFIG``) unless a test asks for a
  refused launch with ``member=False``.
- ``FakeDaemon`` serves both endpoints a member carrier talks to: the private
  member relay (``relay.sock``: ``agent.member.carrier.hello`` and
  ``agent.member.turn.*``) and the daemon socket, where every business call
  arrives as ``worker.channel.request`` and is checked against the
  ``WorkerBinding`` of the current epoch.  Both endpoints share one frame log
  in arrival order, so tests compare turn reports with inbox calls.
- A worker frame is logged under its inner method with the inner params; the
  wire frames of each endpoint stay in ``wire`` for routing assertions.
- Error injection, delays and lost responses are keyed by the logged method.
- Changing ``epoch`` is a daemon replacement: the worker refuses the old
  envelope with ``STALE_SESSION`` and the relay refuses old-epoch turn reports.
- The runtime is node with the pi SDK's bundled typebox; with
  ``MOBE_REQUIRE_PI_SDK`` set (CI) a missing SDK is an error, not a skip.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mobe import __version__
from mobe.core.edge.adapters.harness.pi import PI_HARNESS_ATTACH_EXTENSION
from mobe.kernel import (
    CHANNEL_PROTOCOL_VERSION,
    LocalIpcListener,
    LocalIpcStream,
    WorkerBinding,
    bound_request,
    link_directory,
    listen_local_ipc,
)
from tests.daemon.harnesses.pi.connections.support import sdk_root
from tests.daemon.harnesses.pi.extension._pi_test_support import node_environment

NODE = shutil.which("node")
PI_MOBE_EXTENSION = PI_HARNESS_ATTACH_EXTENSION.with_name("pi_mobe.ts")
ATTACH_EXTENSION = PI_MOBE_EXTENSION.with_name("pi_harness_attach.ts")
DAEMON_IPC = PI_MOBE_EXTENSION.with_name("pi_daemon_ipc.ts")
LOCAL_IPC = PI_MOBE_EXTENSION.with_name("pi_local_ipc.ts")
INBOX_WATCH = PI_MOBE_EXTENSION.with_name("pi_inbox_watch.ts")

PI_ROOT = sdk_root(required=False)
TYPEBOX = PI_ROOT / "node_modules" / "typebox" if PI_ROOT else None

if os.environ.get("MOBE_REQUIRE_PI_SDK") and (NODE is None or TYPEBOX is None or not TYPEBOX.is_dir()):
    raise RuntimeError("MOBE_REQUIRE_PI_SDK is set but node or the pi SDK is missing")

SDK_AVAILABLE = NODE is not None and TYPEBOX is not None and TYPEBOX.is_dir()

ACTOR = "agent:op:node-1:attach-pi"
SESSION_REF = "attach-session-1"
MEMBER = "editor"
REPORT_TOKEN = "ab" * 32
POLL_MS = 40

HELLO = "agent.member.carrier.hello"
TURN_STARTED = "agent.member.turn.started"
TURN_ENDED = "agent.member.turn.ended"
TURN_REFRESH = "agent.member.turn.refresh"
WORKER_REQUEST = "worker.channel.request"


def _error(request_id: Any, code: str) -> dict[str, Any]:
    return {"version": 1, "id": request_id, "error": {"code": code, "message": f"injected {code}"}}


class FakeDaemon:
    """The member relay and the worker channel of one daemon generation."""

    def __init__(self, state_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        self.socket_path = state_dir / "daemon.sock"
        self.relay_path = state_dir / "relay.sock"
        self.frames: list[dict[str, Any]] = []
        self.wire: list[tuple[str, dict[str, Any]]] = []
        self.pending: list[dict[str, Any]] = []
        self.batch_text: str | None = None
        self._batch_counter = 0
        self._batch_members: dict[str, tuple[str, ...]] = {}
        self._batch_parents: dict[str, str | None] = {}
        self.epoch = "epoch-1"
        self.ready = True
        self.refresh_required = False
        self._errors: dict[str, list[str]] = {}
        self.hints: dict[str, str] = {}
        self.received_at: list[float] = []
        self.turn_delay: dict[str, float] = {}
        self.held: dict[str, tuple[threading.Event, threading.Event]] = {}
        self.refused: list[str] = []
        self.drop_response: dict[str, int] = {}
        self.accepted_turns: list[tuple[str, str, str | None]] = []
        self.accepted_refreshes: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._closed = False
        self._servers: list[tuple[Path, LocalIpcListener]] = []
        try:
            for path, role in ((self.socket_path, "worker"), (self.relay_path, "relay")):
                server = listen_local_ipc(path, backlog=8)
                self._servers.append((path, server))
                server.settimeout(0.1)
                threading.Thread(target=self._serve, args=(server, role), daemon=True).start()
        except BaseException:
            self.close()
            raise

    def fail_next(self, method: str, code: str, times: int = 1) -> None:
        with self._lock:
            self._errors.setdefault(method, []).extend([code] * times)

    def hold_next(self, method: str) -> tuple[threading.Event, threading.Event]:
        """Stop the next request before it is checked: (it arrived, let it go on)."""

        self.held[method] = gate = (threading.Event(), threading.Event())
        return gate

    def clear_errors(self, method: str) -> None:
        with self._lock:
            self._errors.pop(method, None)

    def _serve(self, server: LocalIpcListener, role: str) -> None:
        while not self._closed:
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._closed:
                    return
                raise
            threading.Thread(target=self._handle, args=(connection, role), daemon=True).start()

    def _handle(self, connection: LocalIpcStream, role: str) -> None:
        with connection:
            line = b""
            while b"\n" not in line:
                chunk = connection.recv(64 * 1024)
                if not chunk:
                    return
                line += chunk
            wire = json.loads(line.partition(b"\n")[0])
            frame = self._logical(wire, role)
            with self._lock:
                self.wire.append((role, wire))
                self.frames.append(frame)
                self.received_at.append(time.monotonic())
            answer = self._respond(frame, wire, role)
            answer["id"] = wire.get("id")
            with self._lock:
                method = str(frame.get("method"))
                drop = self.drop_response.get(method, 0)
                if drop and "error" not in answer:
                    self.drop_response[method] = drop - 1
                    return
            connection.sendall(json.dumps(answer, separators=(",", ":")).encode() + b"\n")

    @staticmethod
    def _logical(wire: dict[str, Any], role: str) -> dict[str, Any]:
        params = wire.get("params") or {}
        if role == "worker" and wire.get("method") == WORKER_REQUEST and isinstance(params.get("request"), dict):
            inner = params["request"]
            return {"version": wire.get("version"), "id": inner.get("id"), "method": inner.get("method"),
                    "params": dict(inner.get("params") or {}), "daemonEpoch": params.get("daemonEpoch")}
        return dict(wire)

    def _respond(self, frame: dict[str, Any], wire: dict[str, Any], role: str) -> dict[str, Any]:
        request_id = frame.get("id")
        method = frame.get("method")
        params = frame.get("params") or {}
        if method in self.turn_delay:
            time.sleep(self.turn_delay[method])
        if gate := self.held.pop(str(method), None):
            gate[0].set()
            gate[1].wait(10.0)
        with self._lock:
            errors = self._errors.get(method)
            code = errors.pop(0) if errors else None
        if code is not None:
            return _error(request_id, code)
        if role == "relay":
            return self._relay(request_id, method, params)
        if wire.get("method") != WORKER_REQUEST:
            return _error(request_id, "METHOD_NOT_FOUND")
        binding = WorkerBinding(ACTOR, SESSION_REF, self.epoch)
        inner = wire["params"].get("request")
        if wire["params"] != binding.envelope(inner):
            self.refused.append(str(method))
            return _error(request_id, "STALE_SESSION")
        try:
            bound_request(inner, binding)
        except ValueError as error:
            return _error(request_id, str(getattr(error, "code", "INVALID_REQUEST")))
        return self._business(request_id, method, params)

    def _relay(self, request_id: Any, method: Any, params: dict[str, Any]) -> dict[str, Any]:
        signer = (params.get("actor"), params.get("sessionRef"), params.get("member"), params.get("reportToken"))
        if signer != (ACTOR, SESSION_REF, MEMBER, REPORT_TOKEN):
            return _error(request_id, "CALLER_NOT_AUTHORIZED")
        if method == HELLO:
            ready = self.ready and (params.get("channelBuildVersion"), params.get("channelProtocolVersion")) == (
                __version__, CHANNEL_PROTOCOL_VERSION,
            )
            return {"version": 1, "id": request_id, "result": {
                "ok": True, "ready": ready, "daemonEpoch": self.epoch, "refreshRequired": self.refresh_required,
            }}
        if params.get("daemonEpoch") != self.epoch:
            return _error(request_id, "STALE_SESSION")
        if method in {TURN_STARTED, TURN_ENDED}:
            phase = "started" if method == TURN_STARTED else "ended"
            ids = [params.get("reportId")] if phase == "started" else list(params.get("reportIds") or ())
            with self._lock:
                for report_id in ids:
                    key = (phase, str(report_id), params.get("status"))
                    if not any(k[:2] == key[:2] for k in self.accepted_turns):
                        self.accepted_turns.append(key)
            return {"version": 1, "id": request_id, "result": {"ok": True}}
        if method == TURN_REFRESH:
            with self._lock:
                self.accepted_refreshes.append(dict(params))
            return {"version": 1, "id": request_id, "result": {
                "ok": True, "schemaVersion": 1, "applied": True, "rejectionReason": None,
            }}
        return _error(request_id, "METHOD_NOT_FOUND")

    def _business(self, request_id: Any, method: Any, params: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any]
        if method == "message.pending.list":
            with self._lock:
                messages = list(self.pending)
            result = {"ok": True, "messages": messages, "daemonEpoch": self.epoch}
        elif method == "message.pending.batch":
            requested_cursor = params.get("cursor")
            after_cursor = params.get("afterCursor")
            with self._lock:
                pending = list(self.pending)
                if isinstance(requested_cursor, str):
                    cursor = requested_cursor
                    admitted = set(self._batch_members.get(cursor, ()))
                    messages = [m for m in pending if m["messageId"] in admitted]
                else:
                    excluded: set[str] = set()
                    ancestor = after_cursor if isinstance(after_cursor, str) else None
                    while ancestor is not None:
                        excluded.update(self._batch_members.get(ancestor, ()))
                        ancestor = self._batch_parents.get(ancestor)
                    messages = [m for m in pending if m["messageId"] not in excluded]
                    self._batch_counter += 1
                    cursor = f"cursor-pi-attach-{self._batch_counter}"
                    self._batch_members[cursor] = tuple(str(m["messageId"]) for m in messages)
                    self._batch_parents[cursor] = after_cursor if isinstance(after_cursor, str) else None
            delivery_text = self.batch_text or (
                f"[Fake daemon inbox batch cursor={cursor}]\n"
                + "\n".join(str(m["messageId"]) for m in messages)
            )
            result = {
                "ok": True,
                "schemaVersion": 1,
                "format": "inbox-batch-v1",
                "cursor": cursor,
                "daemonEpoch": self.epoch,
                "actor": ACTOR,
                "itemCount": len(messages),
                "totalBodyBytes": sum(m["bodyBytes"] for m in messages),
                "inlineLimitBytes": 16384,
                "items": messages,
                "delivery": {
                    "mode": "inline",
                    "text": delivery_text,
                    "spillPath": None,
                    "spillBytes": None,
                    "spillSha256": None,
                },
            }
        elif method == "message.settle_hint":
            message_id = str(params.get("messageId"))
            result = {
                "ok": True,
                "messageId": message_id,
                "hint": self.hints.get(message_id, "ack"),
                "pending": True,
            }
        elif method in {"message.reply", "message.ack"}:
            result = {"ok": True, "messageId": params.get("messageId"), "acknowledged": True}
        else:
            return _error(request_id, "METHOD_NOT_FOUND")
        return {"version": 1, "id": request_id, "result": result}

    def methods(self) -> list[str]:
        with self._lock:
            return [str(frame.get("method")) for frame in self.frames]

    def frames_for(self, method: str) -> list[dict[str, Any]]:
        with self._lock:
            return [f for f in self.frames if f.get("method") == method]

    def refreshes_at(self, epoch: str) -> list[dict[str, Any]]:
        """Accepted current-run refreshes signed with ``epoch``, in order."""

        with self._lock:
            return [r for r in self.accepted_refreshes if r.get("daemonEpoch") == epoch]

    def wire_methods(self, role: str) -> list[str]:
        with self._lock:
            return [str(wire.get("method")) for name, wire in self.wire if name == role]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for path, server in self._servers:
            server.close()
            path.unlink(missing_ok=True)


BODY_SENTINEL = "BODY-SENTINEL"


def request_message(
    message_id: str, text: str, *, intent: str = "request"
) -> dict[str, Any]:
    """A pending row as the daemon lists it: summary-bearing, body still present.

    ``text`` is the summary.  The row still carries the body under ``message``
    (the pending.list shape is unchanged), so a carrier that reads it fails the
    sentinel assertions.
    """

    return {
        "messageId": message_id,
        "deliveryId": message_id,
        "conversationId": "conv-1",
        "from": "agent:op:node-1:hq",
        "intent": intent,
        "kind": "message",
        "summary": text,
        "bodyBytes": len(text.encode("utf-8")),
        "message": BODY_SENTINEL,
    }


# --------------------------------------------------------------------------- #
# Node driver: stub ExtensionAPI + stdin-steered pi event pump
# --------------------------------------------------------------------------- #
DRIVER = r"""
import factory from "./pi_harness_attach.ts";
import readline from "node:readline";

const tools = {};
const handlers = {};
const sent = [];
const notifications = [];

const pi = {
  registerTool(def) { tools[def.name] = def; },
  on(event, handler) { (handlers[event] ??= []).push(handler); },
  sendUserMessage(text, options) { sent.push({ text, options }); },
};

const ctx = {
  cwd: process.cwd(),
  mode: "tui",
  hasUI: true,
  // The carrier must NEVER branch on isIdle (the check races the async
  // send); a call here is a regression and fails the scenario loudly.
  isIdle() { throw new Error("isIdle must not be consulted"); },
  ui: { notify: (msg, type) => notifications.push({ msg, type }) },
  sessionManager: { getSessionId: () => "pi-session-1" },
};

factory(pi);

async function fire(event, payload) {
  for (const handler of handlers[event] ?? []) await handler(payload, ctx);
}

const DEFAULT_RUN = [
  { role: "user", content: [{ type: "text", text: "<injected>" }] },
  { role: "assistant", content: [{ type: "text", text: "final answer text" }] },
];

// Test hook: Date.now() runs `ms` behind real time for `forMs` real ms, so a
// timer provably fires "early" against a wall-clock deadline.
const realNow = Date.now.bind(Date);
let clockSkew = 0;
Date.now = () => realNow() - clockSkew;

const rl = readline.createInterface({ input: process.stdin });
for await (const line of rl) {
  const command = JSON.parse(line);
  try {
    if (command.cmd === "start") {
      await fire("session_start", { type: "session_start", reason: "startup" });
    } else if (command.cmd === "consumed") {
      const text = sent.length ? sent[sent.length - 1].text : null;
      if (text === null) throw new Error("no injection to consume");
      await fire("message_start", {
        type: "message_start",
        message: { role: "user", content: [{ type: "text", text }] },
      });
    } else if (command.cmd === "agent_start") {
      await fire("agent_start", { type: "agent_start" });
    } else if (command.cmd === "agent_end") {
      await fire("agent_end", {
        type: "agent_end",
        messages: command.messages ?? DEFAULT_RUN,
      });
    } else if (command.cmd === "settled") {
      await fire("agent_settled", { type: "agent_settled" });
    } else if (command.cmd === "skew_clock") {
      clockSkew = command.ms;
      setTimeout(() => { clockSkew = 0; }, command.forMs);
    } else if (command.cmd === "tool") {
      await tools[command.name].execute("call-1", command.args ?? {});
    } else if (command.cmd === "shutdown") {
      await fire("session_shutdown", { type: "session_shutdown" });
    } else if (command.cmd === "quit") {
      process.stdout.write(JSON.stringify({ ready: true, bye: true }) + "\n");
      process.exit(0);
    }
    process.stdout.write(
      JSON.stringify({
        ready: true,
        sent: sent.map((s) => ({ text: s.text, options: s.options ?? null })),
        notifications,
        tools: Object.keys(tools).sort(),
      }) + "\n",
    );
  } catch (error) {
    process.stdout.write(
      JSON.stringify({ ready: false, error: String(error) }) + "\n",
    );
  }
}
"""


class Carrier:
    """One running extension process plus its fake daemon.

    ``member=False`` launches without ``MOBE_PI_MEMBER_CONFIG`` and
    ``managed=False`` without the worker identity; either is a refused launch.
    A second process (restart scenarios) shares the daemon and its relay.
    """

    def __init__(
        self,
        tmp_path: Path,
        *,
        managed: bool = True,
        member: bool = True,
        extra_env: dict[str, str] | None = None,
        daemon: FakeDaemon | None = None,
    ) -> None:
        self._owns_daemon = daemon is None
        if daemon is None:
            self.state_dir = Path(tempfile.mkdtemp(prefix="mobe-pi-attach-"))
            self.daemon = FakeDaemon(self.state_dir)
        else:
            self.daemon = daemon
            self.state_dir = daemon.socket_path.parent
        (tmp_path / "node_modules").mkdir(exist_ok=True)
        link_directory(TYPEBOX, tmp_path / "node_modules" / "typebox")
        for source in (
            ATTACH_EXTENSION,
            PI_MOBE_EXTENSION,
            DAEMON_IPC,
            LOCAL_IPC,
            INBOX_WATCH,
        ):
            shutil.copy(source, tmp_path / source.name)
        (tmp_path / "driver.ts").write_text(DRIVER, encoding="utf-8")
        env = node_environment(tmp_path, {
            "MOBE_HOME": str(tmp_path),
            "HARNESS_STATE_DIR": str(self.state_dir),
            "HARNESS_SOCKET_PATH": str(self.daemon.socket_path),
            "MOBE_NETWORK_ISOLATED": "1",
            "MOBE_PI_ATTACH_POLL_MS": str(POLL_MS),
        })
        if managed:
            env["MOBE_WORKER_ACTOR"] = ACTOR
            env["MOBE_WORKER_SESSION_REF"] = SESSION_REF
        if member:
            config = tmp_path / "member.json"
            config.write_text(json.dumps({
                "member": MEMBER, "relay": str(self.daemon.relay_path), "reportToken": REPORT_TOKEN,
                "channelBuildVersion": __version__, "channelProtocolVersion": CHANNEL_PROTOCOL_VERSION,
            }), encoding="utf-8")
            config.chmod(0o600)
            env["MOBE_PI_MEMBER_CONFIG"] = str(config)
        env.update(extra_env or {})
        self.process = subprocess.Popen(
            [NODE, "driver.ts"],
            cwd=tmp_path,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )

    def command(self, cmd: dict[str, Any], *, timeout: float = 10.0) -> dict[str, Any]:
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self.process.stdin.write(json.dumps(cmd) + "\n")
        self.process.stdin.flush()
        line = self._readline_with_timeout(timeout)
        return json.loads(line)

    def _readline_with_timeout(self, timeout: float) -> str:
        assert self.process.stdout is not None
        result: list[str] = []

        def read() -> None:
            result.append(self.process.stdout.readline())  # type: ignore[union-attr]

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(timeout)
        if reader.is_alive():
            raise TimeoutError(f"driver did not answer within {timeout:g}s")
        if not result[0]:
            stderr = self.process.stderr.read() if self.process.poll() is not None and self.process.stderr else ""
            raise RuntimeError(f"driver closed stdout; stderr: {stderr[-2000:]}")
        return result[0]

    def wait_for_frames(
        self, method: str, count: int, *, timeout: float = 10.0
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frames = self.daemon.frames_for(method)
            if len(frames) >= count:
                return frames
            time.sleep(0.02)
        raise TimeoutError(
            f"expected {count} {method} frames, have {self.daemon.methods()}"
        )

    def stop(self) -> None:
        if self.process.poll() is None:
            try:
                self.command({"cmd": "quit"}, timeout=5.0)
            except Exception:
                self.process.kill()
        self.process.wait(timeout=5.0)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                stream.close()
        if self._owns_daemon:
            self.daemon.close()
            shutil.rmtree(self.state_dir, ignore_errors=True)


@contextmanager
def carrier_for(tmp_path: Path):
    rig = Carrier(tmp_path)
    try:
        yield rig
    finally:
        rig.stop()
