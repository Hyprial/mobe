"""The expected side of the bootstrap peer check.

Decision: daemon-first-z1-peer-uid-20261115.  The daemon socket sat in a
``0700`` state directory with mode ``0600``, so only the owning user could
reach it; the peer uid check was defense in depth, and this module read the
operating-system peer credential of an accepted connection.

Decision: ipc-bootstrap-2026-11-19.  The credential reader moved into the
kernel local IPC seam (``kernel/impl/platform/local_ipc/posix.py``): the
listener's ``accept`` hands the wire host a :class:`LocalIpcPeer` that already
carries the uid, the unreadable-credential record and the transport's
same-user guarantee, so nothing here reads socket options anymore.  What
stays here is the expected uid and the bundled GUI ancestry required for
Windows bootstrap proxy requests.
"""

from __future__ import annotations

import os

from mobe.kernel import LocalIpcPeer, manysys


def own_uid() -> int | None:
    """The uid a peer must have, or ``None`` where the platform has no uids."""

    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else geteuid()


def proxy_peer_pid(peer: LocalIpcPeer) -> int | None:
    """Restrict pipe proxy calls to this bundle's host → CLI → native launcher.

    The wire supplies this value only for the three proxy methods.  A matching
    prefix is necessary but never sufficient: the operator gate still checks
    the complete ancestry, managed processes and the daemon itself.
    """
    if not peer.same_user_enforced:
        return peer.pid
    pid = peer.pipe_client_pid
    if type(pid) is not int or pid <= 1:
        return None
    runtime = manysys.windows_process_image_path(os.getpid())
    if runtime is None or runtime.parts[-2:] != ("runtime", "python.exe"):
        return None
    if manysys.windows_process_image_path(pid) != runtime:
        return None
    cli = manysys.process_parent_pid(pid)
    if cli is None or manysys.windows_process_image_path(cli) != runtime:
        return None
    desktop = manysys.process_parent_pid(cli)
    launcher = runtime.parent.parent / "mobe-desktop.exe"
    if desktop is None or manysys.windows_process_image_path(desktop) != launcher:
        return None
    return pid
