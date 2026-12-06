# S5 decision: use atomic MSG_CMSG_CLOEXEC on Linux. macOS may receive an
# inheritable fd briefly before the receiver applies FD_CLOEXEC. In the
# audited src/mobe daemon paths, subprocesses close unrelated descriptors.
# The sole pass_fds allowlist is core/edge/adapters/platform/lark/worker/
# process.py:691–709: it passes its own ready pipe writer and control socket.
# Reassess this window for any new pass_fds, close_fds=False, direct fork or
# posix_spawn. The viewer receives the validated TTY as standard I/O.
"""One non-inheritable, read/write TTY on an already admitted local IPC connection."""

from array import array
from collections.abc import Iterator
from contextlib import contextmanager
import os
import socket


def supported(transport) -> bool:
    return (
        isinstance(transport, socket.socket)
        and transport.family == getattr(socket, "AF_UNIX", None)
        and transport.type == socket.SOCK_STREAM
        and hasattr(transport, "sendmsg")
        and hasattr(transport, "recvmsg")
        and hasattr(socket, "SCM_RIGHTS")
    )


def _validate(fd: int) -> None:
    import fcntl

    if not os.isatty(fd) or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR:
        raise ValueError("handoff requires a read/write terminal")
    if os.path.basename(os.ttyname(fd)) == "ptmx":
        raise ValueError("handoff requires a terminal, not its master")


@contextmanager
def send_tty(transport, fd: int) -> Iterator[None]:
    if not supported(transport):
        raise NotImplementedError("local transport cannot transfer a terminal")
    import termios

    _validate(fd)
    mode = termios.tcgetattr(fd)
    try:
        sent = transport.sendmsg(
            [b"T"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [fd]))]
        )
        if sent != 1:
            raise BrokenPipeError("local terminal handoff failed")
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, mode)


@contextmanager
def receive_tty(transport) -> Iterator[int]:
    if not supported(transport):
        raise NotImplementedError("local transport cannot transfer a terminal")
    import termios

    fds = array("i")
    cloexec = getattr(socket, "MSG_CMSG_CLOEXEC", 0)
    data, anc, flags, _ = transport.recvmsg(1, socket.CMSG_SPACE(fds.itemsize), cloexec)
    try:
        for level, kind, payload in anc:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.frombytes(payload[: len(payload) // fds.itemsize * fds.itemsize])
        if not cloexec:
            for received_fd in fds:
                os.set_inheritable(received_fd, False)
        if data != b"T" or flags & socket.MSG_CTRUNC or len(fds) != 1:
            raise ValueError("expected exactly one terminal descriptor")
        fd = fds[0]
        _validate(fd)
        mode = termios.tcgetattr(fd)
        try:
            yield fd
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, mode)
    finally:
        for fd in fds:
            os.close(fd)
