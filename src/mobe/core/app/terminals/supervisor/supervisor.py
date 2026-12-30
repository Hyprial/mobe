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
- Events of an unknown terminal are kept only while a launch is pending,
  because only a launch can still ask for them. The core also reports the
  removal of a terminal that this supervisor has just removed itself; kept,
  that event would hold back the idle stop for good.
- A start may wait long for the lifecycle lock or the core.  A daemon that
  began to stop meanwhile runs no terminal: ``wanted`` is asked once more
  directly before the run, in the one place every start passes (#2853).
  ``HcNotWantedError`` says that no terminal was run, so the caller can remove
  the files it prepared.
  The same question comes before a missing core is started.
- A very small gap stays between that question and the run.  A program started
  in it is ended again, or it runs on and the next daemon adopts it.  A core
  started just before the stop runs on without terminals; the next daemon adopts it.
- Member stop confirmation and idle core shutdown are separate (#2827):
  ``stop_member_terminal`` confirms identity and non-unknown evidence on a fresh
  ``terminal.get``, refuses ``ended_only`` on a live terminal, verifies
  ``terminal.kill`` leaves ``live`` before ``terminal.rm``, and pops ``_tracked``
  only after confirmed removal.  Post-removal ``_maybe_stop_when_idle`` is
  best-effort: a failed ``server.stop`` or lingering core socket logs a warning
  and preserves real core running state without reversing the confirmed member stop.
"""

from __future__ import annotations

from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, replace
import logging
import os
from pathlib import Path
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import cleanup_private_hc_runtime_dirs
from mobe.kernel import hc_bin_root
from mobe.kernel import hc_core_socket_path
from mobe.kernel import hc_session_name
from mobe.kernel import ipc_errors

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
from .environment import launch_environment
from .environment import write_private_hc_config
from .naming import member_terminal_labels
from .naming import member_terminal_name
from .naming import parse_member_terminal_labels
from .naming import reconcile_orphan_terminals
from .observations import member_observations


_NOT_WANTED = "mobe is stopping. The Agent was not started."
_LOG = logging.getLogger(__name__)


class TerminalStopUnconfirmedError(RuntimeError):
    """Raised when the supervisor cannot confirm a member terminal stop or removal."""


class TerminalStopRefusedError(TerminalStopUnconfirmedError):
    """Raised when a member terminal stop is explicitly refused by guard or hc policy."""


class HcGenerationIncompatibleError(RuntimeError):
    """Raised when a private core belongs to a different hc generation."""


class HcStartFailedError(RuntimeError):
    """The hc program is there but refused to start; waiting longer does not help."""


class HcNotWantedError(RuntimeError):
    """The daemon began to stop first.  The Agent did not fail, so its stored state must stay as it is."""

    code = ipc_errors.HARNESS_RUNTIME_CLOSING
    start_precondition_failure = True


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


_FOLDER_QUESTION = "trust this folder"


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
        preserved_terminals_source: Callable[[], Iterable[tuple[str, str, str, str, str]]] | None = None,
        subscription_timeout: float = 0.2,
        startup_timeout: float = 5.0,
        acquire_timeout: float = 30.0,
    ) -> None:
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
        self._preserved_terminals = preserved_terminals_source or (lambda: ())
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
        self._watchers: list[Callable[[str | None], None]] = []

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

    def _live_record(self, observed: ObservedTerminal) -> TerminalRecord | None:
        """The stream cache's record of a current launch; the caller holds the state lock."""
        if (self._closed or not self._running or self._generation_incompatible
                or not observed.core_id or self._status_core_id != observed.core_id):
            return None
        record = self._tracked.get(observed.ref)
        if record is None or record.state != 'live' or not observed.launch_id or not observed.process_pid:
            return None
        return record if member_observations((record,), observed.key, observed.core_id) == (observed,) else None

    def member_started_ms(self, observed: ObservedTerminal) -> int | None:
        """When hc started a current launch that has no state, None for every other launch."""
        with self._state_lock:
            record = self._live_record(observed)
            return record.created_ms if record is not None and record.status is None else None

    def member_status(self, observed: ObservedTerminal) -> tuple[str, str | None, int] | None:
        """Read a current launch's self-report from the supervisor's stream cache."""
        with self._state_lock:
            record = self._live_record(observed)
            if record is None:
                return None
            status, since = record.status, record.status_ms
            if status is None or type(since) is not int or since < 0:
                return None
            if status.state not in {'working', 'idle', 'done', 'error', 'blocked'}:
                return None
            kind = status.kind if status.state == 'blocked' and status.kind in {'permission', 'question', 'auth'} else None
            if kind == 'permission' and status.msg == _FOLDER_QUESTION:
                kind = 'trust'
            return status.state, kind, since

    def member_records(self) -> dict[MemberTerminalKey, TerminalRecord] | None:
        """What the event stream last said about each member terminal, None while it says nothing."""
        with self._state_lock:
            if self._closed or not self._running or self._generation_incompatible or self._status_core_id is None:
                return None
            records = tuple(self._tracked.values())
        result: dict[MemberTerminalKey, TerminalRecord] = {}
        for record in records:
            labels = parse_member_terminal_labels(record.labels)
            if labels is not None:
                key = MemberTerminalKey(labels['agent_id'], labels['member'], labels['role'])
                if record.state == 'live' or key not in result:
                    result[key] = record
        return result

    def watch(self, changed: Callable[[str | None], None]) -> Callable[[], None]:
        """Call *changed* with the address of each event, or None after a whole new snapshot."""
        self._watchers.append(changed)
        return lambda: self._watchers.remove(changed)

    def _tell(self, terminal: str | None) -> None:
        for changed in tuple(self._watchers):
            changed(terminal)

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
                    self._connect_old_core(client, hello, wanted)
                else:
                    self._adopt_connected(client, hello)
                if self._generation_incompatible:
                    raise HcGenerationIncompatibleError(
                        "private hc core generation is incompatible with the pinned lock"
                    )
                return client
        executable = self._acquire().result(timeout=self._acquire_timeout)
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
        wanted: Callable[[], bool] = lambda: True,
    ) -> TerminalRecord:
        """Run one terminal, unless *wanted* no longer says so once the core is there."""
        with self._state_lock:
            self._pending_launches += 1
        try:
            with self._lifecycle_lock:
                try:
                    client = self.ensure_running(wanted=wanted)
                except Exception as error:
                    if wanted():
                        raise
                    raise HcNotWantedError(_NOT_WANTED) from error
                with self._state_lock:
                    if self._generation_incompatible:
                        raise HcGenerationIncompatibleError(
                            "new terminals are refused while hc generation is incompatible"
                        )
                labels = member_terminal_labels(agent_id, member, role, spec_digest)
                labels["mobe.launch_id"] = (launch_id or uuid4()).hex
                labels["mobe.hc_version"] = self._core_version
                if not wanted():
                    raise HcNotWantedError(_NOT_WANTED)
                argv, env = launch_environment(argv, env, self._environment)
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
                self._maybe_stop_when_idle()
                return terminal
        finally:
            with self._state_lock:
                self._pending_launches -= 1
                if not self._pending_launches:
                    self._pending_events.clear()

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
                raise TerminalStopUnconfirmedError("Cannot stop a terminal after the core identity changed")
            record = client.terminal_get(observed.ref)
            matches = member_observations((record,), observed.key, hello.core.id)
            if not matches or not observed.launch_id or matches[0].launch_id != observed.launch_id:
                raise TerminalStopUnconfirmedError("Cannot stop a different member launch")
            evidence = matches[0].evidence
            if evidence is TerminalEvidence.UNKNOWN:
                raise TerminalStopUnconfirmedError("Cannot confirm member terminal state before stop")
            if ended_only and evidence is TerminalEvidence.LIVE:
                raise TerminalStopRefusedError("Cannot remove a live member terminal under ended_only")
            if evidence is TerminalEvidence.LIVE:
                killed = client.terminal_kill(record.address)
                if killed.state == "live":
                    raise TerminalStopUnconfirmedError("Terminal remained live after terminal.kill")
            client.terminal_rm(record.address)
            with self._state_lock:
                self._tracked.pop(record.address, None)
            self._maybe_stop_when_idle()

    def remove_terminal(self, terminal: str) -> Mapping[str, Any]:
        with self._lifecycle_lock:
            client = self.require_client()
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
        client = self.require_client()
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

    def _connect_old_core(self, client: HcClient, hello: Any, wanted: Callable[[], bool]) -> None:
        try:
            executable = self._acquire().result(timeout=self._acquire_timeout)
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
                core_id = self._status_core_id
            orphaned = reconcile_orphan_terminals(
                terminals,
                self._active_launch_rows(),
                preserved_terminals=self._preserved_terminals(),
                core_id=core_id,
            )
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
        self._tell(None)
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
                self._tell(None)
                continue
            self._apply_event(event, subscription)
            self._tell(None if event.type == "missed" else event.terminal)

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
            self._reconcile_orphans(self.require_client())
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
                if current is None and self._pending_launches:
                    self._pending_events.setdefault(terminal, set()).add("removed")
            elif event.type in {"finished", "lost"}:
                if current is None:
                    if self._pending_launches:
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
            if client is None:
                return
            try:
                client.server_stop()
            except (HcTransportError, OSError) as error:
                _LOG.warning("private hc idle server.stop failed: %s", error)
                with self._state_lock:
                    self._runtime_cleanup_warnings = (
                        *self._runtime_cleanup_warnings,
                        f"idle server.stop failed: {error}",
                    )
                return
            deadline = time.monotonic() + min(self._startup_timeout, 1.0)
            while time.monotonic() < deadline and probe_socket_alive(self._socket):
                time.sleep(0.01)
            if probe_socket_alive(self._socket):
                _LOG.warning("private hc idle server.stop left core socket alive")
                with self._state_lock:
                    self._runtime_cleanup_warnings = (
                        *self._runtime_cleanup_warnings,
                        "idle server.stop left core socket alive",
                    )
                return
            failures = tuple(self._cleanup(hc_session_name(self.home)))
            with self._state_lock:
                self._running = False
                self._subscription = None
                self._runtime_cleanup_warnings = tuple(str(item) for item in failures)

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

    def require_client(self) -> HcClient:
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
    "HcNotWantedError",
    "HcStartFailedError",
    "PrivateCoreSupervisor",
    "SupervisorSnapshot",
]
