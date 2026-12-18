"""Backend selection: injection works without AF_UNIX and always restores."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import stat
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.runtime._tmp import mobe_test_tmp_root

from mobe.kernel import (
    LocalIpcListener,
    LocalIpcPeer,
    PrivateAccessUnsupported,
    connect_local_ipc,
    listen_local_ipc,
    local_ipc_listen_supported,
    local_ipc_path_limit,
    mkdir_private_directory,
)
from mobe.kernel.impl.manysys.ipc import active_local_ipc_backend
from mobe.kernel.impl.manysys.ipc import local_ipc_backend
from mobe.kernel.impl.manysys.ipc import posix as local_ipc_posix
from mobe.kernel.impl.manysys.ipc.windows import WindowsPipeBackend

from .memory_backend import MemoryPipeBackend
from .test_contract import close_pair, connect_pair, read_frame

_HAS_AF_UNIX = hasattr(socket, "AF_UNIX")


@pytest.fixture
def ipc_root() -> Iterator[Path]:
    root = Path(tempfile.mkdtemp(prefix="mobe-lipc-sel-", dir=mobe_test_tmp_root()))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_listen_works_without_af_unix_through_an_injected_backend(
    ipc_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _HAS_AF_UNIX:
        pytest.skip("this platform has no AF_UNIX to remove")
    monkeypatch.delattr(socket, "AF_UNIX")
    with local_ipc_backend(MemoryPipeBackend()):
        pair = connect_pair(ipc_root / "daemon.sock")
        try:
            pair.client.sendall(b'{"version":1,"id":"no-af-unix"}\n')
            assert read_frame(pair.stream)["id"] == "no-af-unix"
        finally:
            pair.stream.close()
            pair.client.close()
            pair.listener.close()


@pytest.mark.skipif(os.name == "nt", reason="the default AF_UNIX backend is POSIX only")
def test_injection_is_restored_after_the_context_exits(ipc_root: Path) -> None:
    with local_ipc_backend(MemoryPipeBackend()):
        listener = listen_local_ipc(ipc_root / "injected.sock")
        listener.close()
        assert not stat.S_ISSOCK((ipc_root / "injected.sock").stat().st_mode)
    listener = listen_local_ipc(ipc_root / "default.sock")
    try:
        assert stat.S_ISSOCK((ipc_root / "default.sock").stat().st_mode)
    finally:
        listener.close()


@pytest.mark.skipif(os.name == "nt", reason="the default AF_UNIX backend is POSIX only")
def test_the_default_backend_is_the_unix_socket(ipc_root: Path) -> None:
    listener = listen_local_ipc(ipc_root / "default.sock")
    try:
        assert stat.S_ISSOCK((ipc_root / "default.sock").stat().st_mode)
    finally:
        listener.close()


def test_the_injected_backend_owns_the_path_limit() -> None:
    with local_ipc_backend(MemoryPipeBackend()):
        assert local_ipc_path_limit() is None


@pytest.mark.skipif(os.name == "nt", reason="the AF_UNIX path limit is POSIX only")
def test_the_default_backend_reports_the_af_unix_path_limit() -> None:
    limit = local_ipc_path_limit()
    assert isinstance(limit, int)
    assert limit >= 100


def test_connect_reaches_the_injected_listener_only(ipc_root: Path) -> None:
    backend = MemoryPipeBackend()
    with local_ipc_backend(backend):
        listener = listen_local_ipc(ipc_root / "daemon.sock")
        try:
            client = connect_local_ipc(ipc_root / "daemon.sock", 1.0)
            client.close()
        finally:
            listener.close()
        with pytest.raises(OSError):
            connect_local_ipc(ipc_root / "daemon.sock", 1.0)


@pytest.mark.skipif(os.name == "nt", reason="the AF_UNIX backend is POSIX only")
def test_the_backend_hardens_the_endpoint_between_bind_and_listen(
    ipc_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Endpoint hardening belongs to the backend, in the daemon's old order.

    The pre-seam server did bind, chmod 0600, listen; the entry point must not
    add a chmod after listen, and nothing may follow the listen.
    """

    events: list[str] = []
    real_socket = socket.socket

    class RecordingSocket(real_socket):
        def bind(self, address) -> None:  # type: ignore[no-untyped-def]
            events.append("bind")
            super().bind(address)

        def listen(self, *args: object, **kwargs: object) -> None:
            events.append("listen")
            super().listen(*args, **kwargs)  # type: ignore[arg-type]

    real_chmod = os.chmod

    def recording_chmod(path: object, mode: int) -> None:
        events.append(f"chmod:{oct(mode)}")
        real_chmod(path, mode)  # type: ignore[arg-type]

    monkeypatch.setattr(
        local_ipc_posix,
        "socket",
        SimpleNamespace(
            socket=RecordingSocket,
            AF_UNIX=socket.AF_UNIX,
            SOCK_STREAM=socket.SOCK_STREAM,
        ),
    )
    monkeypatch.setattr(local_ipc_posix, "os", SimpleNamespace(chmod=recording_chmod))

    listener = listen_local_ipc(ipc_root / "order.sock")
    try:
        assert events == ["bind", "chmod:0o600", "listen"]
    finally:
        listener.close()


@pytest.mark.skipif(os.name == "nt", reason="the AF_UNIX peer credential is POSIX only")
def test_accept_reports_an_unreadable_uid_instead_of_raising(
    ipc_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unreadable peer credential is a recorded field, never an accept error.

    The daemon server never read uids before the seam and its accept loop must
    stay error-free here; the bootstrap refusal-on-unreadable rule is the
    caller's decision (the later wire.py slice), taken from this field.
    """

    def refusing(_connection: object) -> int | None:
        raise OSError("peer credential is unreadable")

    monkeypatch.setattr(local_ipc_posix, "read_peer_uid", refusing)
    pair = connect_pair(ipc_root / "daemon.sock")
    try:
        assert pair.peer.pid == os.getpid()
        assert pair.peer.uid is None
        assert pair.peer.uid_unreadable is True
        assert pair.peer.same_user_enforced is False
        pair.client.sendall(b'{"version":1,"id":"uid-test"}\n')
        assert read_frame(pair.stream)["id"] == "uid-test"
    finally:
        close_pair(pair)


def test_a_second_different_injection_is_rejected_while_one_is_active() -> None:
    first, second = MemoryPipeBackend(), MemoryPipeBackend()
    with local_ipc_backend(first):
        with pytest.raises(RuntimeError, match="local IPC backend"):
            with local_ipc_backend(second):
                pass
        assert active_local_ipc_backend() is first


def test_forcing_the_default_is_rejected_while_an_injection_is_active() -> None:
    with local_ipc_backend(MemoryPipeBackend()):
        with pytest.raises(RuntimeError, match="local IPC backend"):
            with local_ipc_backend(None):
                pass


def test_the_same_backend_may_nest_and_exits_in_order() -> None:
    backend = MemoryPipeBackend()
    with local_ipc_backend(backend):
        with local_ipc_backend(backend):
            assert active_local_ipc_backend() is backend
        assert active_local_ipc_backend() is backend
    with local_ipc_backend(MemoryPipeBackend()):
        assert active_local_ipc_backend() is not backend


def test_an_exited_injection_does_not_leak_into_a_later_one() -> None:
    leaked = MemoryPipeBackend()
    with local_ipc_backend(leaked):
        pass
    with local_ipc_backend(MemoryPipeBackend()):
        assert active_local_ipc_backend() is not leaked


def test_a_concurrent_different_injection_is_rejected_not_interleaved() -> None:
    """One thread holds an injection; a challenger thread is refused outright.

    The selection is process-global on purpose (a daemon or host thread must
    see a main-thread injection), so the guard is mutual exclusion between
    different backends rather than thread isolation.
    """

    entered = threading.Event()
    release = threading.Event()
    outcomes: list[str] = []
    held = MemoryPipeBackend()

    def hold() -> None:
        with local_ipc_backend(held):
            entered.set()
            outcomes.append("held")
            assert release.wait(2.0)
        outcomes.append("released")

    def challenge() -> None:
        assert entered.wait(2.0)
        try:
            with local_ipc_backend(MemoryPipeBackend()):
                outcomes.append("intruder-held")
        except RuntimeError:
            outcomes.append("rejected")

    holder = threading.Thread(target=hold)
    challenger = threading.Thread(target=challenge)
    holder.start()
    challenger.start()
    try:
        challenger.join(2.0)
        assert not challenger.is_alive()
    finally:
        release.set()
        holder.join(2.0)
    assert "intruder-held" not in outcomes
    assert "rejected" in outcomes
    assert outcomes[-1] == "released"
    with local_ipc_backend(MemoryPipeBackend()):
        pass


def test_an_injection_is_served_to_threads_that_listen_or_connect() -> None:
    with local_ipc_backend(MemoryPipeBackend()):
        seen: dict[str, object] = {}

        def consume() -> None:
            seen["limit"] = local_ipc_path_limit()

        worker = threading.Thread(target=consume)
        worker.start()
        worker.join(2.0)
        assert not worker.is_alive()
        assert seen["limit"] is None


def test_local_ipc_listen_supported_queries_active_backend_and_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "posix" and _HAS_AF_UNIX:
        assert local_ipc_listen_supported() is True
    with local_ipc_backend(SimpleNamespace(listen_supported=lambda: True, path_limit=lambda: None)):
        assert local_ipc_listen_supported() is True
    with local_ipc_backend(SimpleNamespace(listen_supported=lambda: False, path_limit=lambda: 100)):
        assert local_ipc_listen_supported() is False
    with local_ipc_backend(SimpleNamespace(path_limit=lambda: 100)):
        assert local_ipc_listen_supported() is False
    monkeypatch.setitem(sys.modules, "mobe.kernel.impl.manysys.ipc.windows_pipe", None)
    with local_ipc_backend(WindowsPipeBackend()):
        assert local_ipc_listen_supported() is False
    if os.name == "posix" and _HAS_AF_UNIX:
        monkeypatch.setattr(local_ipc_posix.sys, "platform", "freebsd14")
        assert local_ipc_listen_supported() is False
        monkeypatch.undo()
        monkeypatch.delattr(socket, "AF_UNIX")
        assert local_ipc_listen_supported() is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX mobile ingress uses AF_UNIX directories")
def test_mobile_posix_listener_uses_platform_root_permissions_and_cleanup(ipc_root: Path) -> None:
    parent = ipc_root / "private-ingress"
    mkdir_private_directory(parent, mode=0o700)
    hint = parent / "mobile.sock"
    listener = listen_local_ipc(hint, exclusive=True, mobile=True)
    try:
        target = listener.forwarding_target
        assert target is not None and re.fullmatch(r"local:[0-9a-f]{32}", target)
        actual = listener.endpoint
        assert actual is not None and actual.exists()
        expected_root = Path("/private/tmp") if sys.platform == "darwin" else Path("/tmp")
        assert actual.parent.parent == expected_root
        assert actual.parent.name == f"mobe-mobile-{os.geteuid()}-{target[6:]}"
        assert actual.name == "s"
        dir_stat = actual.parent.lstat()
        sock_stat = actual.lstat()
        assert stat.S_ISDIR(dir_stat.st_mode) and not stat.S_ISLNK(dir_stat.st_mode)
        assert dir_stat.st_uid == os.geteuid() and stat.S_IMODE(dir_stat.st_mode) == 0o700
        assert stat.S_ISSOCK(sock_stat.st_mode) and not stat.S_ISLNK(sock_stat.st_mode)
        assert sock_stat.st_uid == os.geteuid() and stat.S_IMODE(sock_stat.st_mode) == 0o600
        assert not hint.exists()
    finally:
        listener.close()
    assert listener.forwarding_target is None
    assert not actual.exists()
    assert not actual.parent.exists()
    listener.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mobile root checks apply on POSIX")
def test_mobile_posix_listener_rejects_unsafe_roots_parents_and_targets(
    ipc_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_dir = ipc_root / "private"
    mkdir_private_directory(private_dir, mode=0o700)
    hint = private_dir / "mobile.sock"

    with pytest.raises(ValueError):
        listen_local_ipc(hint, exclusive=False, mobile=True)
    with pytest.raises(ValueError):
        listen_local_ipc(hint, exclusive=True, mobile=True, gui_write_sid="S-1-4-1-1")

    public_dir = ipc_root / "public"
    public_dir.mkdir(mode=0o755)
    os.chmod(public_dir, 0o755)
    with pytest.raises(PrivateAccessUnsupported):
        listen_local_ipc(public_dir / "mobile.sock", exclusive=True, mobile=True)

    symlink_root = ipc_root / "tmp-link"
    symlink_root.symlink_to(Path("/private/tmp") if sys.platform == "darwin" else Path("/tmp"))
    for bad_root in (Path("relative-tmp"), ipc_root, symlink_root):
        monkeypatch.setattr(local_ipc_posix, "_mobile_posix_root", lambda r=bad_root: r)
        with pytest.raises(PrivateAccessUnsupported):
            listen_local_ipc(hint, exclusive=True, mobile=True)
    monkeypatch.undo()

    monkeypatch.setattr(local_ipc_posix.sys, "platform", "freebsd14")
    with pytest.raises(PrivateAccessUnsupported):
        listen_local_ipc(hint, exclusive=True, mobile=True)
    monkeypatch.undo()

    fail_nonce = secrets.token_hex(16)
    expected_root = Path("/private/tmp") if sys.platform == "darwin" else Path("/tmp")
    expected_dir = expected_root / f"mobe-mobile-{os.geteuid()}-{fail_nonce}"
    monkeypatch.setattr(local_ipc_posix.secrets, "token_hex", lambda _n=16: fail_nonce)

    def failing_socket(*_args: object, **_kwargs: object) -> object:
        raise OSError("emfile")

    monkeypatch.setattr(
        local_ipc_posix,
        "socket",
        SimpleNamespace(
            socket=failing_socket,
            AF_UNIX=socket.AF_UNIX,
            SOCK_STREAM=socket.SOCK_STREAM,
        ),
    )
    with pytest.raises(OSError, match="emfile"):
        listen_local_ipc(hint, exclusive=True, mobile=True)
    assert not expected_dir.exists()
    monkeypatch.undo()

    closed_flag: list[bool] = []

    class _DummyRawListener:
        def close(self) -> None:
            closed_flag.append(True)

    bad_backend = SimpleNamespace(
        listen_supported=lambda: True,
        path_limit=lambda: None,
        listen=lambda *_args, **_kwargs: LocalIpcListener(
            _DummyRawListener(),
            peer_factory=lambda _c: LocalIpcPeer(pid=None, uid=None, same_user_enforced=True),
            forwarding_target="unix:/tmp/evil",
        ),
    )
    with local_ipc_backend(bad_backend):
        with pytest.raises(ValueError):
            listen_local_ipc(hint, exclusive=True, mobile=True)
    assert closed_flag == [True]


@pytest.mark.skipif(os.name == "nt", reason="POSIX mobile collision and ownership checks apply on POSIX")
def test_mobile_posix_collision_and_replacement_never_touch_foreign_entries(
    ipc_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = ipc_root / "private"
    mkdir_private_directory(parent, mode=0o700)
    hint = parent / "mobile.sock"

    fixed_nonce = secrets.token_hex(16)
    monkeypatch.setattr(local_ipc_posix.secrets, "token_hex", lambda _n=16: fixed_nonce)
    first = listen_local_ipc(hint, exclusive=True, mobile=True)
    try:
        with pytest.raises(FileExistsError):
            listen_local_ipc(hint, exclusive=True, mobile=True)
        assert first.endpoint is not None and first.endpoint.exists()
    finally:
        first.close()
    monkeypatch.undo()

    listener = listen_local_ipc(hint, exclusive=True, mobile=True)
    actual = listener.endpoint
    assert actual is not None
    backup_sock = actual.parent / "moved-sock"
    try:
        actual.rename(backup_sock)
        actual.write_text("foreign-socket", encoding="utf-8")
    finally:
        listener.close()
    try:
        assert actual.read_text(encoding="utf-8") == "foreign-socket"
    finally:
        shutil.rmtree(actual.parent, ignore_errors=True)

    listener2 = listen_local_ipc(hint, exclusive=True, mobile=True)
    actual2 = listener2.endpoint
    assert actual2 is not None
    orig_dir = actual2.parent
    moved_dir = ipc_root / "moved-mobile-dir"
    try:
        orig_dir.rename(moved_dir)
        orig_dir.mkdir(mode=0o700)
        (orig_dir / "s").write_text("foreign-dir-entry", encoding="utf-8")
    finally:
        listener2.close()
    try:
        assert (orig_dir / "s").read_text(encoding="utf-8") == "foreign-dir-entry"
    finally:
        shutil.rmtree(orig_dir, ignore_errors=True)
        shutil.rmtree(moved_dir, ignore_errors=True)
