"""The forwarding sidecar process controller (closed v8 JSON-lines wire)."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Self
import uuid
from mobe.core.edge.adapters.transport.network.tailcat.binary import no_console_window_kwargs
from mobe.kernel import (
    FORWARDING_COMMAND_ENV,
    FORWARDING_UP_ENV,
    SERVICE_CONTROL_TIMEOUT_SECONDS,
    ipc_errors,
)

from .authority import (  # noqa: F401  (re-exported; the authority moved out)
    ForwardingControllerAuthority,
    _CloseSidecar,
    _DeriveClientKeySidecar,
    _ExposeSidecar,
    _MapSidecarPeer,
    _PeerKeySidecar,
    _SidecarReply,
    _StatusSidecar,
    _UnexposeSidecar,
    _UnmapSidecarPeer,
)
from .mailbox import MailboxWireMixin
from .membership import MembershipWireMixin
from .membership.wire import CAPABILITIES, unique_object
from .policy import (
    CONTROL_LOG_PREFIX,
    FORWARD_PROTOCOL_VERSION,
    ForwardingSidecarError,
    _child_environment,
    _normalize_exposure,
    confirmed_admission,
    control_log_entry,
    exposure_wire_request,
    parse_derp_map,
    remote_cause,
)
from .replies import ReplyDispatcher, ReplyWaiter, UntaggedMode
from .services import (
    ServiceControlError,
    decode_service_response,
    map_service_request,
    service_status_request,
    unmap_service_request,
)
from .slots.mobile_expose import MobileExposeMixin
from .slots.telemetry import (
    _error_class,
    _integer,
    _invalid,
    _parse_close,
    _parse_telemetry_identity,
)


_DEFAULT_TIMEOUT = 10.0
_STDERR_TAIL_LINES = 12


class _ProtocolMismatch(ValueError):
    pass


class ForwardingSidecarController(MembershipWireMixin, MobileExposeMixin, MailboxWireMixin):
    """Own one candidate sidecar process and its closed v8 JSON-lines wire."""

    _late_forwarding: tuple[ReplyWaiter, str] | None = None

    def __init__(
        self,
        command: Sequence[str],
        up: Mapping[str, object],
        *,
        environ: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        on_exit: Callable[[int], None] | None = None,
        dm_roster_source: Callable[[str, str, str, dict], dict | None] | None = None,
        on_relay_region: Callable[[str], None] | None = None,
        on_control_line: Callable[[str, dict[str, object]], None] | None = None,
    ) -> None:
        if not command:
            raise ValueError("forwarding sidecar command must not be empty")
        self._up = dict(up)
        if self._up.get("v") != FORWARD_PROTOCOL_VERSION or self._up.get("op") != "up":
            raise ValueError(
                f"forwarding sidecar up request must be protocol v{FORWARD_PROTOCOL_VERSION}"
            )
        if not isinstance(self._up.get("keyFile"), str) or not self._up["keyFile"]:
            raise ValueError("forwarding sidecar up request must name a keyFile")
        if "allow" in self._up or "allowAny" in self._up:
            raise ValueError(
                f"v{FORWARD_PROTOCOL_VERSION} rejects directory admission fields"
            )
        for field in ("membershipStore", "owner", "deviceId"):
            if not isinstance(self._up.get(field), str) or not self._up[field]:
                raise ValueError(f"forwarding up requires {field}")
        self._up.setdefault("requestId", uuid.uuid4().hex)
        if (
            not isinstance(self._up.get("addressFile"), str)
            or not self._up["addressFile"]
        ):
            raise ValueError("forwarding sidecar up request must name an addressFile")
        self._timeout = timeout
        self._on_exit = on_exit
        self._dm_roster_source = dm_roster_source
        self._on_relay_region = on_relay_region
        self._on_control_line = on_control_line
        self._expose_capable = False
        self._expiry_capable = False
        self._mobile_expose_capable = False
        self._mobile_exposed_port: int | None = None
        self._mobile_exposed_target: str | None = None
        self._service_capable = False
        self._client_key_derivation_capable = False
        self._forwarding_request_ids = False
        self._service_wire_failed = False
        self._write_lock = threading.Lock()
        self._service_lock = threading.Lock()
        self._replies = ReplyDispatcher()
        self._service_timeout = SERVICE_CONTROL_TIMEOUT_SECONDS
        # None means the sidecar has not yet reported peer/slot state.
        self.peers_reported: bool | None = None
        # TCP slot ids contain the kernel-assigned ports the daemon dials.
        self.slots_reported: tuple[str, ...] | None = None
        self.connection_telemetry: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._closing = False
        self._interrupted = threading.Event()
        self._startup_complete = False
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self.child_environment = _child_environment(
            os.environ if environ is None else environ
        )
        self._process = subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            env=self.child_environment,
            **no_console_window_kwargs(),
        )
        startup_waiter = self._register_reply(None, untagged="all")
        self._stdout_thread = threading.Thread(
            target=self._read_stdout, daemon=True, name="forward-sidecar-stdout"
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, daemon=True, name="forward-sidecar-stderr"
        )
        self._stdout_thread.start()
        self._stderr_thread.start()
        try:
            self._start(startup_waiter)
        except BaseException:
            self._terminate_owned_process()
            raise
        self._startup_complete = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_exit, daemon=True, name="forward-sidecar-monitor"
        )
        self._monitor_thread.start()

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str],
        *,
        on_exit: Callable[[int], None] | None = None,
        dm_roster_source: Callable[[str, str, str, dict], dict | None] | None = None,
        on_relay_region: Callable[[str], None] | None = None,
        on_control_line: Callable[[str, dict[str, object]], None] | None = None,
    ) -> Self:
        try:
            command = json.loads(environ[FORWARDING_COMMAND_ENV])
            up = json.loads(environ[FORWARDING_UP_ENV])
        except (KeyError, TypeError, ValueError) as error:
            raise ForwardingSidecarError(
                "forwarding sidecar environment is incomplete or invalid", code="FORWARD_PROTOCOL",
                cause="invalid-request",
            ) from error
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) and item for item in command)
        ):
            raise ForwardingSidecarError(
                "forwarding sidecar command must be a non-empty JSON string array", code="FORWARD_PROTOCOL",
                cause="invalid-request",
            )
        if not isinstance(up, dict):
            raise ForwardingSidecarError(
                "forwarding sidecar up request must be a JSON object", code="FORWARD_PROTOCOL",
                cause="invalid-request",
            )
        return cls(
            command,
            up,
            environ=environ,
            on_exit=on_exit,
            dm_roster_source=dm_roster_source,
            on_relay_region=on_relay_region,
            on_control_line=on_control_line,
        )

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def exposure_expiry_capable(self) -> bool:
        return self._expiry_capable

    @property
    def supports_service_connect(self) -> bool:
        return self._service_capable

    def _read_stdout(self) -> None:
        assert self._process.stdout is not None
        try:
            for line in self._process.stdout:
                if self._reply_to_admission_read(line):
                    continue
                try:
                    if len(line) > 1024 * 1024:
                        raise ValueError("frame exceeds 1 MiB")
                    event = json.loads(line, object_pairs_hook=unique_object)
                    if not isinstance(event, dict) or event.get("v") != FORWARD_PROTOCOL_VERSION:
                        observed = event.get("v") if isinstance(event, dict) else None
                        raise _ProtocolMismatch(
                            "forwarding sidecar protocol mismatch: "
                            f"expected v{FORWARD_PROTOCOL_VERSION}, saw v{observed}"
                        )
                except _ProtocolMismatch as error:
                    self._record_reader_fatal(
                        str(error), code="SIDECAR_PROTOCOL_MISMATCH", cause="protocol-mismatch"
                    )
                except (UnicodeDecodeError, ValueError):
                    self._record_reader_fatal(
                        "forwarding sidecar emitted invalid JSON", cause="invalid-reply"
                    )
                else:
                    self._replies.deliver(event)
        finally:
            code = self._process.poll()
            self._record_reader_fatal(
                f"forwarding sidecar closed stdout with status {code}", cause="pipe-closed"
            )

    def _drain_stderr(self) -> None:
        # Keep the bounded tail so protocol failures retain sidecar diagnostics.
        assert self._process.stderr is not None
        try:
            for line in self._process.stderr:
                text = line.decode("utf-8", "replace").strip()
                if text:
                    note = text.removeprefix("mobe-tailcat: ")
                    if note.startswith(CONTROL_LOG_PREFIX):
                        self._report_control_line(note)
                        continue
                    self._stderr_tail.append(text)
                    if self._on_relay_region is not None and note.startswith("relay region "):
                        self._on_relay_region(note)
        except OSError:
            pass

    def _report_control_line(self, note: str) -> None:
        entry = control_log_entry(note)
        if entry is None or self._on_control_line is None:
            return
        try:
            self._on_control_line(*entry)
        except Exception:  # noqa: BLE001 - a failed log write must not stop the stderr drain
            pass

    @property
    def stderr_tail(self) -> tuple[str, ...]:
        """The last few stderr lines the sidecar produced, newest last."""

        return tuple(self._stderr_tail)

    def _status_failure(self, message: str) -> ForwardingSidecarError:
        """A status failure that carries whatever the sidecar said about it."""

        # Tests may construct an uninitialized controller to stub _request.
        # Do not replace the forwarding fault with a diagnostic AttributeError.
        tail = " | ".join(getattr(self, "_stderr_tail", ()))
        return ForwardingSidecarError(
            message if not tail else f"{message} (sidecar stderr: {tail})", code="FORWARD_PROTOCOL",
            cause="invalid-reply",
        )

    def _monitor_exit(self) -> None:
        code = self._process.wait()
        if self._closing or self._interrupted.is_set():
            return
        if self._startup_complete and self._on_exit is not None:
            self._on_exit(code)

    def _send(self, payload: Mapping[str, object]) -> None:
        if self._process.poll() is not None:
            raise ForwardingSidecarError(
                f"forwarding sidecar exited with status {self._process.returncode}", code="FORWARD_PROTOCOL",
                cause="sidecar-exited",
            )
        try:
            assert self._process.stdin is not None
            self._process.stdin.write(
                (json.dumps(dict(payload), separators=(",", ":")) + "\n").encode()
            )
            self._process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise ForwardingSidecarError(
                "forwarding sidecar stdin closed", code="FORWARD_PROTOCOL", cause="pipe-closed"
            ) from error

    def _register_reply(
        self, request_id: str | None, *, untagged: UntaggedMode = "none"
    ) -> ReplyWaiter:
        return self._replies.register(request_id, untagged=untagged)

    def _unregister_reply(self, waiter: ReplyWaiter) -> None:
        self._replies.unregister(waiter)

    def _record_reader_fatal(self, message: str, *, code="BAD_REQUEST", cause: str) -> None:
        self._replies.fail(ForwardingSidecarError(message, code=code, cause=cause))

    def _next(
        self,
        waiter: ReplyWaiter,
        *,
        deadline: float,
        startup_stage: str | None = None,
    ) -> dict[str, Any]:
        remaining = deadline - time.monotonic()
        try:
            result = waiter.mailbox.get(timeout=max(0.0, remaining))
        except queue.Empty as error:
            if startup_stage is not None:
                raise ForwardingSidecarError(
                    f"Local forwarding sidecar timed out waiting for {startup_stage}.",
                    code="FORWARDING_UNAVAILABLE",
                    details={"startupStage": startup_stage},
                ) from error
            raise ForwardingSidecarError(
                "forwarding sidecar response timed out", code="FORWARD_PROTOCOL", cause="response-timeout"
            ) from error
        if isinstance(result, BaseException):
            if isinstance(result, ForwardingSidecarError):
                raise ForwardingSidecarError(
                    str(result), code=result.code, cause=result.cause
                ) from result
            raise result
        assert isinstance(result, dict)
        return result

    @staticmethod
    def _forwarding_error(event: Mapping[str, object]) -> ForwardingSidecarError:
        code = str(event.get("code") or "FORWARD_PROTOCOL")
        message = f"{code}: {str(event.get('message') or 'forwarding sidecar error')}"
        host = event.get("relayMapHost")
        details = {"relayMapHost": host} if isinstance(host, str) else None
        return ForwardingSidecarError(message, code=code, cause=remote_cause(code), details=details)

    def _start(self, waiter: ReplyWaiter) -> None:
        deadline = time.monotonic() + self._timeout
        try:
            hello = self._next(waiter, deadline=deadline, startup_stage="hello")
            if hello.get("event") != "hello" or not hello.get("sidecar"):
                raise ForwardingSidecarError(
                    f"forwarding sidecar v{FORWARD_PROTOCOL_VERSION} hello mismatch",
                    code='SIDECAR_PROTOCOL_MISMATCH',
                )
            capabilities = hello.get("capabilities")
            capability_set = (
                set(capabilities)
                if isinstance(capabilities, list)
                and all(isinstance(item, str) for item in capabilities)
                else set()
            )
            if not CAPABILITIES <= capability_set or "allow" in capability_set:
                raise ForwardingSidecarError(
                    f"Sidecar v{FORWARD_PROTOCOL_VERSION} membership capabilities required.",
                    code="SIDECAR_PROTOCOL_MISMATCH",
                )
            self._expose_capable = {"expose", "unexpose", "peer-key"} <= capability_set
            self._expiry_capable = "expose-expiry-v1" in capability_set
            self._mobile_expose_capable = {
                "mobile-expose-v1",
                "mobile-local-v1",
                "forwarding-request-id-v1",
            } <= capability_set
            self._invite_preview_capable = "invite-preview-v1" in capability_set
            self._signing_key_capable = "member-signing-key-v1" in capability_set
            self._signed_roster_capable = "signed-roster-v1" in capability_set
            self._org_read_local_capable = "org-read-local-v1" in capability_set
            self._service_capable = "service-connect-v1" in capability_set
            self._forwarding_request_ids = "forwarding-request-id-v1" in capability_set
            self._client_key_derivation_capable = {
                "client-key-derivation-v1",
                "forwarding-request-id-v1",
            } <= capability_set
            self._send(self._up)
            deadline = time.monotonic() + self._timeout
            while True:
                event = self._next(waiter, deadline=deadline, startup_stage="running")
                if event.get("event") == "error":
                    raise self._forwarding_error(event)
                if event.get('event') in ('membership-changed', 'readiness'):
                    continue
                if event.get("event") != "state":
                    raise ForwardingSidecarError(
                        f"unexpected forwarding startup event {event.get('event')!r}",
                        code="FORWARD_PROTOCOL",
                        cause="invalid-reply",
                    )
                if event.get("state") == "Running":
                    if not isinstance(event.get("serverPublic"), str) or not isinstance(
                        event.get("clientPublic"), str
                    ):
                        raise ForwardingSidecarError(
                            "forwarding sidecar Running state lacks its public keys", code="FORWARD_PROTOCOL",
                            cause="invalid-reply",
                        )
                    self.server_public = event["serverPublic"]
                    self.client_public = event["clientPublic"]
                    self._validate_running_membership(event)
                    if not isinstance(event.get("peers"), list):
                        raise ForwardingSidecarError(
                            "forwarding sidecar Running state lacks a peers list", code="FORWARD_PROTOCOL",
                            cause="invalid-reply",
                        )
                    self._note_slots_reported(event)
                    return
        finally:
            self._unregister_reply(waiter)

    def _drain_legacy_reply(self) -> float | None:
        """Consume the previous untagged reply before reusing this serial connection."""
        if self._late_forwarding is None:
            return None
        deadline = time.monotonic() + self._timeout
        waiter, expected = self._late_forwarding
        self._late_forwarding = None
        try:
            late = self._next(waiter, deadline=deadline)
            if late.get("event") not in (expected, "error"):
                raise ForwardingSidecarError(
                    "unexpected late forwarding reply", code="FORWARD_PROTOCOL", cause="invalid-reply"
                )
        except ForwardingSidecarError as error:
            self._replies.fail(error)
            self._terminate_owned_process()
            raise
        finally:
            self._unregister_reply(waiter)
        if time.monotonic() >= deadline:
            raise ForwardingSidecarError(
                "forwarding reply drain timed out", code="FORWARD_PROTOCOL", cause="response-timeout"
            )
        return deadline

    def _request(self, payload: Mapping[str, object], expected: str) -> dict[str, Any]:
        with self._lock:
            deadline = self._drain_legacy_reply()
            request = dict(payload)
            request_id = None
            if getattr(self, "_forwarding_request_ids", False):
                request_id = uuid.uuid4().hex
                request["requestId"] = request_id
            waiter = self._register_reply(
                request_id, untagged="any" if request_id is None else "error"
            )
            try:
                write_lock = getattr(self, "_write_lock", self._lock)
                with write_lock:
                    self._send(request)
                if deadline is None:
                    deadline = time.monotonic() + self._timeout
                event = self._next(waiter, deadline=deadline)
                if event.get("event") == "error":
                    raise self._forwarding_error(event)
                if event.get("event") != expected:
                    raise ForwardingSidecarError(
                        f"expected forwarding event {expected!r}; got {event.get('event')!r}",
                        code="FORWARD_PROTOCOL",
                        cause="invalid-reply",
                    )
                return event
            except ForwardingSidecarError as error:
                if request_id is None and error.cause == "response-timeout":
                    self._late_forwarding = waiter, expected
                raise
            finally:
                if self._late_forwarding is None:
                    self._unregister_reply(waiter)

    def _note_slots_reported(self, event: Mapping[str, object]) -> None:
        """Remember the slot ids a ``state`` event names (tcp transport)."""

        slots = event.get("slots")
        if isinstance(slots, list) and all(isinstance(item, str) for item in slots):
            self.slots_reported = tuple(slots)

    def status(self) -> tuple[tuple[str, ...], dict[str, str]]:
        event = self._request({"v": FORWARD_PROTOCOL_VERSION, "op": "status"}, "state")
        self._note_slots_reported(event)
        # An absent peers key means no mapped peer; a non-list is invalid.
        raw_peers = event.get("peers")
        self.peers_reported = "peers" in event
        self.connection_telemetry = parse_connection_telemetry(
            event.get("connectionTelemetry")
        )
        self.derp_map_url, self.derp_map_source = parse_derp_map(event)
        if "peers" not in event:
            raw_peers = []
        if not isinstance(raw_peers, list):
            raise self._status_failure("forwarding status has invalid peers")
        peers: list[str] = []
        mappings: dict[str, str] = {}
        for item in raw_peers:
            if not isinstance(item, dict):
                raise self._status_failure("forwarding status has invalid peers")
            peer, slot = item.get("peer"), item.get("slot")
            # The fixed slot pool is the only mapping shape (no rollback to
            # per-peer loopback ports): every peers entry names its slot.
            if (
                not isinstance(peer, str)
                or not peer
                or not isinstance(slot, str)
                or not slot
                or "localPort" in item
            ):
                raise self._status_failure("forwarding status has invalid peers")
            mappings[peer] = slot
            peers.append(peer)
        return tuple(peers), mappings

    def map_peer(self, peer: str, address: str, slot: str) -> str:
        """Bind a peer onto a fixed Unix/TCP slot and return its wire id.

        TCP port 0 requests a kernel-assigned listener for pool growth.
        """
        if not isinstance(address, str) or not address.startswith("tc"):
            raise ForwardingSidecarError(
                "BAD_REQUEST: address must be a tailcat address",
                code="FORWARD_PROTOCOL", cause="invalid-request",
            )
        if not isinstance(slot, str) or not (
            slot.startswith("/") or slot.startswith("tcp:")
        ):
            raise ForwardingSidecarError(
                "BAD_REQUEST: slot must be an absolute socket path "
                "or a tcp:127.0.0.1:<port> spec", code="FORWARD_PROTOCOL",
                cause="invalid-request",
            )
        event = self._request(
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "map-peer",
                "peer": peer,
                "address": address,
                "slot": slot,
            },
            "peer-mapped",
        )
        answered = event.get("slot")
        grow = slot.startswith("tcp:") and slot.endswith(":0")
        matches = (
            isinstance(answered, str) and answered.startswith("tcp:")
            if grow
            else answered == slot
        )
        if event.get("peer") != peer or not matches or "localPort" in event:
            raise ForwardingSidecarError(
                "peer-mapped event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply"
            )
        assert isinstance(answered, str)
        return answered

    def unmap_peer(self, peer: str) -> None:
        event = self._request(
            {"v": FORWARD_PROTOCOL_VERSION, "op": "unmap-peer", "peer": peer},
            "peer-unmapped",
        )
        if event.get("peer") != peer:
            raise ForwardingSidecarError(
                "peer-unmapped event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply"
            )

    def _require_expose_capability(self) -> None:
        if not self._expose_capable:
            raise ForwardingSidecarError(
                "SIDECAR_EXPOSE_UNSUPPORTED: forwarding sidecar does not advertise "
                "expose, unexpose, and peer-key; install a sidecar with inbound exposure support",
                code="FORWARD_PROTOCOL",
                cause="invalid-request",
            )

    def expose(
        self, exposure: Mapping[str, object], *, admission: str, keys: Sequence[str] = (),
        key_expires_at_ms: Sequence[int] = (),
    ) -> dict[str, object]:
        """Expose a target with an explicit admission; the reply must confirm it."""

        self._require_expose_capability()
        normalized = _normalize_exposure(exposure)
        wire = exposure_wire_request(
            normalized, admission, keys,
            key_expires_at_ms=key_expires_at_ms, expiry_capable=self._expiry_capable,
        )
        event = self._request({"v": FORWARD_PROTOCOL_VERSION, "op": "expose", **wire}, "exposed")
        if not confirmed_admission(event, wire):
            raise ForwardingSidecarError(
                "exposed event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply"
            )
        return normalized

    def unexpose(self, port: int) -> None:
        self._require_expose_capability()
        event = self._request(
            {"v": FORWARD_PROTOCOL_VERSION, "op": "unexpose", "port": port},
            "unexposed",
        )
        if event.get("port") != port:
            raise ForwardingSidecarError(
                "unexposed event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply"
            )

    def peer_key(self, address: str) -> dict[str, object]:
        """The ``peer-key`` operation: which nodekey owns ``addr``."""

        self._require_expose_capability()
        event = self._request(
            {"v": FORWARD_PROTOCOL_VERSION, "op": "peer-key", "addr": address},
            "peer-key",
        )
        if event.get("addr") != address or not isinstance(event.get("found"), bool):
            raise ForwardingSidecarError(
                "peer-key event does not match request", code="FORWARD_PROTOCOL", cause="invalid-reply"
            )
        keys = ("addr", "found", "key")
        return {key: event[key] for key in keys if key in event}

    def derive_client_key(
        self,
        server_public: str,
        *,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        """Return this device's public client identity for one target server."""

        if timeout is not None or cancel is not None:
            return self.derive_client_key_correlated(
                server_public, timeout=timeout, cancel=cancel
            )
        if not self._client_key_derivation_capable:
            raise ForwardingSidecarError(
                "SIDECAR_CLIENT_KEY_DERIVATION_UNSUPPORTED: forwarding sidecar "
                "does not advertise client-key-derivation-v1 with "
                "forwarding-request-id-v1", code="FORWARD_PROTOCOL",
                cause="invalid-request",
            )
        event = self._request(
            {
                "v": FORWARD_PROTOCOL_VERSION,
                "op": "derive-client-key",
                "serverPublic": server_public,
            },
            "client-key-derived",
        )
        if (
            event.get("serverPublic") != server_public
            or not isinstance(event.get("clientPublic"), str)
            or not str(event["clientPublic"]).startswith("nodekey:")
        ):
            raise ForwardingSidecarError(
                "client-key-derived event does not match request", code="FORWARD_PROTOCOL",
                cause="invalid-reply",
            )
        return str(event["clientPublic"])

    def _require_service_capability(self) -> None:
        if not self._service_capable:
            raise ServiceControlError(
                ipc_errors.SERVICE_SIDECAR_UNSUPPORTED,
                "forwarding sidecar does not support service connect",
            )
        if self._service_wire_failed:
            raise ServiceControlError(
                ipc_errors.SERVICE_UNAVAILABLE,
                "forwarding service control is unavailable",
            )

    def _service_request(
        self, payload: Mapping[str, object], *, operation: str, name: str | None
    ) -> dict[str, object] | bool:
        self._require_service_capability()
        request_id = payload["requestId"]
        assert isinstance(request_id, str)
        service_lock = getattr(self, "_service_lock", self._lock)
        with service_lock:
            self._require_service_capability()
            waiter = self._register_reply(request_id)
            try:
                write_lock = getattr(self, "_write_lock", self._lock)
                with write_lock:
                    self._send(payload)
                event = self._next(
                    waiter,
                    deadline=time.monotonic() + self._service_timeout,
                )
                return decode_service_response(
                    event,
                    request_id=request_id,
                    operation=operation,
                    name=name,
                    expected_mapping=payload if operation == "map-service" else None,
                )
            except ServiceControlError as error:
                if error.wire_failed:
                    self._service_wire_failed = True
                    self._terminate_owned_process()
                raise
            except ForwardingSidecarError as error:
                if error.cause == "response-timeout":
                    raise ServiceControlError(
                        ipc_errors.SERVICE_UNAVAILABLE,
                        "forwarding service request timed out",
                    ) from error
                self._service_wire_failed = True
                self._terminate_owned_process()
                raise ServiceControlError(
                    ipc_errors.SERVICE_UNAVAILABLE,
                    "forwarding service control is unavailable",
                    wire_failed=True,
                ) from error
            finally:
                self._unregister_reply(waiter)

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
        request_id = uuid.uuid4().hex
        payload = map_service_request(
            request_id,
            name,
            device_id,
            address,
            server_public,
            remote_port,
            record_generation,
            local_port,
        )
        result = self._service_request(payload, operation="map-service", name=name)
        assert isinstance(result, dict)
        return result

    def unmap_service(self, name: str) -> bool:
        request_id = uuid.uuid4().hex
        payload = unmap_service_request(request_id, name)
        result = self._service_request(payload, operation="unmap-service", name=name)
        assert isinstance(result, bool)
        return result

    def service_status(self) -> dict[str, object]:
        request_id = uuid.uuid4().hex
        payload = service_status_request(request_id)
        result = self._service_request(payload, operation="service-status", name=None)
        assert isinstance(result, dict)
        return result

    def interrupt_for_close(self) -> None:
        """Wake a blocked wire owner without taking its request lock."""
        self._interrupted.set()
        if self._process.poll() is None:
            self._process.kill()

    def close(self) -> None:
        with self._lock:
            if self._closing:
                return
            self._closing = True
            if self._late_forwarding is not None:
                self._unregister_reply(self._late_forwarding[0])
                self._late_forwarding = None
            if self._process.poll() is None:
                waiter = self._register_reply(None, untagged="any")
                try:
                    self._send({"v": FORWARD_PROTOCOL_VERSION, "op": "down"})
                    deadline = time.monotonic() + self._timeout
                    event = self._next(waiter, deadline=deadline)
                    if event.get("event") != "exited":
                        raise ForwardingSidecarError(
                            "forwarding sidecar did not acknowledge down", code="FORWARD_PROTOCOL",
                            cause="shutdown",
                        )
                except ForwardingSidecarError:
                    pass
                finally:
                    self._unregister_reply(waiter)
            self._terminate_owned_process()

    def _terminate_owned_process(self) -> None:
        self._mobile_exposed_port = None
        self._mobile_exposed_target = None
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=self._timeout)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        for stream in (
            self._process.stdin,
            self._process.stdout,
            self._process.stderr,
        ):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


_DIAL_ERRORS = {"canceled", "timeout", "refused", "unreachable", "neterr", "other"}
_DIAL_REASON_KEYS = {"timeout", "refused", "neterr", "other"}
_NEW_DIAL_KEYS = {
    "dialAttempts",
    "dialFailures",
    "dialFailureReasons",
    "splicesEstablished",
    "closeReasons",
    "lastDialAtMs",
}
_MAX_SLOTS = 256


def parse_connection_telemetry(value: object) -> dict[str, Any] | None:
    """Return a bounded, detached projection or reject malformed telemetry."""

    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"ringCapacity", "slots"}:
        raise _invalid()
    capacity, slots = value["ringCapacity"], value["slots"]
    if not _integer(capacity, maximum=256) or capacity == 0:
        raise _invalid()
    if not isinstance(slots, list) or len(slots) > _MAX_SLOTS:
        raise _invalid()
    normalized_slots: list[dict[str, Any]] = []
    for item in slots:
        base_keys = {"peer", "mapPort", "closedCount", "errorCounts", "recent"}
        optional_keys = {"slot", "dialFailureCount", "lastDialError"} | _NEW_DIAL_KEYS
        if (
            not isinstance(item, dict)
            or not base_keys <= set(item)
            or not set(item) <= base_keys | optional_keys
        ):
            raise _invalid()
        peer = item["peer"]
        slot, port = _parse_telemetry_identity(item)
        counters, recent = item["errorCounts"], item["recent"]
        has_new_dial = bool(set(item) & _NEW_DIAL_KEYS)
        reasons = item.get("dialFailureReasons")
        close_reasons = item.get("closeReasons")
        if (
            not isinstance(peer, str)
            or not peer
            or len(peer) > 512
            or not _integer(item["closedCount"])
            or ("dialFailureCount" in item and not _integer(item["dialFailureCount"]))
            or (has_new_dial and not _NEW_DIAL_KEYS <= set(item))
            or (
                has_new_dial
                and (
                    not _integer(item["dialAttempts"])
                    or not _integer(item["dialFailures"])
                    or item["dialFailures"] > item["dialAttempts"]
                    or not _integer(item["splicesEstablished"])
                    or item["splicesEstablished"] > item["dialAttempts"]
                    or item["dialFailures"] + item["splicesEstablished"]
                    != item["dialAttempts"]
                    or not _integer(item["lastDialAtMs"])
                    or not isinstance(reasons, dict)
                    or set(reasons) != _DIAL_REASON_KEYS
                    or not all(_integer(count) for count in reasons.values())
                    or sum(reasons.values()) != item["dialFailures"]
                    or not isinstance(close_reasons, dict)
                    or not all(
                        _error_class(key) and _integer(count)
                        for key, count in close_reasons.items()
                    )
                )
            )
            or (
                "lastDialError" in item
                and (
                    not isinstance(item["lastDialError"], str)
                    or item["lastDialError"] not in _DIAL_ERRORS
                )
            )
            or (
                "lastDialError" in item
                and "dialFailureCount" not in item
                and not has_new_dial
            )
            or (
                "dialFailureCount" in item
                and (item["dialFailureCount"] > 0) != ("lastDialError" in item)
            )
            or (
                has_new_dial
                and item["dialFailures"]
                != item.get("dialFailureCount", item["dialFailures"])
            )
            or (
                has_new_dial and (item["dialFailures"] > 0) != ("lastDialError" in item)
            )
            or not isinstance(counters, dict)
            or not all(
                _error_class(key) and _integer(count) for key, count in counters.items()
            )
            or not isinstance(recent, list)
            or len(recent) > capacity
        ):
            raise _invalid()
        normalized = {
            "peer": peer,
            "mapPort": port,
            "closedCount": item["closedCount"],
            "errorCounts": dict(counters),
            "recent": [
                _parse_close(close, peer=peer, slot=slot, port=port) for close in recent
            ],
        }
        if slot is not None:
            normalized["slot"] = slot
        if "dialFailureCount" in item:
            normalized["dialFailureCount"] = item["dialFailureCount"]
        if has_new_dial:
            for key in _NEW_DIAL_KEYS:
                normalized[key] = (
                    dict(item[key])
                    if key in {"dialFailureReasons", "closeReasons"}
                    else item[key]
                )
        if "lastDialError" in item:
            normalized["lastDialError"] = item["lastDialError"]
        normalized_slots.append(normalized)
    return {"ringCapacity": capacity, "slots": normalized_slots}
