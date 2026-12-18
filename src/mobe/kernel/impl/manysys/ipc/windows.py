# Decision record (manysys/ipc/windows, W1-MANYSYS 2026-11-21):
# - Migrated from kernel/impl/platform/local_ipc/windows.py into manysys/ipc.
# - Lazily imports manysys.ipc.windows_pipe at listen/connect time so pywin32
#   named-pipe bindings stay unimported on POSIX.
"""The Windows named-pipe backend: the existing listener behind the seam.

Decision record (ipc-seam 2026-11-19): this adapter lazily loads
``kernel/impl/manysys/ipc/windows_pipe`` (which stays unimported on POSIX) and
presents it as a local IPC backend.  The pipe's DACL grants only the current
user plus an explicit desktop-launcher capability, so the accepted peer reports
``same_user_enforced=True``.  Keep its OS-reported client PID separate from
the general peer credentials.  ``backlog`` and ``clock``
have no pipe equivalent and are accepted unused.
"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
from typing import Any

from mobe.kernel.impl.manysys.fs.private_access import write_private_file_atomic
from mobe.kernel.impl.manysys.ipc.streams import (
    LocalIpcListener,
    LocalIpcPeer,
    LocalIpcStream,
    unlink_owned_endpoint,
)


def _pipe_peer(connection: Any) -> LocalIpcPeer:
    return LocalIpcPeer(
        pid=None, uid=None, same_user_enforced=True, pipe_client_pid=connection.client_pid()
    )


class WindowsPipeBackend:
    """The current-user named pipe behind the local IPC seam."""

    def listen_supported(self) -> bool:
        try:
            from mobe.kernel.impl.manysys.ipc.windows_pipe import PipeListener
        except (ImportError, OSError):
            return False
        return callable(PipeListener)

    def listen(
        self, endpoint: Path, *, backlog: int, gui_write_sid: str | None,
        exclusive: bool = False, mobile: bool = False,
    ) -> LocalIpcListener:
        from mobe.kernel.impl.manysys.ipc.windows_pipe import PipeListener

        if mobile and (not exclusive or gui_write_sid is not None):
            raise ValueError("mobile ingress requires an exclusive current-user listener")
        if not exclusive:
            listener = PipeListener(endpoint, gui_write_sid=gui_write_sid)
            return LocalIpcListener(listener, peer_factory=_pipe_peer, endpoint=Path(endpoint))

        nonce = secrets.token_hex(16) if mobile else None
        actual_endpoint = (
            Path(endpoint).parent / f"mobile-{nonce}.hint"
            if mobile
            else Path(endpoint)
        )
        identity: os.stat_result | None = None

        def record_identity(metadata: os.stat_result) -> None:
            nonlocal identity
            identity = metadata

        def publish(hint: bytes) -> None:
            write_private_file_atomic(
                actual_endpoint, hint, exclusive=True, create_parent=False,
                before_publish=record_identity,
            )

        def remove_hint() -> None:
            if identity is not None:
                unlink_owned_endpoint(actual_endpoint, identity)

        try:
            listener = PipeListener(
                actual_endpoint,
                gui_write_sid=gui_write_sid,
                publish_hint=publish,
                mobile=mobile,
                nonce=nonce,
            )
        except BaseException as error:
            remove_hint()
            if mobile:
                from mobe.kernel.impl.manysys.ipc.windows_pipe import pywintypes

                if isinstance(error, pywintypes.error):
                    raise OSError(error.winerror, "mobile pipe creation failed") from error
            raise
        return LocalIpcListener(
            listener, peer_factory=_pipe_peer, remove_endpoint=remove_hint,
            forwarding_target=listener.forwarding_target,
            endpoint=actual_endpoint,
        )

    def connect(
        self, endpoint: Path, timeout: float, *, clock: Any | None = None
    ) -> LocalIpcStream:
        from mobe.kernel.impl.manysys.ipc.windows_pipe import connect

        return LocalIpcStream(connect(endpoint, timeout))

    def path_limit(self) -> int | None:
        return None
