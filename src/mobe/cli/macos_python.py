"""Make the Python of a macOS app install usable before anything else loads (#2502).

The signed app contains a Python with our Team ID and the hardened runtime.
macOS lets such a process load only libraries that we signed.  ``install.sh``
copies that Python to ``<uv python dir>/mobe-runtime``.  Up to 0.5.6.3 the copy
kept its signature, and an update keeps the interpreter, so the first update
brought an engine and dependencies that this Python cannot load.

``install.sh`` now signs the copy again on this Mac.  This module does the same
for a Mac that was installed earlier.  It runs when ``mobe.cli`` is imported and
uses the standard library only, because every other library may be refused.  The
app bundle is never changed, and an install that has another Python is left alone.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

_RUNTIME_DIRECTORY = "mobe-runtime"
_ATTEMPTED = "MOBE_PYTHON_SIGNED_AGAIN"
_CS_OPS_STATUS = 0
_CS_REQUIRE_LV = 0x00002000
_CS_RUNTIME = 0x00010000
_RECOVERY = "curl -fsSL https://dl.hyprial.com/install.sh | sh"


def ensure_loadable_libraries() -> None:
    """Sign the installed Python again and restart this command, if it is needed.

    ``exec`` keeps the process id, the arguments and the open files, so a service
    manager sees one process.  The mark in the environment stops a second attempt
    and is removed before mobe starts any child.  Only the macOS installer makes a
    ``mobe-runtime`` directory, so every other platform stops at the path check.
    """

    attempted = os.environ.pop(_ATTEMPTED, None) is not None
    executable = Path(sys.executable).resolve()
    if len(executable.parents) < 3 or executable.parents[2].name != _RUNTIME_DIRECTORY:
        return
    if not _accepts_only_our_libraries():
        return

    import subprocess

    try:
        if attempted:
            raise OSError("macOS still restricts it after signing")
        _sign_again(executable)
        os.environ[_ATTEMPTED] = "1"
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
    except (OSError, subprocess.SubprocessError) as error:
        os.environ.pop(_ATTEMPTED, None)
        sys.stderr.write(
            f"mobe: cannot prepare the Python of this installation: {error}\n"
            f"To repair it, run: {_RECOVERY}\n"
            "Your mobe data is kept.\n"
        )
        raise SystemExit(1) from error


def _accepts_only_our_libraries() -> bool:
    """Ask the kernel about this process, not the file, which may be repaired already."""

    import ctypes

    status = ctypes.c_uint32()
    csops = getattr(ctypes.CDLL(None, use_errno=True), "csops", None)
    if csops is None or csops(os.getpid(), _CS_OPS_STATUS, ctypes.byref(status), ctypes.sizeof(status)):
        return False
    return bool(status.value & (_CS_RUNTIME | _CS_REQUIRE_LV))


def _sign_again(executable: Path) -> None:
    """Replace the file in one step; a running mobe keeps the file it opened.

    The arguments are those of ``install.sh``.  They give the same bytes every
    time, so two commands at once do no harm and a later install recognises them.
    """

    import shutil
    import subprocess
    import tempfile

    codesign = shutil.which("codesign", path=os.defpath)
    if codesign is None:
        raise OSError("codesign is missing")
    with tempfile.TemporaryDirectory(prefix=".sign.", dir=executable.parents[2]) as raw:
        copy = Path(raw) / executable.name
        shutil.copy2(executable, copy)
        signed = subprocess.run(
            [codesign, "--force", "--identifier", "python3.12", "--sign", "-", str(copy)],
            capture_output=True, text=True, check=False, timeout=60,
        )
        if signed.returncode:
            raise OSError((signed.stderr.strip().splitlines() or ["codesign failed"])[-1])
        os.replace(copy, executable)
