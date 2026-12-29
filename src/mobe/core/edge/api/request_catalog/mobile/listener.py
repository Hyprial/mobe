"""Local IPC PROXY v2 listener for mobile pairing and authenticated whitelist RPC streams."""

from __future__ import annotations

import errno
import logging
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mobe.core.edge.services.orgfs_web.webserver.interface import (
    PROXY_V2_IDENTITY_TLV_TYPE,
    ProxyProtocolError,
    read_proxy_v2_header,
)
from mobe.kernel import (
    PrivateAccessUnsupported,
    ipc_errors,
    listen_local_ipc,
    local_ipc_listen_supported,
    mkdir_private_directory,
    secure_private_directory,
)

from .admission import (
    TargetHostResolver,
    handle_hello,
    handle_pair_frame,
    handle_pair_status_frame,
    handle_rpc_request,
)

if TYPE_CHECKING:
    from ..registry import MethodRegistry
from .codec import NODEKEY_RE
from .methods import retire_unused_exposure
from .paired import paired_session
from .state import MobileAccessStore
from .wire import (
    FrameProtocolError,
    check_protocol_version,
    error_frame,
    read_frame,
    safe_request_id,
    write_frame,
)

MOBILE_INGRESS_RELPATH = Path("state") / "mobile-ingress" / "mobile.sock"
HANDSHAKE_TIMEOUT_SECONDS = 10.0
IDLE_TIMEOUT_SECONDS = 60.0
MAX_CONCURRENT_STREAMS = 32
MAX_STREAMS_PER_BINDING = 4

_LOGGER = logging.getLogger(__name__)


def mobile_ingress_socket_path(mobe_home: Path) -> Path:
    """Return the private mobile socket or pipe hint path."""

    return Path(mobe_home) / MOBILE_INGRESS_RELPATH


def _read_peer_nodekey(stream: Any) -> str:
    _src, _port, tlvs = read_proxy_v2_header(stream)
    raw = tlvs.get(PROXY_V2_IDENTITY_TLV_TYPE)
    if raw is None:
        raise ProxyProtocolError("missing PROXY v2 identity TLV 0xE0")
    try:
        peer_public = raw.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise ProxyProtocolError("identity TLV is not valid UTF-8") from error
    if not NODEKEY_RE.fullmatch(peer_public):
        raise ProxyProtocolError("identity TLV does not match nodekey format")
    return peer_public


class _DeadlineStream:
    """Stream adapter enforcing a single monotonic deadline across handshake reads."""

    def __init__(self, stream: Any, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def recv(self, size: int) -> bytes:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0.0:
            raise TimeoutError("mobile admission handshake deadline exceeded")
        self._stream.settimeout(remaining)
        return self._stream.recv(size)


class MobileAdmissionServer:
    """Dedicated daemon-process listener serving mobile pairing and RPC over PROXY v2."""

    def __init__(
        self,
        app: Any,
        *,
        socket_path: Path | None = None,
        registry: MethodRegistry | None = None,
        handshake_timeout: float = HANDSHAKE_TIMEOUT_SECONDS,
        idle_timeout: float = IDLE_TIMEOUT_SECONDS,
        max_streams: int = MAX_CONCURRENT_STREAMS,
        max_streams_per_binding: int = MAX_STREAMS_PER_BINDING,
        expected_target_host_resolver: TargetHostResolver | None = None,
        log: Callable[..., Any] | None = None,
    ) -> None:
        self._app = app
        self._socket_path = (
            Path(socket_path)
            if socket_path is not None
            else mobile_ingress_socket_path(Path(app.mobe_home))
        )
        self._registry = registry
        self._handshake_timeout = handshake_timeout
        self._idle_timeout = idle_timeout
        self._max_streams = max_streams
        self._max_streams_per_binding = max_streams_per_binding
        self._target_host_resolver = expected_target_host_resolver
        self._log = log
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._listener: Any | None = None
        self._accept_thread: threading.Thread | None = None
        self._streams: set[Any] = set()
        self._workers: set[threading.Thread] = set()
        self._binding_streams: dict[str, int] = {}

    @property
    def socket_path(self) -> Path:
        with self._lock:
            endpoint = None if self._listener is None else getattr(self._listener, "endpoint", None)
        return endpoint if isinstance(endpoint, Path) else self._socket_path

    @property
    def forwarding_target(self) -> str | None:
        with self._lock:
            return None if self._listener is None else self._listener.forwarding_target

    def _warn(self, event: str, **fields: Any) -> None:
        if callable(self._log):
            try:
                self._log("warn", "mobile", event, **fields)
                return
            except Exception:
                pass
        _LOGGER.warning("%s %s", event, fields)

    def start(self) -> bool:
        """Bind the local IPC listener and launch its accept thread."""

        if not local_ipc_listen_supported():
            self._warn("mobile.admission.skipped", reason="local-ipc-unsupported")
            return False
        with self._lock:
            if self._listener is not None:
                return True
            self._stop_event.clear()
            try:
                directory = self._socket_path.parent
                mkdir_private_directory(directory, parents=True, exist_ok=True)
                secure_private_directory(directory)
                listener = listen_local_ipc(self._socket_path, backlog=32, exclusive=True, mobile=True)
            except PrivateAccessUnsupported as error:
                raise OSError("unsafe mobile ingress endpoint") from error
            try:
                listener.settimeout(0.2)
                self._listener = listener
                thread = threading.Thread(
                    target=self._accept_loop,
                    name="mobile-admission-accept",
                    daemon=True,
                )
                self._accept_thread = thread
                thread.start()
            except BaseException:
                self._listener = None
                self._accept_thread = None
                try:
                    listener.close()
                except OSError:
                    pass
                raise
            return True

    def close(self, timeout: float = 2.0) -> None:
        """Stop accepting, close active streams, join threads, and release the live endpoint."""

        self._stop_event.set()
        with self._lock:
            listener = self._listener
            self._listener = None
            streams = list(self._streams)
            accept_thread = self._accept_thread
            self._accept_thread = None
            workers = list(self._workers)
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        for stream in streams:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        deadline = time.monotonic() + max(0.0, timeout)
        if accept_thread is not None and accept_thread is not threading.current_thread():
            accept_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=max(0.0, deadline - time.monotonic()))
        for stream in streams:
            try:
                stream.close()
            except OSError:
                pass

    def _retire_expired_exposure(self) -> None:
        try:
            lookup = self._app.mobile_access_store
        except AttributeError:
            return
        store = lookup() if lookup is not None else None
        if not isinstance(store, MobileAccessStore) or not store.exposure_lock.acquire(blocking=False):
            return
        try:
            if store.exposure_open:
                resolve = self._app.trusted_owner_uid
                uid = resolve() if resolve is not None else None
                if isinstance(uid, str) and uid.strip():
                    retire_unused_exposure(self._app, store, uid.strip())
            store.prune_expired_receipts()
        except (OSError, RuntimeError) as error:
            self._warn("mobile.exposure.cleanup_failed", reason=type(error).__name__)
        finally:
            store.exposure_lock.release()

    def _accept_loop(self) -> None:
        next_cleanup = time.monotonic() + 1
        while not self._stop_event.is_set():
            if time.monotonic() >= next_cleanup:
                self._retire_expired_exposure()
                next_cleanup = time.monotonic() + 1
            listener = self._listener
            if listener is None:
                break
            try:
                stream, _peer = listener.accept()
            except TimeoutError:
                continue
            except OSError as error:
                if self._stop_event.is_set():
                    break
                if error.errno in {errno.EBADF, errno.EINVAL}:
                    with self._lock:
                        if self._listener is not listener:
                            return
                        self._listener = None
                    self._warn("mobile.admission.listener_lost", reason=type(error).__name__)
                    listener.close()
                    return
                self._warn("mobile.admission.accept_failed", reason=type(error).__name__)
                continue
            with self._lock:
                if self._stop_event.is_set() or len(self._streams) >= self._max_streams:
                    try:
                        stream.close()
                    except OSError:
                        pass
                    continue
                self._streams.add(stream)
                worker = threading.Thread(
                    target=self._run_stream,
                    args=(stream,),
                    name="mobile-admission-stream",
                    daemon=True,
                )
                self._workers.add(worker)
                worker.start()

    def _acquire_binding_slot(self, binding_id: str) -> bool:
        with self._lock:
            active = self._binding_streams.get(binding_id, 0)
            if active >= self._max_streams_per_binding:
                return False
            self._binding_streams[binding_id] = active + 1
            return True

    def _release_binding_slot(self, binding_id: str) -> None:
        with self._lock:
            active = self._binding_streams.get(binding_id, 0)
            if active <= 1:
                self._binding_streams.pop(binding_id, None)
            else:
                self._binding_streams[binding_id] = active - 1

    def _run_stream(self, stream: Any) -> None:
        binding_id: str | None = None
        try:
            handshake_deadline = time.monotonic() + self._handshake_timeout
            handshake_stream = _DeadlineStream(stream, handshake_deadline)
            peer_public = _read_peer_nodekey(handshake_stream)
            first = read_frame(handshake_stream)
            if first is None:
                return
            stream.settimeout(self._idle_timeout)
            frame_type = first.get("type")
            if frame_type == "pair":
                reply = handle_pair_frame(
                    self._app,
                    first,
                    peer_public=peer_public,
                    expected_target_host_resolver=self._target_host_resolver,
                )
                write_frame(stream, reply)
                return
            if frame_type == "pair-status":
                reply = handle_pair_status_frame(
                    self._app,
                    first,
                    peer_public=peer_public,
                    expected_target_host_resolver=self._target_host_resolver,
                )
                write_frame(stream, reply)
                return
            if frame_type == "hello":
                session, reply = handle_hello(
                    self._app,
                    first,
                    peer_public=peer_public,
                    registry=self._registry,
                    expected_target_host_resolver=self._target_host_resolver,
                )
                if session is None:
                    write_frame(stream, reply)
                    return
                if not self._acquire_binding_slot(session.binding_id):
                    return
                binding_id = session.binding_id
                with paired_session(self._app, session) as served:
                    write_frame(stream, reply)
                    self._serve_rpc_loop(stream, served)
                return
            req_id = safe_request_id(first)
            ver_err = check_protocol_version(first, require_interface_version=False)
            if ver_err is not None:
                write_frame(
                    stream,
                    error_frame(
                        request_id=req_id,
                        code=ipc_errors.VERSION_MISMATCH,
                        message="incompatible mobile protocol version",
                        data=ver_err,
                    ),
                )
                return
            write_frame(
                stream,
                error_frame(
                    request_id=req_id,
                    code=ipc_errors.INVALID_ARGUMENT,
                    message="unexpected initial frame type",
                ),
            )
        except (ProxyProtocolError, FrameProtocolError, TimeoutError, OSError):
            return
        finally:
            if binding_id is not None:
                self._release_binding_slot(binding_id)
            try:
                stream.close()
            except OSError:
                pass
            current = threading.current_thread()
            with self._lock:
                self._streams.discard(stream)
                self._workers.discard(current)

    def _serve_rpc_loop(self, stream: Any, session: Any) -> None:
        stream.settimeout(self._idle_timeout)
        while not self._stop_event.is_set():
            frame = read_frame(stream)
            if frame is None:
                return
            if frame.get("type") == "stream-request":
                from .. import mobile

                serve = getattr(mobile, "serve_stream_request", None)
                if callable(serve):
                    serve(
                        self._app, session, frame, stream=stream, stop_event=self._stop_event,
                        registry=self._registry, expected_target_host_resolver=self._target_host_resolver,
                    )
                    return
            if frame.get("type") != "request":
                req_id = safe_request_id(frame)
                ver_err = check_protocol_version(frame, require_interface_version=False)
                if ver_err is not None:
                    write_frame(
                        stream,
                        error_frame(
                            request_id=req_id,
                            code=ipc_errors.VERSION_MISMATCH,
                            message="incompatible mobile protocol version",
                            data=ver_err,
                        ),
                    )
                    return
                write_frame(
                    stream,
                    error_frame(
                        request_id=req_id,
                        code=ipc_errors.INVALID_ARGUMENT,
                        message="only request frames are allowed after hello",
                    ),
                )
                return
            response, should_close = handle_rpc_request(
                self._app,
                session,
                frame,
                registry=self._registry,
                expected_target_host_resolver=self._target_host_resolver,
                peer_gone=getattr(stream, "peer_disconnected", None),
            )
            write_frame(stream, response)
            if should_close:
                return
