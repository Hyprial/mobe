"""Say that the installed Codex is too old for a terminal Agent; never refuse it.

Decision record (#2930, 2026-12-25)
- Measured with real programs on Linux: 0.158.0 does not start in a terminal, 0.159.0 to 0.163.0 work but report a
  wrong or incomplete state, and 0.164.0 is the first version whose state and reason are right.
- ``OLDEST_CODEX_VERSION`` is the only place with that number. The CLI prints the sentence below, and the GUI reads the
  versions and the command out of it, so change its form together with ``codex-version.ts``.
- The program is asked before the start, because a version that does not start answers nothing later. No answer, a
  slow one or an unknown form gives no sentence, and the start goes on as before.
- Codex writes helper links into its home whenever it runs, so the question uses an empty temporary home.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile

from mobe.kernel import hidden_subprocess_kwargs

OLDEST_CODEX_VERSION = "0.164.0"
OLD_CODEX_TEXT = (
    "Codex {found} is too old for a terminal Agent: it may not start, or its state may be shown wrong. "
    "Update to Codex {oldest} or newer the way you installed it, for example: npm install -g @openai/codex@latest"
)

_ANSWER_SECONDS = 4
_ANSWER = re.compile(r"codex(?:-cli)? (\d{1,5}\.\d{1,5}\.\d{1,5})(?:[-+]\S+)?\s*")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def old_codex_notice(command: tuple[str, ...]) -> str | None:
    """The sentence for a Codex older than ``OLDEST_CODEX_VERSION``, or ``None``."""
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            answer = subprocess.run(
                (*command, "--version"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=_ANSWER_SECONDS, check=True, env={**os.environ, "CODEX_HOME": home}, **hidden_subprocess_kwargs(),
            ).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = _ANSWER.fullmatch(answer[:200].decode("utf-8", "replace"))
    if found is None or _numbers(found[1]) >= _numbers(OLDEST_CODEX_VERSION):
        return None
    return OLD_CODEX_TEXT.format(found=found[1], oldest=OLDEST_CODEX_VERSION)
