# Decision notes (service grant exposing side, 2026-11-26):
# - A desired exposure replayed after a (re)spawn admits nobody: the replay
#   exposes with an empty key set, never "allow". The admission owner derives
#   the real set from the grants and the roster and pushes it once the sidecar
#   is installed, through on_installed. A set remembered from before a restart
#   is not reused here, because a grant revoked while the sidecar was down
#   would then still be admitted.
"""ForwardingSidecarSupervisor and its relaunch state machine."""

from __future__ import annotations
import json
import random
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
import uuid
from enum import StrEnum
from mobe.kernel import (
    ActorSpec, AdmissionResult, DEFAULT_POLICIES,
    FORWARDING_UP_ENV, PROCESS_LIFECYCLE, SupervisionPolicy,
)
from .mailbox import ForwardingMailboxMixin
from .slots.endpoints import (
    ForwardingEndpointsFactory, ForwardingEndpointsPort, ForwardingExposureControl,
)

from .authority import ExposureControl
from .controller import ForwardingControllerAuthority, ForwardingSidecarController
from .policy import ADMISSION_KEYS, ForwardingSidecarError, SidecarCapabilityMissing, sidecar_exposure
from .relaunch import NetworkWait, RelaunchLedger, close_quietly, network_wait_of


_FORWARDING_LAUNCH_KEY = "forwarding-sidecar-relaunch"


class _SupervisorAction(StrEnum):
    SNAPSHOT = "snapshot"
    BEGIN_START = "begin_start"
    BEGIN_RESTART = "begin_restart"
    BEGIN_CLOSE = "begin_close"
    OBSERVE_EXIT = "observe_exit"
    STATUS_FAILURE = "status_failure"
    STATUS_SUCCESS = "status_success"
    RELAUNCH_DUE = "relaunch_due"
    INSTALL = "install"
    ACCOUNT_FAILURE = "account_failure"
    ACCOUNT_WAIT = "account_wait"


@dataclass(frozen=True, slots=True)
class _SupervisorCommand:
    operation_id: str
    action: _SupervisorAction
    token: str = ""
    backend: ForwardingEndpointsPort | None = None
    expected_generation: int = 0
    exit_status: int | None = None
    wait: NetworkWait | None = None


@dataclass(frozen=True, slots=True)
class _SupervisorSnapshot:
    state: str
    failures: int
    backend: ForwardingEndpointsPort | None
    generation: int
    closed: bool
    network_wait: NetworkWait | None


class _SupervisorReply:
    def __init__(self) -> None:
        self.ready = threading.Event()
        self.value: object | None = None
        self.error: BaseException | None = None


class ForwardingSupervisorState:
    """Pure mailbox owner of sidecar incarnation and restart decisions."""

    def __init__(
        self, policy: SupervisionPolicy, jitter_source: Callable[[], float],
        *, actor_host=None,
    ) -> None:
        if actor_host is None:
            raise ValueError("forwarding supervisor state requires an actor host")
        self._policy = policy
        self._ledger = RelaunchLedger(policy, jitter_source)
        self._guard = threading.Lock()
        self._pending: dict[str, _SupervisorReply] = {}
        self._backend: ForwardingEndpointsPort | None = None
        self._installed: dict[str, ForwardingEndpointsPort] = {}
        self._early_exits: dict[str, int] = {}
        self._consecutive = 0
        self._generation = 0
        self._first_happened = False
        self._closed = False
        self._cell = actor_host.spawn(
            ActorSpec(
                name="forwarding-supervisor-state",
                handler_factory=lambda: self._receive,
                mailbox_capacity=64,
            )
        )

    def call(
        self, action: _SupervisorAction, *, token: str = "",
        backend: ForwardingEndpointsPort | None = None,
        expected_generation: int = 0, exit_status: int | None = None, wait: NetworkWait | None = None,
    ) -> object | None:
        command = _SupervisorCommand(
            uuid.uuid4().hex, action, token, backend, expected_generation,
            exit_status, wait,
        )
        reply = _SupervisorReply()
        with self._guard:
            if len(self._pending) >= 64:
                raise TimeoutError("forwarding supervisor state overloaded")
            self._pending[command.operation_id] = reply
            admitted = self._cell.tell(command)
            if admitted is not AdmissionResult.ACCEPTED:
                self._pending.pop(command.operation_id)
                if admitted is AdmissionResult.CLOSED and action is _SupervisorAction.RELAUNCH_DUE:
                    return False
                raise TimeoutError(
                    f"forwarding supervisor state {admitted.value}"
                )
        if not reply.ready.wait(2.0):
            raise TimeoutError(
                f"forwarding state {command.operation_id} remains accepted"
            )
        if reply.error is not None:
            raise reply.error
        return reply.value

    def _receive(self, command: object) -> None:
        if not isinstance(command, _SupervisorCommand):
            raise TypeError("unsupported forwarding state command")
        try:
            value = self._apply(command)
            error = None
        except BaseException as caught:
            value = None
            error = caught
        with self._guard:
            reply = self._pending.pop(command.operation_id, None)
            if reply is not None:
                reply.value = value
                reply.error = error
                reply.ready.set()

    def _apply(self, command: _SupervisorCommand) -> object | None:
        action = command.action
        if action is _SupervisorAction.SNAPSHOT:
            if self._closed:
                state = "failed" if self._ledger.exhausted else "off"
            elif self._backend is not None:
                state = "degraded" if self._consecutive else "running"
            elif not self._first_happened:
                state = "off"
            else:
                state = self._ledger.down_state
            return _SupervisorSnapshot(
                state, self._ledger.failures, self._backend,
                self._generation, self._closed, self._ledger.network_wait,
            )
        if action is _SupervisorAction.BEGIN_START:
            if self._first_happened or self._closed:
                return False
            self._first_happened = True
            return True
        if action is _SupervisorAction.BEGIN_RESTART:
            if self._closed or self._backend is None:
                return None
            backend, self._backend = self._backend, None
            self._consecutive = 0
            return (backend, self._generation)
        if action is _SupervisorAction.BEGIN_CLOSE:
            if self._closed:
                return None
            self._closed = True
            backend, self._backend = self._backend, None
            return backend
        if action is _SupervisorAction.OBSERVE_EXIT:
            if self._closed:
                return ("closed", None)
            backend = self._installed.get(command.token)
            if backend is None:
                self._early_exits[command.token] = command.exit_status or 0
                return ("preinstall", None)
            if self._backend is not backend:
                return ("stale", None)
            self._backend = None
            self._consecutive = 0
            return ("installed", backend)
        if action is _SupervisorAction.STATUS_FAILURE:
            if self._closed or self._backend is None:
                return (0, None)
            self._consecutive += 1
            count = self._consecutive
            backend = self._backend if count > self._policy.max_restarts else None
            if backend is not None:
                self._backend = None
                self._consecutive = 0
            return (count, backend)
        if action is _SupervisorAction.STATUS_SUCCESS:
            if self._closed or not self._consecutive:
                return False
            self._consecutive = 0
            return True
        if action is _SupervisorAction.RELAUNCH_DUE:
            return bool(
                not self._closed and self._backend is None
                and command.expected_generation == self._generation
            )
        if action is _SupervisorAction.INSTALL:
            if (
                self._closed
                or command.expected_generation != self._generation
                or command.token in self._early_exits
            ):
                return (False, self._ledger.failures, 0)
            assert command.backend is not None
            self._backend = command.backend
            self._installed[command.token] = command.backend
            self._generation += 1
            return (True, self._ledger.failures, self._ledger.installed())
        if action is _SupervisorAction.ACCOUNT_FAILURE:
            if self._closed:
                return None
            return (*self._ledger.book(), self._generation)
        if action is _SupervisorAction.ACCOUNT_WAIT:
            return None if self._closed else (*self._ledger.wait(command.wait), self._generation)
        raise TypeError("unsupported forwarding state action")

    def close(self, timeout: float = 5.0) -> bool:
        return self._cell.stop(timeout)


def _environment_controller(
    environ: Mapping[str, str], on_exit: Callable[[int], None]
) -> ForwardingSidecarController:
    return ForwardingSidecarController.from_environment(environ, on_exit=on_exit)


class ForwardingSidecarSupervisor(ForwardingMailboxMixin):
    """Bounded-relaunch owner for the environment-configured sidecar process.

    A sidecar that dies once used to mean forwarding stayed down until the
    daemon restarted. This owner relaunches it under a budget that is not
    invented here: attempt count, window, and backoff curve are
    ``actor_runtime``'s ``PROCESS_LIFECYCLE`` ``SupervisionPolicy`` -- the
    registered budget for child-process restart decisions (supervision
    consolidation standard, 2026-08-29, §1.4). Failure accounting mirrors the
    guardian's: failure timestamps in a sliding window, and more failures than
    ``max_restarts`` inside it is terminal.

    The *first* start is synchronous (Zenoh fixes its connect set when the
    session opens, so the initial attempt belongs on the startup path); every
    relaunch is scheduled on the shared ``GenerationScheduler`` and therefore
    never blocks a caller.
    """

    def __init__(
        self,
        environ: Mapping[str, str],
        *,
        event_log: Callable[..., None],
        policy: SupervisionPolicy | None = None,
        controller_factory: Callable[
            [Mapping[str, str], Callable[[int], None]], Any
        ] = _environment_controller,
        scheduler: Any | None = None,
        actor_host=None,
        jitter_source: Callable[[], float] = random.random,
        own_io: bool = False,
        desired_exposures: Callable[[], Sequence[Mapping[str, object]]] | None = None,
        desired_mobile_exposure: Callable[[], tuple[int, str] | None] | None = None,
        slots: Callable[[], tuple[str, ...]] | None = None,
        slot_transport: str = "unix",
        on_slots_reported: Callable[[tuple[str, ...]], None] | None = None,
        up_slots: Callable[[], tuple[str, ...]] | None = None,
        on_installed: Callable[[], object] | None = None,
        dm_roster_source: Callable[[str, str, str, dict], dict | None] | None = None,
        launch_environ: Callable[[Mapping[str, str]], Mapping[str, str]] | None = None,
        endpoints_factory: ForwardingEndpointsFactory | None = None,
    ) -> None:
        self._environ = dict(environ)
        self._event_log = event_log
        self._policy: SupervisionPolicy = (
            DEFAULT_POLICIES[PROCESS_LIFECYCLE] if policy is None else policy
        )
        if scheduler is None:
            raise ValueError("forwarding supervisor requires a scheduler")
        if endpoints_factory is None:
            raise ValueError("forwarding supervisor requires endpoints_factory")
        if own_io and actor_host is None:
            raise ValueError("forwarding supervisor own_io requires an actor host")
        self._controller_factory = controller_factory
        self._endpoints_factory = endpoints_factory
        self._scheduler = scheduler
        self._actor_host = actor_host
        self._jitter_source = jitter_source
        self._own_io = own_io
        self._state_owner = (
            ForwardingSupervisorState(self._policy, self._jitter_source, actor_host=actor_host)
            if own_io else None
        )
        self._state_owner_closed = False
        self._closing_backend: ForwardingEndpointsPort | None = None
        self._desired_exposures = desired_exposures or (lambda: ())
        self._desired_mobile_exposure = desired_mobile_exposure or (lambda: None)
        self._slots = slots
        self._slot_transport = slot_transport
        self._on_slots_reported = on_slots_reported
        self._up_slots = up_slots
        self._on_installed = on_installed
        self._dm_roster_source = dm_roster_source
        self._launch_environ_projector = launch_environ
        self._lock = threading.Lock()
        self._endpoints: ForwardingEndpointsPort | None = None
        self._ledger = RelaunchLedger(self._policy, self._jitter_source)
        self._consecutive = 0
        self._generation = 0
        self._first_happened = False
        self._closed = False

    @property
    def state(self) -> str:
        """off / running / degraded / restarting / waiting-network / failed; visible in status/ps.

        ``degraded`` is the wedged child: the process answers nobody on its
        status channel but has not exited (the Go sidecar's
        ``CONTROL_UNREACHABLE`` / "cannot read node status" shape). A
        degraded child is not ``running`` -- reporting it as such was the
        "broken sidecar looks healthy" blind spot.
        """

        if self._state_owner is not None:
            snapshot = self._state_owner.call(_SupervisorAction.SNAPSHOT)
            assert isinstance(snapshot, _SupervisorSnapshot)
            return snapshot.state
        with self._lock:
            if self._closed:
                return "failed" if self._ledger.exhausted else "off"
            if self._endpoints is not None:
                return "degraded" if self._consecutive else "running"
            if not self._first_happened:
                return "off"
            return self._ledger.down_state

    @property
    def network_wait(self) -> NetworkWait | None:
        if self._state_owner is not None:
            snapshot = self._state_owner.call(_SupervisorAction.SNAPSHOT)
            assert isinstance(snapshot, _SupervisorSnapshot)
            return snapshot.network_wait
        with self._lock:
            return self._ledger.network_wait

    @property
    def failures(self) -> int:
        """Failures still inside the window; the budget's running count.

        Named for what it counts: the pre-review name ``relaunches`` claimed
        restarts, but the budget books *failures* (three failures with
        ``max_restarts=2`` means two relaunches and one terminal verdict).
        """

        if self._state_owner is not None:
            snapshot = self._state_owner.call(_SupervisorAction.SNAPSHOT)
            assert isinstance(snapshot, _SupervisorSnapshot)
            return snapshot.failures
        with self._lock:
            return self._ledger.failures

    @property
    def current_pid(self) -> int | None:
        if self._state_owner is not None:
            snapshot = self._state_owner.call(_SupervisorAction.SNAPSHOT)
            assert isinstance(snapshot, _SupervisorSnapshot)
            backend = snapshot.backend
        else:
            with self._lock:
                backend = self._endpoints
        if backend is None:
            return None
        pid = getattr(backend.controller, "pid", None)
        return pid if isinstance(pid, int) else None

    def endpoints(self) -> ForwardingEndpointsPort | None:
        """The live endpoint backend, or None while down/restarting/failed."""

        if self._state_owner is not None:
            snapshot = self._state_owner.call(_SupervisorAction.SNAPSHOT)
            assert isinstance(snapshot, _SupervisorSnapshot)
            return snapshot.backend
        with self._lock:
            return self._endpoints

    def _exposure_control(self, expected: ForwardingEndpointsPort | None = None) -> ForwardingExposureControl:
        backend = self.endpoints()
        if backend is None or backend.exposure_control is None or (expected is not None and backend is not expected):
            raise ForwardingSidecarError(
                "forwarding sidecar is not running or was replaced", code="FORWARD_PROTOCOL", cause="sidecar-exited",
            )
        return backend.exposure_control

    def expose(
        self, exposure: Mapping[str, object], *, admission: str, keys: Sequence[str] = (),
        key_expires_at_ms: Sequence[int] = (), expected_backend: ForwardingEndpointsPort | None = None,
    ) -> dict[str, object]:
        return self._exposure_control(expected_backend).expose(
            exposure, admission=admission, keys=keys, key_expires_at_ms=key_expires_at_ms,
        )

    def ensure_exposure(self, exposure: Mapping[str, object]) -> dict[str, object] | None:
        return self._exposure_control().ensure_exposure(exposure)

    def unexpose(self, port: int, *, expected_backend: ForwardingEndpointsPort | None = None) -> None:
        self._exposure_control(expected_backend).unexpose(port)

    @property
    def invite_preview_capable(self) -> bool:
        backend = self.endpoints()
        return backend is not None and getattr(backend.controller, "invite_preview_capable", False) is True

    @property
    def mobile_expose_capable(self) -> bool:
        backend = self.endpoints()
        return backend is not None and getattr(backend.controller, "mobile_expose_capable", False) is True

    @property
    def mobile_exposed_port(self) -> int | None:
        backend = self.endpoints()
        if backend is None:
            return None
        value = getattr(backend.controller, "mobile_exposed_port", None)
        return value if type(value) is int else None

    def mobile_expose(self, port: int, target: str) -> dict[str, object]:
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running",
                code="FORWARDING_UNAVAILABLE",
            )
        return backend.controller.mobile_expose(port, target)

    def mobile_unexpose(self, port: int) -> None:
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running",
                code="FORWARDING_UNAVAILABLE",
            )
        backend.controller.mobile_unexpose(port)

    def peer_key(self, address: str) -> dict[str, object]:
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running", code="FORWARD_PROTOCOL", cause="sidecar-exited",
            )
        return backend.controller.peer_key(address)

    def membership_request(
        self, op: str, params: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Forward the caller's bound; None selects the operation's table budget."""
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError("forwarding sidecar is not running", code="AUTHORITY_UNREACHABLE")
        try:
            result = backend.controller.membership_request(op, params, timeout=timeout)
        except ForwardingSidecarError as error:
            if not isinstance(error, SidecarCapabilityMissing):
                self.last_membership_observation = {'code': error.code, 'observedAtMs': int(time.time() * 1000)}
            raise
        if op == 'membership-status' and not params.get('tailnetId'):
            from mobe.core.edge.services.tailnet import list_events, public_observation
            seen = public_observation(result)
            for event, fields in list_events(getattr(self, "last_membership_observation", {}), seen):
                self._event_log("warn", event, **fields)
            self.last_membership_observation = seen | {
                'observedAtMs': int(time.time() * 1000), 'observedMonotonic': time.monotonic(), 'sidecarPid': self.current_pid}
        return result

    def derive_client_key(
        self,
        server_public: str,
        *,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running", code="AUTHORITY_UNREACHABLE"
            )
        if timeout is not None or cancel is not None:
            return backend.controller.derive_client_key(
                server_public, timeout=timeout, cancel=cancel
            )
        return backend.controller.derive_client_key(server_public)

    def map_peer(self, peer: str, address: str, slot: str) -> str:
        # Read through endpoints(), never ``self._endpoints`` directly:
        # with own_io=True the backend lives in the state owner and the
        # plain attribute stays None on a perfectly healthy sidecar.
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running", code="FORWARD_PROTOCOL", cause="sidecar-exited",
            )
        return backend.controller.map_peer(peer, address, slot)

    def unmap_peer(self, peer: str) -> None:
        backend = self.endpoints()
        if backend is None:
            raise ForwardingSidecarError(
                "forwarding sidecar is not running", code="FORWARD_PROTOCOL", cause="sidecar-exited",
            )
        backend.controller.unmap_peer(peer)

    def ensure_started(self) -> ForwardingSidecarError | None:
        """Perform the first start attempt, synchronously, exactly once."""

        if self._state_owner is not None:
            if self._state_owner.call(_SupervisorAction.BEGIN_START) is True:
                return self._spawn(expected_generation=0)
            return
        with self._lock:
            if self._first_happened or self._closed:
                return
            self._first_happened = True
        return self._spawn(expected_generation=0)

    def restart(self, *, reason: str) -> None:
        """Atomically replace the current child after an identity reissue.

        A deliberate controller close suppresses its exit callback, so this
        path must detach the old incarnation and launch its replacement
        itself.  Detaching first keeps status truthful if close or launch
        fails: the closed child is never reported as running.
        """

        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            restart = self._state_owner.call(_SupervisorAction.BEGIN_RESTART)
            if restart is None:
                return
            assert isinstance(restart, tuple)
            backend, generation = restart
            assert isinstance(backend, ForwardingEndpointsPort)
            assert isinstance(generation, int)
        else:
            with self._lock:
                if self._closed or self._endpoints is None:
                    return
                backend, self._endpoints = self._endpoints, None
                self._consecutive = 0
                generation = self._generation
        self._event_log("warn", "forwarding-restart-requested", reason=reason)
        try:
            backend.close()
        except Exception as error:  # noqa: BLE001 - replacement must still launch
            self._event_log(
                "warn",
                "zenoh.forwarding.restart_close_failed",
                reason=reason,
                errorType=type(error).__name__,
            )
        self._spawn(expected_generation=generation)

    def close(self) -> None:
        """Stop owning the child; no relaunch may fire after this."""

        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            backend = self._closing_backend or self._state_owner.call(
                _SupervisorAction.BEGIN_CLOSE
            )
            self._scheduler.cancel(_FORWARDING_LAUNCH_KEY)
            if isinstance(backend, ForwardingEndpointsPort):
                self._closing_backend = backend
                backend.close()
                self._closing_backend = None
            if not self._state_owner.close(5.0):
                raise TimeoutError("forwarding supervisor state did not drain")
            self._state_owner_closed = True
            return
        with self._lock:
            if self._closed:
                return
            self._closed = True
            backend, self._endpoints = self._endpoints, None
        self._scheduler.cancel(_FORWARDING_LAUNCH_KEY)
        if backend is not None:
            backend.close()

    def _note_exit(self, code: int, cell: dict[str, Any] | str) -> None:
        """Monitor-thread callback: this cell's child died.

        The callback carries the identity of the incarnation it belongs to.
        Without it, an exit that lands in the window between the controller
        handshake and the supervisor installing the backend used to find no
        backend, schedule a relaunch, and then watch ``_spawn`` install the
        already-dead child as ``running`` with a stale generation the timer
        would never match (review finding C).
        """

        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            assert isinstance(cell, str)
            verdict = self._state_owner.call(
                _SupervisorAction.OBSERVE_EXIT,
                token=cell, exit_status=code,
            )
            assert isinstance(verdict, tuple)
            kind, backend = verdict
            if kind == "closed" or kind == "stale":
                return
            if kind == "preinstall":
                self._event_log("error", "zenoh.forwarding.exited", exitStatus=code)
                self._account_for_failure(reason="exited", exit_status=code, cause="sidecar-exited")
                return
            assert isinstance(backend, ForwardingEndpointsPort)
            close_error: str | None = None
            try:
                backend.close()
            except Exception as error:
                close_error = type(error).__name__
            fields: dict[str, Any] = {"exitStatus": code}
            if close_error is not None:
                fields["closeError"] = close_error
            self._event_log(
                "warn" if close_error else "error", "zenoh.forwarding.exited", **fields
            )
            self._account_for_failure(reason="exited", exit_status=code, cause="sidecar-exited")
            return
        assert isinstance(cell, dict)
        with self._lock:
            if self._closed:
                return
            cell["exit"] = code
            backend = cell.get("backend")
            installed = backend is not None and self._endpoints is backend
            if installed:
                self._endpoints = None
                self._consecutive = 0
        if backend is None:
            # Pre-install death: the pending ``_spawn`` sees ``cell["exit"]``
            # and discards the child; the exit is reported and booked like
            # any other loss so a relaunch still happens.
            self._event_log("error", "zenoh.forwarding.exited", exitStatus=code)
            self._account_for_failure(reason="exited", exit_status=code, cause="sidecar-exited")
            return
        if not installed:
            # A stale incarnation's late monitor: this child was already
            # replaced; nothing here owns it any more.
            return
        # The process is already gone; close() only reaps its pipes, and its
        # protocol-error paths are swallowed by design.
        close_error: str | None = None
        try:
            backend.close()
        except Exception as error:  # noqa: BLE001 - exit bookkeeping must not raise
            close_error = type(error).__name__
        fields: dict[str, Any] = {"exitStatus": code}
        if close_error is not None:
            fields["closeError"] = close_error
        self._event_log(
            "warn" if close_error else "error", "zenoh.forwarding.exited", **fields
        )
        self._account_for_failure(reason="exited", exit_status=code, cause="sidecar-exited")

    def _note_status_failure(self, detail: str) -> None:
        """Log the first failed poll and charge a persistently wedged child to the restart budget."""
        error = getattr(detail, "error", None)
        cause = error.cause if isinstance(error, ForwardingSidecarError) else None
        fields = {"cause": cause} if cause is not None else {}
        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            verdict = self._state_owner.call(_SupervisorAction.STATUS_FAILURE)
            assert isinstance(verdict, tuple)
            count, backend = verdict
            if count == 1:
                self._event_log(
                    "error", "zenoh.forwarding.failed",
                    reason="status-unreachable", failures=1, detail=detail[:500], **fields,
                )
            if backend is not None:
                try:
                    backend.close()
                except Exception:
                    pass
                self._account_for_failure(
                    reason="status-unreachable", exit_status=None, cause=cause
                )
            return
        with self._lock:
            if self._closed or self._endpoints is None:
                return
            self._consecutive += 1
            count = self._consecutive
            wedged = count > self._policy.max_restarts
            backend = self._endpoints if wedged else None
            if wedged:
                self._endpoints = None
                self._consecutive = 0
        if count == 1:
            self._event_log(
                "error",
                "zenoh.forwarding.failed",
                reason="status-unreachable",
                failures=1,
                detail=detail[:500], **fields,
            )
        if backend is None:
            return
        try:
            backend.close()
        except Exception:  # noqa: BLE001 - degrade bookkeeping must not raise
            pass
        self._account_for_failure(reason="status-unreachable", exit_status=None, cause=cause)

    def _note_status_success(self) -> None:
        """The listing hook: the status channel answered again."""

        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            if self._state_owner.call(_SupervisorAction.STATUS_SUCCESS) is True:
                self._event_log(
                    "info", "zenoh.forwarding.recovered",
                    detail="forwarding sidecar status channel recovered",
                )
            return
        with self._lock:
            if self._closed or not self._consecutive:
                return
            self._consecutive = 0
        self._event_log(
            "info",
            "zenoh.forwarding.recovered",
            detail="forwarding sidecar status channel recovered",
        )

    def _scheduled_relaunch(self, expected_generation: int) -> None:
        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            if self._state_owner.call(
                _SupervisorAction.RELAUNCH_DUE,
                expected_generation=expected_generation,
            ) is True:
                self._spawn(expected_generation=expected_generation)
            return
        with self._lock:
            stale = (
                self._closed
                or self._endpoints is not None
                or expected_generation != self._generation
            )
        if not stale:
            self._spawn(expected_generation=expected_generation)

    def _launch_environ(self) -> Mapping[str, str]:
        """Refresh slots and policy, keeping raw projection errors out of launch logs."""

        environ = dict(self._environ)
        raw = environ.get(FORWARDING_UP_ENV)
        if self._up_slots is not None and self._slot_transport == "tcp" and isinstance(raw, str) and raw.strip():
            try:
                up = json.loads(raw)
            except ValueError:
                up = None
            if isinstance(up, dict):
                up["slots"] = list(self._up_slots())
                environ[FORWARDING_UP_ENV] = json.dumps(up, separators=(",", ":"))
        if self._launch_environ_projector is None:
            return environ
        try:
            projected = self._launch_environ_projector(environ)
            if isinstance(projected, Mapping):
                return dict(projected)
        except Exception:
            pass
        raise ForwardingSidecarError(
            "forwarding launch environment is unavailable", code="FORWARD_PROTOCOL", cause="invalid-request"
        )

    def _report_slots(self, controller: Any) -> None:
        """Persist this incarnation's TCP ports before allow replay."""

        if self._on_slots_reported is None:
            return
        reported = getattr(controller, "slots_reported", None)
        if isinstance(reported, (list, tuple)):
            self._on_slots_reported(tuple(str(slot_id) for slot_id in reported))

    def _notify_installed(self) -> None:
        if self._on_installed is None:
            return
        try:
            self._on_installed()
        except Exception as error:  # noqa: BLE001 - a listener must not fail launch
            self._event_log(
                "error",
                "zenoh.forwarding.installed_hook_failed",
                detail=str(error)[:500],
            )

    def _spawn(self, *, expected_generation: int) -> ForwardingSidecarError | None:
        cell: dict[str, Any] = {"backend": None, "exit": None}
        token = uuid.uuid4().hex

        def _exit(code: int) -> None:
            self._note_exit(code, token if self._state_owner is not None else cell)

        controller: Any | None = None
        try:
            launch_environ = self._launch_environ()
            if self._controller_factory is _environment_controller:
                controller = ForwardingSidecarController.from_environment(
                    launch_environ, on_exit=_exit,
                    dm_roster_source=self._dm_roster_source,
                    on_relay_region=lambda note: self._event_log("info", "network.relay_region", detail=note),
                    on_control_line=lambda event, fields: self._event_log("info", event, **fields),
                )
            else:
                controller = self._controller_factory(launch_environ, _exit)
                if self._dm_roster_source is not None:
                    controller.set_dm_roster_source(self._dm_roster_source)
            exposure_control = ExposureControl(controller)
            self._report_slots(controller)
            for exposure in self._desired_exposures():
                try:
                    exposure_control.expose(sidecar_exposure(exposure), admission=ADMISSION_KEYS, keys=())
                except ForwardingSidecarError as error:
                    self._event_log("error", "network.exposure.rejected", port=exposure.get("port"), detail=str(error)[:500])
            try:
                mobile_desired = self._desired_mobile_exposure()
            except Exception as error:
                self._event_log("warn", "network.mobile_exposure.resolve_failed", errorType=type(error).__name__, detail=str(error)[:500])
                mobile_desired = None
            if mobile_desired is not None and getattr(controller, "mobile_expose_capable", False) is True:
                mobile_port, mobile_target = mobile_desired
                try:
                    controller.mobile_expose(mobile_port, mobile_target)
                except ForwardingSidecarError as error:
                    self._event_log("warn", "network.mobile_exposure.rejected", port=mobile_port, detail=str(error)[:500])
        except Exception as error:  # noqa: BLE001 - visible no-fallback path
            close_quietly(controller)
            if wait := network_wait_of(error):
                self._wait_for_network(wait, str(error)[:500])
                return None
            self._event_log(
                "error", "zenoh.forwarding.start_failed",
                errorType=type(error).__name__, detail=str(error)[:500],
            )
            cause = error.cause if isinstance(error, ForwardingSidecarError) else None
            self._account_for_failure(reason="start-failed", exit_status=None, cause=cause)
            if isinstance(error, ForwardingSidecarError) and error.details.get("startupStage") in ("hello", "running"):
                return error
            return None
        child, installed = controller, None
        try:
            if self._own_io:
                controller = ForwardingControllerAuthority(
                    child, actor_host=self._actor_host, exposure_control=exposure_control, logger=self._event_log,
                )
            backend = self._endpoints_factory(
                controller,
                on_failure=self._note_status_failure,
                on_success=self._note_status_success,
                slots=self._slots,
                slot_transport=self._slot_transport,
                on_slots_reported=self._on_slots_reported,
                exposure_control=controller if self._own_io else exposure_control,
            )
            if self._state_owner is not None:
                installed = self._state_owner.call(
                    _SupervisorAction.INSTALL, token=token, backend=backend, expected_generation=expected_generation,
                )
        except BaseException:
            close_quietly(controller, child)
            raise
        if self._state_owner is not None:
            assert isinstance(installed, tuple)
            accepted, count, waits = installed
            if not accepted:
                backend.close()
                return
            self._note_network_back(waits)
            if count:
                self._event_log(
                    "info", "zenoh.forwarding.started", failures=count,
                    detail="forwarding sidecar recovered after failure",
                )
            self._notify_installed()
            return
        with self._lock:
            stale = (
                self._closed
                or expected_generation != self._generation
                or cell["exit"] is not None
            )
            if not stale:
                self._endpoints = backend
                cell["backend"] = backend
                self._generation += 1
                count = self._ledger.failures
                waits = self._ledger.installed()
        if stale:
            # Shutdown, a fresher incarnation, or a child that died before
            # installation. Closing pipes may block; never hold state lock.
            backend.close()
            return
        self._note_network_back(waits)
        if count:
            self._event_log(
                "info",
                "zenoh.forwarding.started",
                failures=count,
                detail="forwarding sidecar recovered after failure",
            )
        self._notify_installed()

    def _account_for_failure(
        self, *, reason: str, exit_status: int | None, cause: str | None = None
    ) -> None:
        fields: dict[str, Any] = {"reason": reason}
        if exit_status is not None:
            fields["exitStatus"] = exit_status
        if self._state_owner is not None:
            decision = self._state_owner.call(_SupervisorAction.ACCOUNT_FAILURE)
            if decision is None:
                return
            assert isinstance(decision, tuple)
            count, delay, generation = decision
        else:
            with self._lock:
                if self._closed:
                    return
                count, delay = self._ledger.book()
                generation = self._generation
        fields["failures"] = count
        if delay is None:
            if cause is not None:
                fields["cause"] = cause
            fields["detail"] = (
                "sidecar relaunch budget exhausted; forwarding stays down "
                "until the daemon restarts"
            )
            self._event_log("error", "zenoh.forwarding.failed", **fields)
            return
        fields["delaySeconds"] = round(delay, 3)
        self._event_log("warn", "zenoh.forwarding.restarting", **fields)
        self._schedule_relaunch(generation, delay)

    def _wait_for_network(self, wait: NetworkWait, detail: str) -> None:
        """Try again later without spending the budget; log only a new cause or host."""

        if self._state_owner is not None:
            if self._state_owner_closed:
                return
            decision = self._state_owner.call(_SupervisorAction.ACCOUNT_WAIT, wait=wait)
            if decision is None:
                return
            assert isinstance(decision, tuple)
            news, delay, generation = decision
        else:
            with self._lock:
                if self._closed:
                    return
                news, delay = self._ledger.wait(wait)
                generation = self._generation
        if news:
            self._event_log("warn", "zenoh.forwarding.waiting_network", cause=wait.cause, host=wait.host, detail=detail)
        self._schedule_relaunch(generation, delay)

    def _note_network_back(self, waits: int) -> None:
        if waits:
            self._event_log("info", "zenoh.forwarding.network_back", attempts=waits)

    def _schedule_relaunch(self, generation: int, delay: float) -> None:
        self._scheduler.schedule(
            _FORWARDING_LAUNCH_KEY, generation, delay,
            lambda _fired: self._scheduled_relaunch(generation),
        )
