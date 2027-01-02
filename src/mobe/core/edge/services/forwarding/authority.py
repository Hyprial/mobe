"""Typed, bounded native wire owner for one forwarding sidecar process."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mobe.kernel import (
    SERVICE_CONTROL_TIMEOUT_SECONDS,
    MEMBERSHIP_REPLY_MARGIN_SECONDS,
    ActorSpec,
    AdmissionResult,
    ipc_errors,
)

from .mailbox import (
    MAILBOX_CANCELLED,
    MAILBOX_TIMEOUT,
    _MailboxOpenSidecar,
    _MailboxSealSidecar,
)
from .membership import MembershipWireMixin, RosterRead
from .policy import ADMISSION_KEYS, OTHER_CODE, ForwardingSidecarError, logged_code, membership_wait_seconds
from .services import (
    ServiceControlError,
    _MapServiceSidecar,
    _SERVICE_COMMANDS,
    _ServiceStatusSidecar,
    _UnmapServiceSidecar,
    safe_service_error,
    validate_service_mapping,
)

_LOGGED_CODE_KINDS = 64


@dataclass(frozen=True, slots=True)
class _StatusSidecar:
    operation_id: str


@dataclass(frozen=True, slots=True)
class _MapSidecarPeer:
    operation_id: str
    peer: str
    address: str
    slot: str


@dataclass(frozen=True, slots=True)
class _UnmapSidecarPeer:
    operation_id: str
    peer: str


@dataclass(frozen=True, slots=True)
class _ExposeSidecar:
    operation_id: str
    exposure: Mapping[str, object]
    admission: str
    keys: tuple[str, ...] = ()
    preserve_admission: bool = False
    key_expires_at_ms: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class _UnexposeSidecar:
    operation_id: str
    port: int


@dataclass(frozen=True, slots=True)
class _MobileExposeSidecar:
    operation_id: str
    port: int
    target: str


@dataclass(frozen=True, slots=True)
class _MobileUnexposeSidecar:
    operation_id: str
    port: int


@dataclass(frozen=True, slots=True)
class _PeerKeySidecar:
    operation_id: str
    address: str


@dataclass(frozen=True, slots=True)
class _MembershipSidecar:
    operation_id: str
    op: str
    params: Mapping[str, Any]
    timeout: float
    deadline: float


@dataclass(frozen=True, slots=True)
class _DeriveClientKeySidecar:
    operation_id: str
    server_public: str
    timeout: float | None = None
    deadline: float | None = None
    cancel: threading.Event | None = None


@dataclass(frozen=True, slots=True)
class _CloseSidecar:
    operation_id: str


class _SidecarReply:
    def __init__(self) -> None:
        self.ready = threading.Event()
        self.value: object | None = None
        self.error: BaseException | None = None
        self.leg = "sidecar-queue"
        self.abandoned = False
        self.admitted_at = time.monotonic()
        self.started_at: float | None = None


class ExposureControl:
    """Confirmed exposure configurations for one incarnation of the sidecar."""

    def __init__(self, controller: Any) -> None:
        self._controller = controller
        self._lock = threading.Lock()
        self._applied: dict[int, dict[str, object]] = {}

    def _apply_exposure(
        self, exposure: Mapping[str, object], *, admission: str, keys: Sequence[str],
        key_expires_at_ms: Sequence[int] = (),
    ) -> dict[str, object]:
        applied = self._controller.expose(
            exposure, admission=admission, keys=keys,
            **({"key_expires_at_ms": key_expires_at_ms} if key_expires_at_ms else {}),
        )
        port = applied["port"]
        assert isinstance(port, int)
        self._applied[port] = dict(applied)
        return applied

    def expose(
        self, exposure: Mapping[str, object], *, admission: str, keys: Sequence[str] = (),
        key_expires_at_ms: Sequence[int] = (),
    ) -> dict[str, object]:
        with self._lock:
            return self._apply_exposure(
                exposure, admission=admission, keys=keys, key_expires_at_ms=key_expires_at_ms,
            )

    def ensure_exposure(self, exposure: Mapping[str, object]) -> dict[str, object] | None:
        """Install with empty admission only if this configuration needs to be applied."""

        port = exposure.get("port")
        with self._lock:
            if isinstance(port, int) and self._applied.get(port) == exposure:
                return None
            return self._apply_exposure(exposure, admission=ADMISSION_KEYS, keys=())

    def unexpose(self, port: int) -> None:
        with self._lock:
            self._controller.unexpose(port)
            self._applied.pop(port, None)


class ForwardingControllerAuthority:
    """Typed, bounded native wire owner for one forwarding sidecar process."""

    def __init__(
        self,
        controller: Any,
        *,
        capacity: int = 16,
        timeout: float = 12.0,
        actor_host=None,
        exposure_control: ExposureControl | None = None,
        logger: Callable[..., None] | None = None,
    ):
        if capacity < 1 or timeout <= 0:
            raise ValueError("forwarding authority capacity and timeout must be positive")
        if actor_host is None:
            raise ValueError("forwarding controller authority requires an actor host")
        self._controller = controller
        self._exposure_control = exposure_control or ExposureControl(controller)
        self._capacity = capacity
        self._guard = threading.Lock()
        self._pending: dict[str, _SidecarReply] = {}
        self._tail_status: _SidecarReply | None = None
        self._closed = False
        self._close_guard = threading.Lock()
        self._close_command = _CloseSidecar(uuid.uuid4().hex)
        self._close_reply: _SidecarReply | None = None
        self._timeout = timeout
        self._logger = logger
        self._duration_logs: dict[tuple[str, str | None], tuple[float, int]] = {}
        self._peers_reported: bool | None = None
        self._connection_telemetry: dict[str, Any] | None = None
        self._cell = actor_host.spawn(
            ActorSpec(
                name="forwarding-sidecar-io",
                handler_factory=lambda: self._receive,
                mailbox_capacity=capacity + 2,
                supervision_profile="external_io",
            )
        )

    @property
    def pid(self) -> int | None:
        value = getattr(self._controller, "pid", None)
        return value if isinstance(value, int) else None

    @property
    def peers_reported(self) -> bool | None:
        with self._guard:
            return self._peers_reported

    @property
    def connection_telemetry(self) -> dict[str, Any] | None:
        with self._guard:
            return self._connection_telemetry

    @property
    def slots_reported(self) -> tuple[str, ...] | None:
        """The slot wire ids the sidecar reported, in request order.

        Read through to the wire owner rather than cached on the status
        path: the ``up`` answer already names the slots, and the tcp
        transport needs them before the first status poll.
        """

        value = getattr(self._controller, "slots_reported", None)
        if isinstance(value, tuple) and all(isinstance(item, str) for item in value):
            return value
        return None

    @property
    def server_public(self) -> str | None:
        return getattr(self._controller, "server_public", None)

    def live_address(self) -> str | None:
        fn = getattr(self._controller, "live_address", None)
        if callable(fn):
            val = fn()
            return val.strip() or None if isinstance(val, str) else None
        up = getattr(self._controller, "_up", None)
        addr_file = up.get("addressFile") if isinstance(up, Mapping) else None
        if isinstance(addr_file, str) and addr_file:
            try:
                return Path(addr_file).read_text(encoding="utf-8").strip() or None
            except (OSError, UnicodeDecodeError):
                return None
        addr = getattr(self._controller, "address", None)
        return addr.strip() or None if isinstance(addr, str) else None

    @property
    def exposure_expiry_capable(self) -> bool:
        return getattr(self._controller, "exposure_expiry_capable", False) is True

    @property
    def supports_service_connect(self) -> bool:
        return getattr(self._controller, "supports_service_connect", False) is True

    @property
    def invite_preview_capable(self) -> bool:
        return getattr(self._controller, "invite_preview_capable", False) is True

    @property
    def mobile_expose_capable(self) -> bool:
        return getattr(self._controller, "mobile_expose_capable", False) is True

    @property
    def mobile_exposed_port(self) -> int | None:
        value = getattr(self._controller, "mobile_exposed_port", None)
        return value if type(value) is int else None

    def _require_service_capability(self) -> None:
        if not self.supports_service_connect:
            raise ServiceControlError(
                ipc_errors.SERVICE_SIDECAR_UNSUPPORTED,
                "forwarding sidecar does not support service connect",
            )

    def _log_operation(
        self, command: _MembershipSidecar, reply: _SidecarReply, error: BaseException | None,
        finished_at: float,
    ) -> None:
        if self._logger is None:
            return
        total = finished_at - reply.admitted_at
        if error is None and total <= 2.0:
            return
        outcome = "success" if error is None else "error"
        cause = error.cause if isinstance(error, ForwardingSidecarError) else None
        code = None if error is None else logged_code(error)
        with self._guard:
            if (command.op, code) not in self._duration_logs and len(self._duration_logs) >= _LOGGED_CODE_KINDS:
                code = None if code is None else OTHER_CODE
            key = (command.op, code)
            last, suppressed = self._duration_logs.get(key, (float("-inf"), 0))
            if finished_at - last < 10.0:
                self._duration_logs[key] = (last, suppressed + 1)
                return
            self._duration_logs[key] = (finished_at, 0)
            started_at = reply.started_at
            leg = reply.leg
        if started_at is None or started_at > finished_at:
            started_at = finished_at
            leg = "sidecar-queue"
        fields: dict[str, object] = {
            "operation": command.op,
            "totalDurationMs": round(total * 1000, 1),
            "queueDurationMs": round((started_at - reply.admitted_at) * 1000, 1),
            "leg": leg,
            "outcome": outcome,
            "suppressed": suppressed,
        }
        if code is not None:
            fields["code"] = code
        if cause is not None:
            fields["cause"] = cause
        try:
            self._logger("info" if error is None else "warn", "forwarding.operation.finished", **fields)
        except Exception:
            pass

    def _admit(
        self, command: object, operation_id: str, reply: _SidecarReply, *, service: bool, closing: bool
    ) -> _SidecarReply:
        """Reserve a status slot before close. Only share adjacent polls at saturation."""
        polling = isinstance(command, _StatusSidecar)
        with self._guard:
            if closing and self._close_reply is not None:
                return self._close_reply
            if polling and self._tail_status is not None and len(self._pending) > self._capacity:
                return self._tail_status
            limit = self._capacity + 1 if polling else self._capacity
            if not closing and (self._close_reply is not None or len(self._pending) >= limit):
                if service:
                    raise ServiceControlError(
                        ipc_errors.SERVICE_UNAVAILABLE,
                        "forwarding service I/O owner is closed or overloaded",
                    )
                raise ForwardingSidecarError(
                    "forwarding sidecar I/O owner overloaded", code="FORWARD_PROTOCOL",
                    cause="shutdown" if self._close_reply is not None else "queue-full",
                )
            self._pending[operation_id] = reply
            admitted = self._cell.tell(command)
            if admitted is not AdmissionResult.ACCEPTED:
                self._pending.pop(operation_id)
                if service:
                    raise ServiceControlError(
                        ipc_errors.SERVICE_UNAVAILABLE,
                        "forwarding service I/O admission was refused",
                    )
                raise ForwardingSidecarError(
                    f"forwarding sidecar I/O admission {admitted.value}", code="FORWARD_PROTOCOL",
                    cause="shutdown" if admitted is AdmissionResult.CLOSED else "queue-full",
                )
            self._tail_status = reply if polling else None
            if closing:
                self._close_reply = reply
            return reply

    def _call(
        self, command: object, *, service: bool = False, timeout: float | None = None,
        reply: _SidecarReply | None = None,
    ) -> object | None:
        operation_id = command.operation_id  # type: ignore[attr-defined]
        closing = isinstance(command, _CloseSidecar)
        reply = self._admit(
            command, operation_id, reply or _SidecarReply(), service=service, closing=closing
        )
        wait_timeout = min(self._timeout, SERVICE_CONTROL_TIMEOUT_SECONDS) if service else self._timeout
        if timeout is not None:
            wait_timeout = min(wait_timeout, timeout)
        membership = isinstance(command, _MembershipSidecar)
        mailbox_cmd = isinstance(
            command, (_MailboxSealSidecar, _MailboxOpenSidecar, _DeriveClientKeySidecar)
        )
        if membership:
            wait_timeout = max(0.0, command.deadline - time.monotonic()) + MEMBERSHIP_REPLY_MARGIN_SECONDS
        elif mailbox_cmd and command.deadline is not None:
            wait_timeout = max(0.0, command.deadline - time.monotonic()) + MEMBERSHIP_REPLY_MARGIN_SECONDS
        try:
            ready = reply.ready.wait(wait_timeout)
            if ready and isinstance(command, _MembershipSidecar) and isinstance(reply.value, RosterRead):
                value = reply.value.wait(max(0.0, command.deadline - time.monotonic()))
                with self._guard:
                    if self._close_reply is not None:
                        raise ForwardingSidecarError(
                            "Roster read interrupted by sidecar shutdown.",
                            code="FORWARD_PROTOCOL", cause="shutdown",
                        )
                    if time.monotonic() >= command.deadline:
                        raise ForwardingSidecarError(
                            "Roster response arrived after its deadline.",
                            code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                            details={"operation": command.op, "leg": command.op, "budgetSeconds": command.timeout},
                        )
                return value
        finally:
            if membership and command.op == "dm-roster":
                roster_read = None
                with self._guard:
                    if isinstance(reply.value, RosterRead):
                        roster_read = reply.value
                        self._pending.pop(operation_id, None)
                    else:
                        reply.abandoned = True
                if roster_read is not None:
                    roster_read.release()
        if not ready and closing:
            interrupt = getattr(self._controller, "interrupt_for_close", None)
            if callable(interrupt):
                interrupt()
                ready = reply.ready.wait(wait_timeout)
        if not ready:
            if membership:
                raise ForwardingSidecarError(
                    f"Tailnet membership command {command.op} leg {reply.leg} timed out "
                    f"after {wait_timeout:g}s.",
                    code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                    details={"operation": command.op, "leg": reply.leg,
                             "budgetSeconds": wait_timeout},
                )
            if mailbox_cmd:
                if command.cancel is not None and command.cancel.is_set():
                    raise ForwardingSidecarError(
                        "Sidecar mailbox operation cancelled.",
                        code=MAILBOX_CANCELLED,
                    )
                raise ForwardingSidecarError(
                    "Sidecar mailbox operation timed out.",
                    code=MAILBOX_TIMEOUT,
                )
            raise TimeoutError(
                f"forwarding sidecar command {operation_id} remains accepted"
            )
        if reply.error is not None:
            raise safe_service_error(reply.error) if service else reply.error
        return reply.value

    def _receive(self, command: object) -> None:
        try:
            if isinstance(command, _StatusSidecar):
                value = self._controller.status()
                reported = getattr(self._controller, "peers_reported", None)
                telemetry = getattr(self._controller, "connection_telemetry", None)
                with self._guard:
                    self._peers_reported = reported
                    self._connection_telemetry = telemetry
            elif isinstance(command, _MapSidecarPeer):
                value = self._controller.map_peer(
                    command.peer, command.address, command.slot
                )
            elif isinstance(command, _UnmapSidecarPeer):
                value = self._controller.unmap_peer(command.peer)
            elif isinstance(command, _ExposeSidecar) and command.preserve_admission:
                value = self._exposure_control.ensure_exposure(command.exposure)
            elif isinstance(command, _ExposeSidecar):
                value = self._exposure_control.expose(
                    command.exposure, admission=command.admission, keys=command.keys,
                    key_expires_at_ms=command.key_expires_at_ms,
                )
            elif isinstance(command, _UnexposeSidecar):
                value = self._exposure_control.unexpose(command.port)
            elif isinstance(command, _MobileExposeSidecar):
                value = self._controller.mobile_expose(command.port, command.target)
            elif isinstance(command, _MobileUnexposeSidecar):
                value = self._controller.mobile_unexpose(command.port)
            elif isinstance(command, _PeerKeySidecar):
                value = self._controller.peer_key(command.address)
            elif isinstance(command, _MembershipSidecar):
                started_at = time.monotonic()
                remaining = command.deadline - started_at
                with self._guard:
                    reply = self._pending.get(command.operation_id)
                    if reply is not None:
                        reply.started_at = started_at
                        if remaining > 0:
                            reply.leg = command.op
                if remaining <= 0:
                    raise ForwardingSidecarError(
                        f"Tailnet membership command {command.op} timed out in the sidecar queue "
                        f"after {command.timeout:g}s.",
                        code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
                        details={"operation": command.op, "leg": "sidecar-queue",
                                 "budgetSeconds": command.timeout},
                    )
                if command.op == "dm-roster" and isinstance(self._controller, MembershipWireMixin):
                    value = self._controller.start_roster_read(
                        command.params, deadline=command.deadline
                    )
                else:
                    value = self._controller.membership_request(
                        command.op, command.params, timeout=remaining
                    )
            elif isinstance(command, _DeriveClientKeySidecar):
                if command.cancel is not None and command.cancel.is_set():
                    raise ForwardingSidecarError(
                        "Sidecar derive-client-key operation cancelled.",
                        code=MAILBOX_CANCELLED,
                    )
                if command.deadline is not None:
                    remaining = command.deadline - time.monotonic()
                    if remaining <= 0:
                        raise ForwardingSidecarError(
                            "Sidecar derive-client-key operation timed out.",
                            code=MAILBOX_TIMEOUT,
                        )
                    value = self._controller.derive_client_key(
                        command.server_public, timeout=remaining, cancel=command.cancel
                    )
                elif command.cancel is not None:
                    value = self._controller.derive_client_key(
                        command.server_public, cancel=command.cancel
                    )
                else:
                    value = self._controller.derive_client_key(command.server_public)
            elif isinstance(command, _MailboxSealSidecar):
                if command.cancel is not None and command.cancel.is_set():
                    raise ForwardingSidecarError(
                        "Sidecar mailbox-seal operation cancelled.",
                        code=MAILBOX_CANCELLED,
                    )
                remaining = (
                    command.deadline - time.monotonic()
                    if command.deadline is not None
                    else command.timeout
                )
                if remaining is not None and remaining <= 0:
                    raise ForwardingSidecarError(
                        "Sidecar mailbox-seal operation timed out.",
                        code=MAILBOX_TIMEOUT,
                    )
                value = self._controller.mailbox_seal(
                    binding=command.binding,
                    payload=command.payload,
                    timeout=remaining,
                    cancel=command.cancel,
                )
            elif isinstance(command, _MailboxOpenSidecar):
                if command.cancel is not None and command.cancel.is_set():
                    raise ForwardingSidecarError(
                        "Sidecar mailbox-open operation cancelled.",
                        code=MAILBOX_CANCELLED,
                    )
                remaining = (
                    command.deadline - time.monotonic()
                    if command.deadline is not None
                    else command.timeout
                )
                if remaining is not None and remaining <= 0:
                    raise ForwardingSidecarError(
                        "Sidecar mailbox-open operation timed out.",
                        code=MAILBOX_TIMEOUT,
                    )
                value = self._controller.mailbox_open(
                    authority_server_public=command.authority_server_public,
                    binding=command.binding,
                    ciphertext=command.ciphertext,
                    timeout=remaining,
                    cancel=command.cancel,
                )
            elif isinstance(command, _MapServiceSidecar):
                value = self._controller.map_service(
                    command.name,
                    command.device_id,
                    command.address,
                    command.server_public,
                    command.remote_port,
                    command.record_generation,
                    command.local_port,
                )
            elif isinstance(command, _UnmapServiceSidecar):
                value = self._controller.unmap_service(command.name)
            elif isinstance(command, _ServiceStatusSidecar):
                value = self._controller.service_status()
            elif isinstance(command, _CloseSidecar):
                value = self._controller.close()
            else:
                raise TypeError("unsupported forwarding sidecar command")
            error = None
        except BaseException as caught:
            value = None
            error = safe_service_error(caught) if isinstance(command, _SERVICE_COMMANDS) else caught
        release_roster = False
        with self._guard:
            reply = self._pending.get(command.operation_id)
            if reply is not None:
                if not isinstance(value, RosterRead) or reply.abandoned:
                    del self._pending[command.operation_id]
                if isinstance(command, _StatusSidecar) and self._tail_status is reply:
                    self._tail_status = None
                release_roster = isinstance(value, RosterRead) and reply.abandoned
                reply.value = value
                reply.error = error
                reply.ready.set()
        if release_roster:
            value.release()

    def status(self) -> tuple[tuple[str, ...], dict[str, str]]:
        result = self._call(_StatusSidecar(uuid.uuid4().hex))
        assert isinstance(result, tuple)
        return result[0], dict(result[1])

    def map_peer(self, peer: str, address: str, slot: str, *, timeout: float | None = None) -> str:
        """Bind ``peer`` onto the fixed ``slot`` (protocol v7).

        Returns the bound slot wire id (the resolved id on a tcp growth
        bind); the fixed slot pool is the only mapping shape.
        """
        result = self._call(_MapSidecarPeer(uuid.uuid4().hex, peer, address, slot), timeout=timeout)
        assert isinstance(result, str)
        return result

    def unmap_peer(self, peer: str) -> None:
        self._call(_UnmapSidecarPeer(uuid.uuid4().hex, peer))

    def expose(
        self, exposure: Mapping[str, object], *, admission: str, keys: Sequence[str] = (),
        key_expires_at_ms: Sequence[int] = (),
    ) -> dict[str, object]:
        result = self._call(
            _ExposeSidecar(
                uuid.uuid4().hex, dict(exposure), admission, tuple(keys),
                key_expires_at_ms=tuple(key_expires_at_ms),
            )
        )
        assert isinstance(result, dict)
        return result

    def ensure_exposure(self, exposure: Mapping[str, object]) -> dict[str, object] | None:
        result = self._call(
            _ExposeSidecar(uuid.uuid4().hex, dict(exposure), ADMISSION_KEYS, preserve_admission=True)
        )
        assert result is None or isinstance(result, dict)
        return result

    def unexpose(self, port: int) -> None:
        self._call(_UnexposeSidecar(uuid.uuid4().hex, port))

    def mobile_expose(self, port: int, target: str) -> dict[str, object]:
        result = self._call(_MobileExposeSidecar(uuid.uuid4().hex, port, target))
        assert isinstance(result, dict)
        return result

    def mobile_unexpose(self, port: int) -> None:
        self._call(_MobileUnexposeSidecar(uuid.uuid4().hex, port))

    def peer_key(self, address: str) -> dict[str, object]:
        result = self._call(_PeerKeySidecar(uuid.uuid4().hex, address))
        assert isinstance(result, dict)
        return result

    def membership_request(
        self, op: str, params: Mapping[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        wait = membership_wait_seconds(op, timeout)
        command = _MembershipSidecar(uuid.uuid4().hex, op, dict(params), wait, time.monotonic() + wait)
        reply = _SidecarReply()
        error: BaseException | None = None
        try:
            result = self._call(command, reply=reply)
        except BaseException as caught:
            error = caught
            raise
        finally:
            self._log_operation(command, reply, error, time.monotonic())
        assert isinstance(result, dict)
        return result

    def derive_client_key(
        self,
        server_public: str,
        *,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar derive-client-key operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        deadline = time.monotonic() + timeout if timeout is not None else None
        result = self._call(
            _DeriveClientKeySidecar(
                uuid.uuid4().hex,
                server_public,
                timeout=timeout,
                deadline=deadline,
                cancel=cancel,
            ),
            timeout=timeout,
        )
        assert isinstance(result, str)
        return result

    def mailbox_seal(
        self,
        *,
        binding: Mapping[str, Any],
        payload: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, str]:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-seal operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        deadline = time.monotonic() + timeout if timeout is not None else None
        result = self._call(
            _MailboxSealSidecar(
                uuid.uuid4().hex,
                dict(binding),
                payload,
                timeout=timeout,
                deadline=deadline,
                cancel=cancel,
            ),
            timeout=timeout,
        )
        assert isinstance(result, dict)
        return result

    def mailbox_open(
        self,
        *,
        authority_server_public: str,
        binding: Mapping[str, Any],
        ciphertext: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-open operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        deadline = time.monotonic() + timeout if timeout is not None else None
        result = self._call(
            _MailboxOpenSidecar(
                uuid.uuid4().hex,
                authority_server_public,
                dict(binding),
                ciphertext,
                timeout=timeout,
                deadline=deadline,
                cancel=cancel,
            ),
            timeout=timeout,
        )
        assert isinstance(result, dict)
        return result

    def map_service(
        self,
        name: str,
        device_id: str,
        address: str,
        server_public: str,
        remote_port: int,
        record_generation: int,
        local_port: int = 0,
    ) -> dict[str, object]:
        self._require_service_capability()
        result = self._call(
            _MapServiceSidecar(
                uuid.uuid4().hex,
                name,
                device_id,
                address,
                server_public,
                remote_port,
                record_generation,
                local_port,
            ),
            service=True,
        )
        try:
            mapping = validate_service_mapping(result)
        except ServiceControlError as error:
            raise safe_service_error(error) from error
        if (
            mapping["name"] != name
            or mapping["deviceId"] != device_id
            or mapping["remotePort"] != remote_port
            or mapping["recordGeneration"] != record_generation
            or (local_port != 0 and mapping["localPort"] != local_port)
        ):
            raise ServiceControlError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "forwarding service authority result is invalid",
            )
        return mapping

    def unmap_service(self, name: str) -> bool:
        self._require_service_capability()
        result = self._call(
            _UnmapServiceSidecar(uuid.uuid4().hex, name), service=True
        )
        if not isinstance(result, bool):
            raise ServiceControlError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "forwarding service authority result is invalid",
            )
        return result

    def service_status(self) -> dict[str, object]:
        self._require_service_capability()
        result = self._call(_ServiceStatusSidecar(uuid.uuid4().hex), service=True)
        if not isinstance(result, dict) or set(result) != {"services"}:
            raise ServiceControlError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "forwarding service authority result is invalid",
            )
        services = result["services"]
        if not isinstance(services, list):
            raise ServiceControlError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "forwarding service authority result is invalid",
            )
        return {"services": [validate_service_mapping(item) for item in services]}

    def close(self) -> None:
        with self._close_guard:
            if self._closed:
                return
            self._call(self._close_command)
            if not self._cell.stop(self._timeout):
                raise TimeoutError("forwarding sidecar I/O owner did not drain")
            self._closed = True
