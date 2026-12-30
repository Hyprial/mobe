"""Short test-state roots for daemon and AF_UNIX fixtures.

Decision (2026-11-23, PR #3106 real-Windows acceptance): Windows has no
``/tmp`` and no AF_UNIX ``sun_path`` limit (local IPC is a named pipe), so the
unset default there is the platform temp directory and the macOS socket-length
assertion applies to POSIX only.

Decision (2026-12-25, hc-only full run): an Agent start checks that the private
terminal holder's socket path fits the local IPC limit (107 bytes on Linux), and
that path grows from the daemon home. A test whose application takes pytest's
own temporary directory as its home is refused on CI for length alone. Such a
module imports ``short_tmp_path``, which replaces ``tmp_path`` there with a
directory under the short test root. The directory is removed like any other
``tmp_path``, by the protocol hook in ``tests/conftest.py``. The product limit
is not changed.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest


_MACOS_SUN_PATH_LIMIT = 104
_TYPICAL_SOCKET_SUFFIX = "mobe-test-xxxxxxxx/state/daemon.sock"


def mobe_test_tmp_root() -> str:
    """Return the CI RAM-disk root, preserving ``/tmp`` locally."""

    if os.name == "nt":
        return os.environ.get("MOBE_TEST_TMP_ROOT") or tempfile.gettempdir()
    root = os.environ.get("MOBE_TEST_TMP_ROOT") or "/tmp"
    socket_path = os.path.join(root, _TYPICAL_SOCKET_SUFFIX)
    assert len(os.fsencode(socket_path)) < _MACOS_SUN_PATH_LIMIT, (
        "MOBE_TEST_TMP_ROOT is too long for a typical macOS AF_UNIX socket: "
        f"{socket_path!r}"
    )
    return root


@pytest.fixture(name="tmp_path")
def short_tmp_path() -> Path:
    """``tmp_path`` short enough to hold a daemon home with its terminal sockets."""

    from mobe.kernel import harden_private_path

    root = Path(tempfile.mkdtemp(prefix="mobe-hc-", dir=mobe_test_tmp_root())).resolve()
    harden_private_path(root, mode=0o700)
    return root
