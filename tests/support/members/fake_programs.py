"""Stand-in ``claude`` and ``codex`` programs on PATH, for rigs that start members with a stand-in launcher.

The daemon refuses a member whose program a real look at PATH does not find.  A file whose cases start such members
asks for ``fake_programs``; the programs are not meant to run, and exit 97 if something does run them.  Not for the
root conftest: the cases about a missing program need a PATH without them.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture
def fake_programs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path_factory.mktemp("programs")
    windows = os.name == "nt"
    for name in ("claude", "codex"):
        program = folder / (f"{name}.cmd" if windows else name)
        program.write_text("@exit /b 97\n" if windows else "#!/bin/sh\nexit 97\n")
        program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ.get('PATH', '')}")
    return folder
