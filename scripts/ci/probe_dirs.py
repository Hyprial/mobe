"""Temporary probe directories that self-tests create directly under ``tests/``.

Decision (2026-12-22, KP-487): three self-tests write a probe directory directly
under ``tests/`` and delete it when they finish, because the probe must load the
real root ``conftest.py``: ``test_windows_suite_harness.py``
(``windows-suite-probe-``), ``test_fd_hygiene_collection.py``
(``fd-guard-probe-``) and ``test_daemon_application_test_cleanup.py``
(``appclose-probe-``).  A scan of the repository that runs in another pytest
worker at the same time can list a probe file and then fail to read it.  Every
scan that can reach ``tests/`` while the suite runs leaves these directories out
through this module: ``is_probe_path`` for a list of repository paths, such as
``git ls-files --others``, and ``files_under`` for a walk, which drops a probe
directory before it descends, so no file in it is listed.  Only a directory
directly under ``tests/`` counts; the same name deeper in the tree is scanned as
usual.  A new self-test that writes under ``tests/`` adds its prefix here.
"""

from __future__ import annotations

import os
from pathlib import Path

PROBE_DIR_PREFIXES = ("windows-suite-probe-", "fd-guard-probe-", "appclose-probe-")


def is_probe_path(relative: str) -> bool:
    """Whether the repository path ``relative`` lies inside a probe directory directly under ``tests/``."""

    parts = relative.replace("\\", "/").split("/")
    return len(parts) >= 3 and _is_probe_dir(parts[:2])


def _is_probe_dir(parts: list[str] | tuple[str, ...]) -> bool:
    return len(parts) == 2 and parts[0] == "tests" and parts[1].startswith(PROBE_DIR_PREFIXES)


def files_under(directory: Path, root: Path) -> list[Path]:
    """Every file under ``directory``, sorted, without entering a probe directory of the repository at ``root``."""

    found: list[Path] = []
    for current, names, files in os.walk(directory):
        here = Path(current)
        names[:] = [name for name in names if not _is_probe_dir((here / name).relative_to(root).parts)]
        found.extend(here / name for name in files)
    return sorted(found)
