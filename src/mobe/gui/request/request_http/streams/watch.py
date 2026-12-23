"""The host's own daemon subscription, which stands in for the per-request probe.

Design gui-polls-and-write-locks-2026-12-20 §A.5 (#1545).  One internal
subscription per binding (``{"from": owner}``, ``{}`` for bootstrap) on its own
connection, outside ``GuiRuntimeHost._lock``; the envelope's ``internal`` flag puts
it in the daemon's separate four-slot class.  The reader thread never touches the
binding: it submits each frame or its end together with the generation it was
opened under, and the server's ``_refresh_lock`` guards the generation, this state
and the view, so stale events of an earlier binding are dropped.

The stream proves only that epoch, phase and readiness have not changed since it
opened under this binding; never call authorization, principal or contract pin.
So when it stands in for the probe, a route whose daemon call carries no owner
selector (identity mode ``none``) still asks ``onboarding.status`` for the owner
before dispatch: between ``seal()`` and the end reaching this host such a call
could otherwise reach the next account.  ``targets`` does the same inside
``GuiRuntimeHost``.  Owner-selector routes are rechecked by the daemon per call.
Health lapses ``HEALTH_SECONDS`` after the last frame or heartbeat, and a stream is
healthy for the watcher only while its epoch and phase are the installed view's: a
stream that reopened on a daemon that came back must not hide the new epoch from the
watcher, so its first frame wakes the watcher as an end does.  A view is
proved only after one probe or fetch that began after the open frame, because the
frames carry no readiness.  A stream that cannot open leaves the probe in place
and is retried with backoff from 1 s to 30 s.

Successful fallback probes are shared by requests that entered refresh before
the probe started and still have the same binding, catalog view and stream
session. A request served by another's probe still goes through the owner
check when required.
"""

from __future__ import annotations

from contextlib import suppress
import json
import threading
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from mobe.kernel import canonical_user_uri, connect_local_ipc, ipc_errors

from ..errors import HttpFailure

if TYPE_CHECKING:
    from ..catalog import Backend, CatalogView
    from ..server import RequestHttpServer, _Binding

HEALTH_SECONDS = 45.0
BACKOFF_SECONDS = (1.0, 30.0)
_READ_SECONDS = HEALTH_SECONDS + 5.0
_MAX_FRAME = 4096
_OWNER_SELECTORS = frozenset({"local-owner-selector", "local-owner-user-selector"})
_OWNER_SECONDS = 2.0


class _IpcFrames:
    def __init__(self, socket_path, params: dict[str, Any], timeout: float) -> None:
        self.request_id = "host-" + uuid4().hex
        self.pending = bytearray()
        self.connection = connect_local_ipc(socket_path, timeout)
        try:
            self.connection.settimeout(timeout)
            self.connection.sendall(json.dumps({
                "version": 1, "id": self.request_id, "method": "daemon.subscribe",
                "params": params, "serverStream": True, "internal": True,
            }, separators=(",", ":")).encode() + b"\n")
        except BaseException:
            self.close()
            raise

    def read(self, timeout: float) -> dict[str, Any]:
        while (end := self.pending.find(b"\n")) < 0:
            if len(self.pending) >= _MAX_FRAME:
                raise ValueError("oversized subscription frame")
            self.connection.settimeout(timeout)
            chunk = self.connection.recv(_MAX_FRAME - len(self.pending))
            if not chunk:
                raise EOFError
            self.pending.extend(chunk)
        packet = json.loads(self.pending[:end].decode("utf-8"))
        del self.pending[:end + 1]
        if not isinstance(packet, dict) or packet.pop("version", None) != 1 or packet.pop("id", None) != self.request_id:
            raise ValueError("foreign subscription frame")
        return packet

    def close(self) -> None:
        with suppress(OSError):
            self.connection.shutdown(2)
        with suppress(OSError):
            self.connection.close()


def open_frames(socket_path, params: dict[str, Any], timeout: float) -> Any:
    return _IpcFrames(socket_path, params, timeout)


def _state(packet: Any) -> tuple[Any, ...] | None:
    notice = packet.get("result") if isinstance(packet, dict) and packet.keys() == {"result"} else None
    if not isinstance(notice, dict):
        return None
    kind, epoch, phase, seq = (notice.get(key) for key in ("type", "epoch", "phase", "seq"))
    if not all(isinstance(value, str) for value in (kind, epoch, phase)) or type(seq) is not int:
        return None
    return kind, epoch, phase, seq


class SharedProbe:
    """The last probe, for requests that were waiting when it began; guarded by ``_refresh_lock``.

    Only ``started`` is read without the lock, by a request before it waits.
    """

    def __init__(self) -> None:
        self.started = 0
        self.kept: tuple[_Binding, CatalogView, int, Backend] | None = None

    def begin(self) -> None:
        self.started += 1
        self.kept = None

    def keep(self, binding: _Binding, view: CatalogView, session: int, backend: Backend) -> None:
        self.kept = (binding, view, session, backend)

    def serves(self, seen: int, binding: _Binding, view: CatalogView, session: int) -> Backend | None:
        if self.kept is None or self.started <= seen:
            return None
        kept_binding, kept_view, kept_session, backend = self.kept
        if kept_binding is not binding or kept_view is not view or kept_session != session:
            return None
        return backend

    def discard(self) -> None:
        self.kept = None


class HostStream:
    """State of the internal subscription; every field is guarded by the server's ``_refresh_lock``."""

    def __init__(self, server: RequestHttpServer) -> None:
        self._server = server
        self._generation = 0
        self._session = 0
        self._alive = False
        self._last = 0.0
        self._state: tuple[str, str] | None = None
        self._proved: tuple[int, CatalogView] | None = None
        self.probes = SharedProbe()
        self._frames: Any = None
        self._wake = threading.Event()
        self.ended = threading.Event()
        self.local = threading.local()

    def restart(self, binding: _Binding | None) -> None:
        """Bump the generation and stop the current stream; open one for ``binding`` if given."""
        self._generation += 1
        self._alive, self._proved, self._state = False, None, None
        self._wake.set()
        self._wake = threading.Event()
        self.ended.clear()
        if (frames := self._frames) is not None:
            self._frames = None
            frames.close()
        config = None if binding is None else binding.config
        if config is None or config.principal_kind != "local-gui":
            return
        if hasattr(binding.request_once, "stream_proof"):
            binding.request_once.stream_proof = lambda: self.proof(binding)
        params = {} if config.owner is None else {"from": canonical_user_uri(config.owner)}
        thread = threading.Thread(
            target=self._run, args=(self._generation, self._wake, config.socket_path, params),
            name="gui-host-stream", daemon=True,
        )
        thread.start()

    def session(self) -> int:
        return self._session if self._alive else -1

    def prove(self, session: int, view: CatalogView) -> None:
        if session >= 0 and self._alive and session == self._session:
            self._proved = (session, view)

    def proves(self, view: CatalogView) -> bool:
        backend = view.backend
        return (self._alive and time.monotonic() - self._last < HEALTH_SECONDS
                and self._state == (backend.epoch, backend.phase) and self._proved == (self._session, view))

    def proof(self, binding: _Binding) -> tuple[int, int] | None:
        """A token while this stream proves the installed view of ``binding``; taken under the lock."""
        server = self._server
        with server._refresh_lock:
            view = server._view
            if server._binding is not binding or view is None or not self.proves(view):
                return None
            return self._generation, self._session

    def require_owner(self, binding: _Binding, route: Any) -> None:
        """After a skipped probe, verify the owner for a route the daemon cannot bind to it."""
        config = binding.config
        if (not getattr(self.local, "skipped", False) or config.owner is None or route is None
                or route.name == "targets" or route.http_binding["identity"]["mode"] in _OWNER_SELECTORS):
            return
        try:
            status = binding.request_once("onboarding.status", {}, socket_path=config.socket_path, timeout=_OWNER_SECONDS)
        except Exception as error:
            raise HttpFailure(ipc_errors.DAEMON_UNAVAILABLE, "the GUI owner cannot be verified",
                              dispatch="not-dispatched") from error
        if not isinstance(status, dict) or status.get("owner") != config.owner:
            with self._server._refresh_lock:
                self._server._needs_rehandshake = True
            raise HttpFailure(ipc_errors.DAEMON_UNAVAILABLE, "the GUI owner cannot be verified",
                              dispatch="not-dispatched")

    def watch(self) -> str | None:
        """For the principal watcher: ``ended`` once after an end, ``healthy`` while alive."""
        if self.ended.is_set():
            self.ended.clear()
            return "ended"
        view = self._server._view
        if (self._alive and time.monotonic() - self._last < HEALTH_SECONDS and view is not None
                and self._state == (view.backend.epoch, view.backend.phase)):
            return "healthy"
        return None

    def _submit(self, generation: int, packet: Any) -> bool:
        server = self._server
        with server._refresh_lock:
            if generation != self._generation:
                return False
            now = time.monotonic()
            if self._alive and packet == {"heartbeat": True}:
                self._last = now
                return True
            if (state := None if packet is None else _state(packet)) is None:
                if self._alive:
                    self._alive, self._proved = False, None
                    server._needs_rehandshake = True
                    self.ended.set()
                return False
            kind, epoch, phase, seq = state
            if seq == 1:
                self._session += 1
                self._alive, self._proved = True, None
            elif not self._alive:
                return False
            self._last, self._state = now, (epoch, phase)
            view = server._view
            moved = view is not None and (view.backend.epoch, view.backend.phase) != (epoch, phase)
            if kind == "catalog" or view is None or moved:
                self._proved = None
                server._needs_rehandshake = True
            if moved:
                self.ended.set()
            return kind != "catalog"

    def _run(self, generation: int, wake: threading.Event, socket_path, params: dict[str, Any]) -> None:
        delay = BACKOFF_SECONDS[0]
        while not wake.is_set():
            try:
                frames = open_frames(socket_path, params, 5.0)
            except Exception:
                wake.wait(delay)
                delay = min(delay * 2, BACKOFF_SECONDS[1])
                continue
            opened = current = False
            try:
                with self._server._refresh_lock:
                    current = generation == self._generation
                    if current:
                        self._frames = frames
                while current and self._submit(generation, frames.read(_READ_SECONDS)):
                    opened = True
            except Exception:
                pass
            finally:
                frames.close()
                self._submit(generation, None)
            if not current:
                return
            if opened:
                delay = BACKOFF_SECONDS[0]
            else:
                wake.wait(delay)
                delay = min(delay * 2, BACKOFF_SECONDS[1])
