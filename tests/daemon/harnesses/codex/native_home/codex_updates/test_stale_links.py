"""#2903: files left by an earlier Codex must not keep a stopped Agent from starting."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError, prepare_codex_runtime_roots

ALIASES = ("apply_patch", "applypatch", "codex-execve-wrapper", "codex-linux-sandbox")
BATCH_FILES = ("apply_patch.bat", "applypatch.bat")
RUN = "codex-arg0AbC123"


class _Home:
    def __init__(self, root: Path) -> None:
        self.roots = [root / name for name in ("projection", "native", "sessions")]
        for path in self.roots:
            path.mkdir(mode=0o700)
        self.native = self.roots[1]
        self.program = root / "releases" / "1.0" / "codex"
        self.program.parent.mkdir(parents=True)
        self.program.write_text("a program mobe does not start\n", encoding="utf-8")

    def start(self) -> None:
        projection, native, sessions = self.roots
        prepare_codex_runtime_roots(
            projection_root=projection, native_root=native, session_root=sessions,
        )

    def folder(self, root: str) -> Path:
        folder = self.native / "tmp" / root / RUN
        folder.mkdir(parents=True)
        (folder / ".lock").touch()
        return folder


@pytest.fixture
def home(tmp_path: Path) -> _Home:
    made = _Home(tmp_path)
    made.start()
    return made


@pytest.mark.parametrize("root", ["arg0", "arg0-linux", "arg0-macos"])
@pytest.mark.parametrize("program", ["another program", "deleted"])
def test_an_agent_starts_again_after_its_codex_changed(home: _Home, root: str, program: str) -> None:
    """Another program is an old version or the one behind a wrapper."""

    links = [home.folder(root) / ALIASES[0]]
    links += [links[0].parent / name for name in ALIASES[1:]]
    for link in links:
        link.symlink_to(home.program)
    body = home.program.read_bytes()
    if program == "deleted":
        home.program.unlink()
    home.start()
    assert all(link.is_symlink() for link in links)
    assert program == "deleted" or home.program.read_bytes() == body


@pytest.mark.parametrize("root", ["arg0", "arg0-windows"])
def test_an_agent_starts_again_with_the_windows_files(home: _Home, root: str) -> None:
    folder = home.folder(root)
    for name in BATCH_FILES:
        (folder / name).write_text("@echo off\n", encoding="utf-8")
    home.start()
    assert all((folder / name).is_file() for name in BATCH_FILES)


@pytest.mark.parametrize(
    "relative",
    [
        f"tmp/arg0-windows/{RUN}/other.bat",
        f"tmp/arg0-windows/{RUN}/apply_patch",
        f"tmp/arg0-windows/{RUN}/nested/apply_patch.bat",
        "tmp/arg0-windows/other-AbC123/apply_patch.bat",
        f"tmp/arg0-linux/{RUN}/apply_patch.bat",
        "tmp/apply_patch.bat",
    ],
)
def test_other_files_are_still_refused(home: _Home, relative: str) -> None:
    path = home.native / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("@echo off\n", encoding="utf-8")
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        home.start()


@pytest.mark.parametrize(
    "relative",
    [
        f"tmp/arg0-linux/{RUN}/not-an-alias",
        f"tmp/arg0-linux/{RUN}/.lock",
        f"tmp/arg0-linux/{RUN}/nested/apply_patch",
        "tmp/arg0-linux/other-AbC123/apply_patch",
        f"tmp/arg0-other/{RUN}/apply_patch",
        f"tmp/arg0-windows/{RUN}/apply_patch",
        f"tmp/arg0-windows/{RUN}/apply_patch.bat",
        "tmp/apply_patch",
        "apply_patch",
    ],
)
def test_other_links_are_still_refused(home: _Home, relative: str) -> None:
    link = home.native / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(home.program)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        home.start()


@pytest.mark.parametrize("linked", ["tmp", "tmp/arg0-linux", f"tmp/arg0-linux/{RUN}"])
def test_a_linked_parent_is_refused(home: _Home, tmp_path: Path, linked: str) -> None:
    (home.folder("arg0-linux") / "apply_patch").symlink_to(home.program)
    parent = home.native / linked
    parent.rename(tmp_path / "outside")
    parent.symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        home.start()
