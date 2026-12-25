"""Say that the installed Codex is too old for a terminal Agent; never refuse it.

Decision record (#2930, 2026-12-25)
- Measured with real programs on Linux: 0.158.0 does not start in a terminal, 0.159.0 to 0.163.0 work but report a
  wrong or incomplete state, and 0.164.0 is the first version whose state and reason are right.
- ``OLDEST_CODEX_VERSION`` is the only place with that number. The CLI prints the sentence below, and the GUI reads the
  versions and the command out of it, so change its form together with ``codex-version.ts``.
- The program is asked before the start, because a version that does not start answers nothing later. No answer, a
  slow one or an unknown form gives no sentence, and the start goes on as before.
- An npm install starts the real program as a child, so a slow answer ends the whole group. So does a long one: the
  answer goes to a file whose size is watched, and no memory of the daemon is filled.
- A preview such as 0.164.0-rc.1 comes before 0.164.0 and counts as older.
- Codex writes helper links into its home whenever it runs, so the question uses an empty temporary home.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time

from mobe.kernel import hidden_subprocess_kwargs, spawn_kwargs, terminate_process_tree

OLDEST_CODEX_VERSION = "0.164.0"
OLD_CODEX_TEXT = (
    "Codex {found} is too old for a terminal Agent: it may not start, or its state may be shown wrong. "
    "Update to Codex {oldest} or newer the way you installed it, for example: npm install -g @openai/codex@latest"
)

_ANSWER_SECONDS = 3
_STOP_SECONDS = 1
_KILL_SECONDS = 0.5
_ANSWER_BYTES = 200
_ANSWER = re.compile(r"codex(?:-cli)? ((\d{1,5})\.(\d{1,5})\.(\d{1,5})(-[\w.-]+)?)(?:\+\S+)?\s*")


def _answer(command: tuple[str, ...]) -> str:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            (*command, "--version"), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
            env={**os.environ, "CODEX_HOME": home}, **{**spawn_kwargs(), **hidden_subprocess_kwargs()},
        )
        until = time.monotonic() + _ANSWER_SECONDS
        while process.poll() is None:
            if time.monotonic() > until or os.fstat(output.fileno()).st_size > _ANSWER_BYTES:
                terminate_process_tree(process, process.pid, stop_timeout=_STOP_SECONDS, kill_timeout=_KILL_SECONDS)
                process.wait(timeout=_KILL_SECONDS)
                return ""
            time.sleep(0.02)
        output.seek(0)
        return output.read(_ANSWER_BYTES).decode("utf-8", "replace") if process.returncode == 0 else ""


def old_codex_notice(command: tuple[str, ...]) -> str | None:
    """The sentence for a Codex older than ``OLDEST_CODEX_VERSION``, or ``None``."""
    try:
        found = _ANSWER.fullmatch(_answer(command))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if found is None:
        return None
    version, *numbers, preview = found.groups()
    installed = tuple(map(int, numbers))
    oldest = tuple(map(int, OLDEST_CODEX_VERSION.split(".")))
    if installed > oldest or (installed == oldest and preview is None):
        return None
    return OLD_CODEX_TEXT.format(found=version, oldest=OLDEST_CODEX_VERSION)
