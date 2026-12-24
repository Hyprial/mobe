"""Remote wire framing, capability encoding and the request/response port."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from mobe.error.pac import PacError
from mobe.core.runtime.ports.interface import KeySpace
from mobe.kernel import parse_agent_uri

MAX_FRAME = 256 * 1024
KEYS = KeySpace()
_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _RemoteStateCommand:
    correlation_id: str
    method: str
    payload: bytes


@dataclass(frozen=True, slots=True)
class _RemoteStateCompleted:
    correlation_id: str
    result: object = None
    error: Exception | None = None


class _PendingRemoteState:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.completion: _RemoteStateCompleted | None = None


def encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _owner_and_node(actor):
    principal = parse_agent_uri(actor)
    if principal is None:
        raise PacError(
            "WORKFLOW_REMOTE_INVALID", "remote authority must be a canonical agent URI"
        )
    return principal[0], principal[1]


class RemoteWire:
    """Bounded request/reply channel; correlation IDs confer no authority."""

    def __init__(self, transport, authority, handler):
        self.transport, self.handler = transport, handler
        self.principal = _owner_and_node(authority)
        self.pending = {}
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        self.closed = False
        self.registrations = [
            transport.subscribe(KEYS.pac_workflow_request(*self.principal), self.receive),
            transport.subscribe(KEYS.pac_workflow_reply_all(*self.principal), self.reply),
        ]

    def call(self, target, method, data, *, timeout=4.0):
        """Send one request and wait for its answer.

        A send that timed out may have arrived. It is not repeated; the answer
        to the same id is awaited in what is left of ``timeout``.
        """

        token = uuid4().hex
        request = encoded(
            {
                "id": token,
                "method": method,
                "data": data,
                "reply": KEYS.pac_workflow_reply(*self.principal, token),
            }
        )
        if len(request) > MAX_FRAME:
            raise PacError(
                "WORKFLOW_REMOTE_INVALID", "remote request exceeds frame limit"
            )
        event, box = threading.Event(), []
        with self.lock:
            if self.closed or len(self.pending) >= 32:
                raise PacError(
                    "WORKFLOW_REMOTE_UNAVAILABLE", "remote channel unavailable or busy"
                )
            self.pending[token] = (event, box)
        try:
            started = monotonic()
            remaining = timeout
            try:
                self.transport.put(KEYS.pac_workflow_request(*_owner_and_node(target)), request)
            except TimeoutError:
                remaining = max(0.0, started + timeout - monotonic())
            if not event.wait(remaining) or not box:
                raise PacError(
                    "WORKFLOW_REMOTE_UNAVAILABLE",
                    "remote daemon did not acknowledge the request",
                )
            reply = box[0]
            if "error" in reply:
                raise PacError(
                    reply["error"]["code"],
                    reply["error"]["message"],
                    reply["error"].get("data"),
                )
            return reply["result"]
        finally:
            with self.lock:
                self.pending.pop(token, None)

    def reply(self, sample):
        if len(sample.payload) > MAX_FRAME:
            return
        try:
            value = json.loads(sample.payload)
            token = sample.key.rsplit("/", 1)[-1]
            if not isinstance(value, dict) or value.get("id") != token:
                return
            with self.lock:
                pending = self.pending.get(token)
                if pending and not pending[1]:
                    pending[1].append(value)
                    pending[0].set()
        except (ValueError, TypeError, RecursionError):
            return

    def receive(self, sample):
        if self.closed or len(sample.payload) > MAX_FRAME:
            return
        try:
            request = json.loads(sample.payload)
            token, reply = request["id"], request["reply"]
            if (
                not isinstance(token, str)
                or len(token) != 32
                or not isinstance(reply, str)
                or not KEYS.is_pac_workflow_reply(reply, token)
                or any(c in reply for c in "*?#[ ]")
            ):
                return
            if not isinstance(request["data"], dict) or not isinstance(
                request["method"], str
            ):
                return
        except (KeyError, ValueError, TypeError, RecursionError):
            return
        with self.lock:
            if self.closed or not self.slots.acquire(blocking=False):
                return

        def run():
            try:
                try:
                    response = {
                        "result": self.handler(request["method"], request["data"])
                    }
                except (sqlite3.Error, OSError):
                    response = {
                        "error": {
                            "code": "WORKFLOW_REMOTE_UNAVAILABLE",
                            "message": "remote service temporarily unavailable",
                        }
                    }
                except Exception as error:
                    response = {
                        "error": {
                            "code": getattr(error, "code", "WORKFLOW_REMOTE_INVALID"),
                            "message": str(error)
                            if hasattr(error, "code")
                            else "invalid remote request",
                            **(
                                {"data": error.data}
                                if getattr(error, "data", None) is not None
                                else {}
                            ),
                        }
                    }
                payload = encoded({"id": token, **response})
                if len(payload) <= MAX_FRAME and not self.closed:
                    try:
                        self.transport.put(reply, payload)
                    except TimeoutError:
                        _logger.warning("workflow.remote.answer_unconfirmed id=%s", token)
            finally:
                self.slots.release()

        threading.Thread(target=run, name="pac-remote-rpc", daemon=True).start()

    def stop(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for event, _ in self.pending.values():
                event.set()
        for registration in self.registrations:
            registration.close()

    def drain(self, timeout):
        deadline = monotonic() + max(0, timeout)
        acquired = 0
        try:
            for _ in range(8):
                if not self.slots.acquire(timeout=max(0, deadline - monotonic())):
                    return False
                acquired += 1
            return True
        finally:
            for _ in range(acquired):
                self.slots.release()

    def close(self, timeout=5.0):
        self.stop()
        return self.drain(timeout)
