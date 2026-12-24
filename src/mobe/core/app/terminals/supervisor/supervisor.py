"""Private hc core lifecycle supervision.

Decision record (S3, 2026-11-27 design; bounded waits 2026-12-03)
- Every wait this supervisor performs on a request's call chain is
  bounded.  The pinned copy is acquired on the supervisor's own worker
  (design proposal P5: a start request only waits for the copy to be
  ready) and the request waits for it at most ``acquire_timeout``
  seconds, both when it starts the core and when it switches a running
  core to the pinned version.  ``Future.result`` without a timeout was
  rejected by ``check_unbounded_waits`` when the branch met dev; the
  design says this line adds no entry to that baseline, so the wait was
  bounded instead.  A timed-out wait raises ``TimeoutError`` and leaves
  the worker running; a later request finds the copy and starts the
  core, and a compatible running core keeps serving in degraded mode.
- ``acquire_timeout`` defaults to 30 seconds.  That number is this
  merge's choice, not the design's: the downloader's own socket timeout
  is 30 seconds and a pinned archive is 3 to 6 MiB.  It bounds what a
  request waits, not what a download may take.
- The worker is a daemon thread and a daemon stop does not wait for it
  (#2853): a download has up to three attempts and no limit in total.
  Leaving it is safe, because the copy is unpacked in a staging folder
  and put in place by one rename.  Whoever waits for the copy is told at
  once that it is cancelled.
- ``startup_timeout`` bounds the wait for the core's socket after
  ``server start`` and after ``server restart``, in one attempt with no
  retry loop; the idle stop waits at most one second for the socket to
  close, reusing the same value.  It is the one symbol of this module
  registered in ``tests/supervision_exemptions.json``.

Unused core (#2459)
- A core without a terminal is stopped.  ``hold`` counts a launch as under
  way from before it starts the core until it is over, then asks
  ``stop_if_unused``.  That lists the terminals again and stops only when
  none is listed and no launch is counted; any doubt keeps the core.
- It holds ``_lifecycle_lock``, which starting the core and running a
  terminal take too, so a launch that begins meanwhile waits and then
  starts a new core.
- The copy is waited for before that lock, never under it: a stop of a
  terminal takes the lock and must not wait for a download.
- Before a stop or a restart the socket must be exactly the one computed from
  this home, and, links resolved, not the account's default hc socket.  A
  linked state folder is therefore no obstacle.  On Windows the pipe name
  comes from that path.
- The listing before a stop waits ``_UNUSED_LIST_SECONDS`` only; no answer
  keeps the core.
"""

from __future__ import annotations

from concurrent.futures import CancelledError, Future, InvalidStateError
from contextlib import contextmanager
from dataclasses import dataclass, replace
import os
from pathlib import Path
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal
from mobe.kernel import cleanup_private_hc_runtime_dirs
from mobe.kernel import hc_bin_root
from mobe.kernel import hc_core_socket_path
from mobe.kernel import hc_session_name

from ..acquisition import HcLock
from ..acquisition import ensure_pinned_hc_installed
from ..acquisition import remove_hc_version_dir
from ..client import HcClient
from ..client import HcEventSubscription
from ..client import HcHeartbeatTimeout
from ..client import HcStreamEvent
from ..client import HcTransportError
from ..client import TerminalRecord
from ..client import probe_socket_alive
from .environment import build_private_hc_environment
from .environment import is_default_hc_socket
from .environment import write_private_hc_config
from .naming import member_terminal_labels
from .naming import member_terminal_name
from .naming import reconcile_orphan_terminals
from .observations import member_observations


_UNUSED_LOCK_SECONDS = 1.0
_UNUSED_LIST_SECONDS = 2.0


class HcGenerationIncompatibleError(RuntimeError):
    """Raised when a private core belongs to a different hc generation."""


class HcStartFailedError(RuntimeError):
    """The hc program is there but refused to start; waiting longer does not help."""


@dataclass(frozen=True, slots=True)
class SupervisorSnapshot:
    """Public state of the private core supervisor."""

    running: bool
    core_version: str | None
    pinned_version: str
    version_lagging: bool
    generation_incompatible: bool
    pending_old_versions: tuple[str, ...]
    runtime_cleanup_warnings: tuple[str, ...]
    tracked_terminals: tuple[str, ...]


class PrivateCoreSupervisor:
    """Own one private hc core and its daemon-owned terminal records."""

    def __init__(
        self,
        home: Path,
        *,
        lock: HcLock,
        source_env: Mapping[str, str] | None = None,
        passthrough_env: Mapping[str, str] | None = None,
        client_factory: Callable[[Path], HcClient] | None = None,
        acquirer: Callable[[], Path] | None = None,
        launcher: Callable[[Sequence[str], Mapping[str, str]], Any] | None = None,
        restart_runner: Callable[[Sequence[str], Mapping[str, str]], Any] | None = None,
        cleanup: Callable[[str], Sequence[Path]] | None = None,
        version_remover: Callable[[str, Path], bool] | None = None,
        active_launch_rows: Iterable[Any] | None = None,
        active_launch_rows_source: Callable[[], Iterable[Any]] | None = None,
        subscription_timeout: float = 0.2,
        startup_timeout: float = 5.0,
        acquire_timeout: float = 30.0,
        log: Callable[..., None] | None = None,
    ) -> None:
        self._log = log
        self.home = Path(home).resolve()
        self.lock = lock
        self._source_env = dict(os.environ if source_env is None else source_env)
        self._passthrough_env = dict(passthrough_env or {})
        self._environment = build_private_hc_environment(
            self.home, self._source_env, passthrough=self._passthrough_env
        )
        write_private_hc_config(self.home)
        self._socket = hc_core_socket_path(self.home)
        self._client_factory = client_factory or (lambda path: HcClient(path))
        self._client: HcClient | None = None
        self._acquirer = acquirer or (
            lambda: ensure_pinned_hc_installed(
                self.home, lock=self.lock, environ=self._source_env
            )
        )
        self._launcher = launcher or self._default_launcher
        self._restart_runner = restart_runner or self._default_restart_runner
        self._cleanup = cleanup or cleanup_private_hc_runtime_dirs
        self._version_remover = version_remover or (
            lambda version, home: remove_hc_version_dir(version, home)
        )
        if active_launch_rows_source is not None:
            self._active_launch_rows = active_launch_rows_source
        else:
            rows = tuple(active_launch_rows or ())
            self._active_launch_rows = lambda: rows
        self._subscription_timeout = subscription_timeout
        self._startup_timeout = startup_timeout
        self._acquire_timeout = acquire_timeout
        self._acquire_future: Future[Path] | None = None
        self._subscription: HcEventSubscription | None = None
        self._subscription_thread: threading.Thread | None = None
        self._state_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._status_core_id: str | None = None
        self._tracked: dict[str, TerminalRecord] = {}
        self._pending_events: dict[str, set[str]] = {}
        self._pending_launches = 0
        self._running = False
        self._core_version: str | None = None
        self._version_lagging = False
        self._generation_incompatible = False
        self._pending_old_versions: set[str] = set()
        self._runtime_cleanup_warnings: tuple[str, ...] = ()
        self._closed = False

    def snapshot(self) -> SupervisorSnapshot:
        with self._state_lock:
            return SupervisorSnapshot(
                running=self._running,
                core_version=self._core_version,
                pinned_version=self.lock.version,
                version_lagging=self._version_lagging,
                generation_incompatible=self._generation_incompatible,
                pending_old_versions=tuple(sorted(self._pending_old_versions)),
                runtime_cleanup_warnings=self._runtime_cleanup_warnings,
                tracked_terminals=tuple(sorted(self._tracked)),
            )

    def core_absent(self) -> bool:
        try:
            return not any(path == self._socket or path.match("hc.holder.*.sock") for path in self._socket.parent.iterdir())
        except FileNotFoundError:
            return True

    def member_snapshot(
        self, key: MemberTerminalKey,
    ) -> tuple[ObservedTerminal, ...] | None:
        """Read one member from this home's compatible core without starting it."""
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys: Sequence[MemberTerminalKey]) -> tuple[ObservedTerminal, ...] | None:
        """Read every requested role from one enumeration on the same core."""
        client = self._client_factory(self._socket)
        try:
            hello = client.hello()
            if hello.generation != self.lock.generation or not hello.core.id:
                return None
            records = client.terminal_list(all=True)
            after = client.hello()
            if (after.core.id, after.generation) != (hello.core.id, hello.generation):
                return None
        except HcTransportError:
            return None
        result = []
        for key in keys:
            role = member_observations(records, key, hello.core.id)
            if role is None:
                return None
            result.extend(role)
        return tuple(result)

    def member_status(self, observed: ObservedTerminal) -> tuple[str, str | None, int] | None:
        """Read a current launch's self-report from the supervisor's stream cache."""
        with self._state_lock:
            if (self._closed or not self._running or self._generation_incompatible
                    or not observed.core_id or self._status_core_id != observed.core_id):
                return None
            record = self._tracked.get(observed.ref)
            if record is None or record.state != 'live' or not observed.launch_id or not observed.process_pid:
                return None
            if member_observations((record,), observed.key, observed.core_id) != (observed,):
                return None
            status, since = record.status, record.status_ms
            if status is None or type(since) is not int or since < 0:
                return None
            if status.state not in {'working', 'idle', 'done', 'error', 'blocked'}:
                return None
            kind = status.kind if status.state == 'blocked' and status.kind in {'permission', 'question', 'auth'} else None
            return status.state, kind, since

    def observe_existing_member(self, observed: ObservedTerminal) -> None:
        """Subscribe on adoption without starting a missing core."""
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed or (self._subscription is not None and self._status_core_id == observed.core_id):
                    return
            client = self._client_factory(self._socket)
            hello = client.hello()
            if hello.core.id != observed.core_id or hello.generation != self.lock.generation:
                raise HcTransportError('member core changed during adoption')
            self._adopt_connected(client, hello)

    def probe_on_restore(self) -> SupervisorSnapshot:
        """Adopt a live socket without starting hc when no work is requested."""
        if not probe_socket_alive(self._socket):
            return self.snapshot()
        self.ensure_running()
        return self.snapshot()

    def ensure_running(self, *, wanted: Callable[[], bool] = lambda: True) -> HcClient:
        """The running core; it is started only while *wanted* still says so once the copy is there."""
        copy = self._await_copy()
        with self._lifecycle_lock:
            return self._ensure_running(wanted, copy)

    def _await_copy(self) -> Future[Path] | None:
        """Wait for the pinned copy if the core to come needs it; how it ended is read under the lock."""
        with self._state_lock:
            if self._closed:
                return None
        if probe_socket_alive(self._socket):
            try:
                if self._client_factory(self._socket).hello().version == self.lock.version:
                    return None
            except HcTransportError:
                pass
        copy = self._acquire()
        try:
            copy.exception(timeout=self._acquire_timeout)
        except (CancelledError, TimeoutError):
            pass
        return copy

    def _copy(self, waited: Future[Path] | None) -> Path:
        """The pinned executable; after a wait before the lock there is no second one under it."""
        if waited is not None:
            return waited.result(timeout=0)
        return self._acquire().result(timeout=self._acquire_timeout)

    def _ensure_running(self, wanted: Callable[[], bool], copy: Future[Path] | None) -> HcClient:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("private hc supervisor is closed")
        client = self._client_factory(self._socket)
        if probe_socket_alive(self._socket):
            with self._state_lock:
                self._client = client
            try:
                hello = client.hello()
            except HcTransportError:
                with self._state_lock:
                    self._client = None
            else:
                if hello.version != self.lock.version:
                    self._connect_old_core(client, hello, wanted, copy)
                else:
                    self._adopt_connected(client, hello)
                if self._generation_incompatible:
                    raise HcGenerationIncompatibleError(
                        "private hc core generation is incompatible with the pinned lock"
                    )
                return client
        executable = self._copy(copy)
        self._require_wanted(wanted)
        try:
            started = self._launcher((str(executable), "server", "start"), self._environment)
        except OSError as error:
            raise HcStartFailedError("private hc core cannot be executed") from error
        client = self._wait_for_client(started)
        hello = client.hello()
        if hello.version != self.lock.version or hello.generation != self.lock.generation:
            raise HcStartFailedError("started private hc core does not match the pinned lock")
        self._adopt_connected(client, hello)
        return client

    def _require_wanted(self, wanted: Callable[[], bool]) -> None:
        """The copy may have taken long; a daemon that stops meanwhile starts or restarts nothing."""
        with self._state_lock:
            closed = self._closed
        if closed or not wanted():
            raise RuntimeError("private hc core is no longer wanted")

    def ensure_running_and_run_terminal(
        self,
        argv: Sequence[str],
        *,
        agent_id: str,
        member: str,
        role: str,
        spec_digest: str,
        launch_id: UUID | None = None,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        keep: bool = False,
        size: Mapping[str, int] | None = None,
    ) -> TerminalRecord:
        with self.launching():
            copy = self._await_copy()
            with self._lifecycle_lock:
                client = self._ensure_running(lambda: True, copy)
                with self._state_lock:
                    if self._generation_incompatible:
                        raise HcGenerationIncompatibleError(
                            "new terminals are refused while hc generation is incompatible"
                        )
                labels = member_terminal_labels(agent_id, member, role, spec_digest)
                labels["mobe.launch_id"] = (launch_id or uuid4()).hex
                labels["mobe.hc_version"] = self._core_version
                terminal = client.terminal_run(
                    argv,
                    cwd=cwd,
                    env=env,
                    labels=labels,
                    name=member_terminal_name(agent_id, member, role),
                    keep=keep,
                    no_parent=True,
                    no_notify=True,
                    size=size,
                )
                terminal = self._reconcile_terminal_after_run(client, terminal)
                with self._state_lock:
                    if terminal.state != "removed":
                        self._tracked[terminal.address] = terminal
                return terminal

    def hold(self) -> Callable[[], None]:
        """Count one launch as under way until the returned function is called; it then stops an unused core."""
        with self._state_lock:
            self._pending_launches += 1
        held = True

        def release() -> None:
            nonlocal held
            with self._state_lock:
                if not held:
                    return
                held = False
                self._pending_launches -= 1
            self.stop_if_unused()

        return release

    @contextmanager
    def launching(self) -> Iterator[None]:
        release = self.hold()
        try:
            yield
        finally:
            release()

    def stop_if_unused(self) -> bool:
        """Stop a core that surely holds no terminal; says if it did.  Never raises."""
        if not self._lifecycle_lock.acquire(timeout=_UNUSED_LOCK_SECONDS):
            return False
        try:
            with self._state_lock:
                if self._closed or self._pending_launches or self._tracked:
                    return False
            if not self._own_endpoint(self._socket) or not probe_socket_alive(self._socket):
                return False
            listing = self._client_factory(self._socket)
            listing.timeout = _UNUSED_LIST_SECONDS
            if listing.hello().generation != self.lock.generation or listing.terminal_list(all=True):
                return False
            return self._stop_core(self._client_factory(self._socket))
        except Exception as error:  # noqa: BLE001 - a caller's own error must stay the one it sees
            self._warn("member.terminal.host_stop_failed", errorType=type(error).__name__, error=str(error)[:300])
            return False
        finally:
            self._lifecycle_lock.release()

    def _warn(self, event: str, **fields: Any) -> None:
        if self._log is None:
            return
        try:
            self._log(event, **fields)
        except Exception:  # noqa: BLE001 - logging never changes the outcome
            return

    def _own_endpoint(self, endpoint: Path) -> bool:
        """Whether a stop sent to *endpoint* reaches this home's own core; a refusal is logged."""
        if endpoint == hc_core_socket_path(self.home) and not is_default_hc_socket(endpoint, self._source_env):
            return True
        self._warn("member.terminal.host_stop_refused", socket=str(endpoint), home=str(self.home))
        return False

    def _own_core(self, client: Any) -> bool:
        return self._own_endpoint(Path(getattr(client, "socket_path", self._socket)))

    def _stop_core(self, client: HcClient) -> bool:
        if not self._own_core(client):
            return False
        client.server_stop()
        deadline = time.monotonic() + min(self._startup_timeout, 1.0)
        while time.monotonic() < deadline and probe_socket_alive(self._socket):
            time.sleep(0.01)
        failures = tuple(self._cleanup(hc_session_name(self.home)))
        with self._state_lock:
            self._running = False
            self._subscription = None
            self._tracked = {}
            self._runtime_cleanup_warnings = tuple(str(item) for item in failures)
        return True

    def viewer_executable(self) -> Path:
        return self._acquire().result(timeout=self._acquire_timeout)

    def start_viewer(self, executable: Path, address: str, tty_fd: int) -> subprocess.Popen:
        return subprocess.Popen(
            [str(executable), "attach", address], env=self._environment,
            stdin=tty_fd, stdout=tty_fd, stderr=tty_fd, close_fds=True,
        )

    def stop_member_terminal(self, observed: ObservedTerminal, *, ended_only: bool = False) -> None:
        """Stop and remove only the identified terminal on the observed core connection."""
        with self._lifecycle_lock:
            client = self._client_factory(self._socket)
            hello = client.hello()
            if hello.generation != self.lock.generation or hello.core.id != observed.core_id:
                raise RuntimeError("Cannot stop a terminal after the core identity changed")
            record = client.terminal_get(observed.ref)
            matches = member_observations((record,), observed.key, hello.core.id)
            if not matches or not observed.launch_id or matches[0].launch_id != observed.launch_id:
                raise RuntimeError("Cannot stop a different member launch")
            if ended_only and record.state != "finished":
                return
            if record.state == "live":
                client.terminal_kill(record.address)
            client.terminal_rm(record.address)
            with self._state_lock:
                self._tracked.pop(record.address, None)
            self._maybe_stop_when_idle()

    def remove_terminal(self, terminal: str) -> Mapping[str, Any]:
        with self._lifecycle_lock:
            client = self._require_client()
            result = client.terminal_rm(terminal)
            with self._state_lock:
                self._tracked.pop(terminal, None)
            self._maybe_stop_when_idle()
            return result

    def _reconcile_terminal_after_run(
        self, client: HcClient, terminal: TerminalRecord
    ) -> TerminalRecord:
        current = terminal
        for _attempt in range(20):
            try:
                current = client.terminal_get(terminal.address)
                break
            except HcTransportError:
                with self._state_lock:
                    if terminal.address in self._pending_events:
                        break
                time.sleep(0.01)
        with self._state_lock:
            events = self._pending_events.pop(terminal.address, set())
        if "removed" in events:
            return replace(current, state="removed")
        if "lost" in events:
            return replace(current, state="lost")
        if "finished" in events:
            return replace(current, state="finished")
        return current

    def reconcile_versions(self) -> None:
        client = self._require_client()
        status = client.server_status()
        if not all(holder.current for holder in status.holders):
            return
        with self._state_lock:
            pending = tuple(self._pending_old_versions)
            self._pending_old_versions.clear()
        for version in pending:
            self._version_remover(version, self.home)
        if not pending:
            bin_root = hc_bin_root(self.home)
            if bin_root.is_dir():
                for candidate in bin_root.iterdir():
                    if candidate.is_dir() and candidate.name != self.lock.version and not candidate.name.startswith("."):
                        self._version_remover(candidate.name, self.home)

    def close_for_daemon_shutdown(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            subscription = self._subscription
            self._subscription = None
        if subscription is not None:
            subscription.close()
        thread = self._subscription_thread
        if thread is not None:
            thread.join(timeout=2)
        with self._state_lock:
            acquiring = self._acquire_future
        if acquiring is not None:
            acquiring.cancel()

    def _connect_old_core(
        self, client: HcClient, hello: Any, wanted: Callable[[], bool], copy: Future[Path] | None,
    ) -> None:
        try:
            executable = self._copy(copy)
        except BaseException:
            with self._state_lock:
                self._core_version = hello.version
                self._running = True
                if hello.generation == self.lock.generation:
                    self._version_lagging = True
                    self._generation_incompatible = False
                    self._start_subscription(client)
                    return
                self._generation_incompatible = True
                self._start_subscription(client)
                return
        self._require_wanted(wanted)
        if not self._own_core(client):
            raise HcStartFailedError("private hc core socket is not the one of this home; it is not restarted")
        self._restart_runner(
            (str(executable), "server", "restart"),
            self._environment,
        )
        refreshed = self._wait_for_client()
        refreshed_hello = refreshed.hello()
        if refreshed_hello.version != self.lock.version:
            raise RuntimeError("private hc core did not switch to the pinned version")
        if refreshed_hello.generation != self.lock.generation:
            with self._state_lock:
                self._generation_incompatible = True
            raise HcGenerationIncompatibleError(
                "private hc core generation is incompatible after version switch"
            )
        with self._state_lock:
            self._pending_old_versions.add(hello.version)
            self._version_lagging = False
            self._generation_incompatible = False
        self._adopt_connected(refreshed, refreshed_hello)

    def _adopt_connected(self, client: HcClient, hello: Any) -> None:
        with self._state_lock:
            self._client = client
            self._core_version = hello.version
            self._running = True
            self._version_lagging = hello.version != self.lock.version
            self._generation_incompatible = hello.generation != self.lock.generation
        self._start_subscription(client)
        if not self._generation_incompatible:
            self._reconcile_orphans(client)
            if self.snapshot().running:
                self.reconcile_versions()

    def _reconcile_orphans(self, client: HcClient) -> None:
        with self._lifecycle_lock:
            with self._state_lock:
                terminals = tuple(self._tracked.values())
            orphaned = reconcile_orphan_terminals(terminals, self._active_launch_rows())
            for address in orphaned:
                try:
                    client.terminal_kill(address)
                    client.terminal_rm(address)
                except HcTransportError:
                    continue
                with self._state_lock:
                    self._tracked.pop(address, None)
            if orphaned:
                self._maybe_stop_when_idle()

    def _start_subscription(self, client: HcClient) -> None:
        with self._state_lock:
            old = self._subscription
            self._subscription = None
            self._status_core_id = None
        if old is not None:
            old.close()
        subscription, core_id = self._open_subscription(client)
        with self._state_lock:
            self._subscription = subscription
            self._status_core_id = core_id
            self._tracked = {item.address: item for item in subscription.snapshot.terminals}
        thread = threading.Thread(
            target=self._follow_events,
            args=(client, subscription),
            name="hc-events-follower",
            daemon=True,
        )
        self._subscription_thread = thread
        thread.start()

    def _open_subscription(self, client: HcClient) -> tuple[HcEventSubscription, str | None]:
        before = client.hello()
        subscription = HcEventSubscription(client, read_timeout=self._subscription_timeout)
        try:
            after = client.hello()
            if (before.core.id, before.generation) != (after.core.id, after.generation):
                raise HcTransportError('core changed during subscription')
        except Exception:
            subscription.close()
            raise
        return subscription, before.core.id if before.generation == self.lock.generation else None

    def _follow_events(self, client: HcClient, subscription: HcEventSubscription) -> None:
        delay = 0.05
        while True:
            with self._state_lock:
                if self._closed or self._subscription is not subscription:
                    return
            try:
                event = subscription.next_event()
            except HcHeartbeatTimeout:
                continue
            except HcTransportError:
                with self._state_lock:
                    if self._closed or self._subscription is not subscription:
                        return
                    self._status_core_id = None
                subscription.close()
                try:
                    fresh, core_id = self._open_subscription(client)
                except HcTransportError:
                    time.sleep(delay)
                    delay = min(delay * 2, 0.5)
                    continue
                with self._state_lock:
                    if self._closed or self._subscription is not subscription:
                        fresh.close()
                        return
                    self._subscription = subscription = fresh
                    self._status_core_id = core_id
                    self._tracked = {item.address: item for item in fresh.snapshot.terminals}
                delay = 0.05
                continue
            self._apply_event(event, subscription)

    def _apply_event(self, event: HcStreamEvent, subscription: HcEventSubscription) -> None:
        if event.type == 'status' and event.terminal:
            with self._lifecycle_lock:
                self._refresh_status(subscription, event.terminal)
            return
        if event.type == "missed" and event.snapshot is not None:
            with self._state_lock:
                if self._subscription is not subscription:
                    return
                self._tracked = {
                    item.address: item for item in event.snapshot.terminals
                }
            self._reconcile_orphans(self._require_client())
            self._maybe_stop_when_idle()
            return
        terminal = event.terminal
        if terminal is None:
            return
        with self._state_lock:
            if self._subscription is not subscription:
                return
            current = self._tracked.get(terminal)
            if event.type == "removed":
                self._tracked.pop(terminal, None)
                if current is None:
                    self._pending_events.setdefault(terminal, set()).add("removed")
            elif event.type in {"finished", "lost"}:
                if current is None:
                    self._pending_events.setdefault(terminal, set()).add(event.type)
                else:
                    self._tracked[terminal] = replace(current, state=event.type)
        if event.type == "removed":
            self._maybe_stop_when_idle()

    def _refresh_status(self, subscription: HcEventSubscription, terminal: str) -> None:
        """The pinned core puts status_ms on terminal.get, outside the status event."""
        with self._state_lock:
            client = self._client
            core_id = self._status_core_id
            if self._subscription is not subscription or client is None or core_id is None:
                return
        try:
            record = client.terminal_get(terminal)
            if client.hello().core.id != core_id:
                record = None
        except (HcTransportError, KeyError, TypeError, ValueError, OverflowError):
            record = None
        with self._state_lock:
            if self._subscription is not subscription:
                return
            current = self._tracked.get(terminal)
            if current is None:
                return
            if (record is None or record.state != 'live' or record.pid != current.pid
                    or record.labels != current.labels or record.name != current.name):
                self._tracked[terminal] = replace(current, status=None, status_ms=None)
            else:
                self._tracked[terminal] = replace(current, status=record.status, status_ms=record.status_ms)

    def _maybe_stop_when_idle(self) -> None:
        with self._lifecycle_lock:
            with self._state_lock:
                if (
                    not self._running
                    or self._pending_launches
                    or self._pending_events
                    or self._tracked
                ):
                    return
                client = self._client
            if client is not None:
                self._stop_core(client)

    def _acquire(self) -> Future[Path]:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("private hc supervisor is closed")
            if self._acquire_future is None or self._acquire_future.done():
                self._acquire_future = Future()
                threading.Thread(
                    target=self._run_acquirer, args=(self._acquire_future,), name="hc-acquirer", daemon=True
                ).start()
            return self._acquire_future

    def _run_acquirer(self, future: Future[Path]) -> None:
        try:
            settle, value = future.set_result, self._acquirer()
        except BaseException as error:  # noqa: BLE001 - whoever waits gets it
            settle, value = future.set_exception, error
        try:
            settle(value)
        except InvalidStateError:
            return

    def _wait_for_client(self, started: Any = None) -> HcClient:
        exit_code = getattr(started, "poll", lambda: None)
        deadline = time.monotonic() + self._startup_timeout
        while time.monotonic() < deadline:
            if probe_socket_alive(self._socket):
                return self._client_factory(self._socket)
            if exit_code() not in (None, 0):
                raise HcStartFailedError(f"private hc core start ended with code {exit_code()}")
            time.sleep(0.01)
        raise RuntimeError("private hc core did not open its socket")

    def _require_client(self) -> HcClient:
        with self._state_lock:
            client = self._client
        if client is None:
            raise RuntimeError("private hc core is not running")
        return client

    @staticmethod
    def _default_launcher(argv: Sequence[str], env: Mapping[str, str]) -> Any:
        return subprocess.Popen(list(argv), env=dict(env), close_fds=True)

    @staticmethod
    def _default_restart_runner(argv: Sequence[str], env: Mapping[str, str]) -> Any:
        return subprocess.run(list(argv), env=dict(env), check=True, timeout=30)


__all__ = [
    "HcGenerationIncompatibleError",
    "HcStartFailedError",
    "PrivateCoreSupervisor",
    "SupervisorSnapshot",
]
