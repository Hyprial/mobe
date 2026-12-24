"""T3 D5: Codex boot products are admitted without a quarantine step.

Codex writes a refreshable model catalog, app/tools caches, a remote-plugin
receipt and (on Linux) a fourth arg0 dispatch alias after every boot.  The
native-root inventory treated them as unprojected personality items, so the
next start was refused until an operator quarantined them.  They are now
allowlisted while the personality negative arms stay refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.codex import (
    CodexAgentHomeError,
    prepare_codex_runtime_roots,
)


def _roots(tmp_path: Path) -> tuple[Path, Path, Path]:
    projection = tmp_path / "projection"
    projection.mkdir(mode=0o700)
    config = projection / "config.toml"
    config.write_text('model = "target-model"\n', encoding="utf-8")
    config.chmod(0o600)
    native = tmp_path / "native"
    native.mkdir(mode=0o700)
    sessions = tmp_path / "sessions"
    sessions.mkdir(mode=0o700)
    return projection, native, sessions


def _codex_bin(tmp_path: Path) -> Path:
    binary = tmp_path / "codex"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary.resolve()


def _prepare(
    projection: Path, native: Path, sessions: Path, codex: Path
) -> None:
    prepare_codex_runtime_roots(
        projection_root=projection,
        native_root=native,
        session_root=sessions,
        codex_executable=codex,
    )


def test_boot_products_pass_on_the_second_prepare(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)  # first start
    # Codex boot products (shapes from the 2026-10-16 target reading).
    (native / "models_cache.json").write_text('{"models": []}', encoding="utf-8")
    (native / ".sqlite-maintenance.lock").touch()
    control = native / "app-server-control"
    control.mkdir()
    (control / "app-server-startup.lock").touch()
    macos_arg0 = native / "tmp" / "arg0-macos" / "codex-arg0AbC123"
    macos_arg0.mkdir(parents=True)
    (macos_arg0 / ".lock").touch()
    marker = native / 'tui-thread-reference-capabilities' / '01a249b2-5b73-76d2-a30c-c4e62fb87492'
    marker.parent.mkdir()
    marker.touch()
    linux_arg0 = native / 'tmp' / 'arg0-linux' / 'codex-arg0AbC123'
    linux_arg0.mkdir(parents=True)
    (linux_arg0 / '.lock').touch()
    (linux_arg0 / 'applypatch').symlink_to(codex)
    tools = native / "cache" / "codex_apps_tools"
    tools.mkdir(parents=True)
    (tools / "tools.json").write_text("{}", encoding="utf-8")
    plugins = native / "plugins" / "cache" / "openai-curated-remote"
    plugins.mkdir(parents=True)
    (plugins / ".codex-remote-plugin-install.json").write_text(
        "{}", encoding="utf-8"
    )
    arg0 = native / "tmp" / "arg0" / "codex-arg0AbC123"
    arg0.mkdir(parents=True)
    (arg0 / ".lock").write_text("", encoding="utf-8")
    for alias in (
        "apply_patch",
        "applypatch",
        "codex-execve-wrapper",
        "codex-linux-sandbox",
    ):
        (arg0 / alias).symlink_to(codex)
    # Judgement: boot-after-start passes with no quarantine.
    _prepare(projection, native, sessions, codex)


CODEX_0171_AFTER_ONE_TURN = (
    ".sandbox_migration",
    ".sqlite-maintenance.lock",
    "app-server-control/app-server-startup.lock",
    "goals_1.sqlite",
    "goals_1.sqlite-shm",
    "goals_1.sqlite-wal",
    "installation_id",
    "logs_2.sqlite",
    "logs_2.sqlite-shm",
    "logs_2.sqlite-wal",
    "memories_1.sqlite",
    "memories_1.sqlite-shm",
    "memories_1.sqlite-wal",
    "queue_1.sqlite",
    "queue_1.sqlite-shm",
    "queue_1.sqlite-wal",
    "session_index.jsonl.lock",
    "state_5.sqlite",
    "state_5.sqlite-shm",
    "state_5.sqlite-wal",
    "thread_history_1.sqlite",
    "thread_history_1.sqlite-shm",
    "thread_history_1.sqlite-wal",
    "thread-writer-locks/.coordination.lock",
    "thread-writer-locks/01a2594b-5477-7e11-bc38-7d0df185478a.lock",
)


def test_codex_0171_layout_after_one_turn_passes_the_relaunch_prepare(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    for relative in CODEX_0171_AFTER_ONE_TURN:
        item = native / relative
        item.parent.mkdir(parents=True, exist_ok=True)
        item.touch(mode=0o600)
    (native / "session_index.jsonl").write_text(
        '{"id":"01a2594b-5477-7e11-bc38-7d0df185478a","thread_name":"inbox batch",'
        '"updated_at":"2026-12-09T05:34:31.936780871Z"}\n',
        encoding="utf-8",
    )
    marker = native / "tui-thread-reference-capabilities" / "01a2594b-5477-7e11-bc38-7d0df185478a"
    marker.parent.mkdir()
    marker.touch()
    _prepare(projection, native, sessions, codex)


CODEX_0178_TURN_METADATA = (
    "turn_metadata_1.sqlite",
    "turn_metadata_1.sqlite-shm",
    "turn_metadata_1.sqlite-wal",
)


def test_codex_0178_turn_metadata_passes_the_relaunch_prepare(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    for relative in (*CODEX_0171_AFTER_ONE_TURN, *CODEX_0178_TURN_METADATA):
        item = native / relative
        item.parent.mkdir(parents=True, exist_ok=True)
        item.touch(mode=0o600)
    _prepare(projection, native, sessions, codex)


def test_codex_0178_macos_arg0_leftover_passes_the_relaunch_prepare(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    arg0 = native / "tmp" / "arg0-macos" / "codex-arg0XvTQXf"
    arg0.mkdir(parents=True)
    (arg0 / ".lock").touch()
    for alias in ("apply_patch", "applypatch"):
        (arg0 / alias).symlink_to(codex)
    _prepare(projection, native, sessions, codex)


@pytest.mark.parametrize(
    "relative",
    [
        "turn_metadata.sqlite",
        "turn_metadata_1.sqlite.bak",
        "turn_metadata_1.sqlite-journal",
        "turn_metadata_1.json",
        "archive/turn_metadata_1.sqlite",
        "turn_notes_1.sqlite",
        "tmp/arg0-macos/codex-arg0XvTQXf/HOST_PERSONALITY_BAIT.md",
        "tmp/arg0-macos/codex-arg0XvTQXf/apply_patch",
        "tmp/arg0-macos/codex-arg0XvTQXf/nested/.lock",
        "tmp/arg0-windows/codex-arg0XvTQXf/.lock",
    ],
)
def test_codex_0178_allowlist_is_exact(tmp_path: Path, relative: str) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    candidate = native / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.touch()
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


def test_turn_metadata_directory_is_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    (native / "turn_metadata_1.sqlite").mkdir()
    with pytest.raises(CodexAgentHomeError, match="is not a regular file"):
        _prepare(projection, native, sessions, codex)


@pytest.mark.parametrize(
    ("relative", "foreign"),
    [
        ("tmp/arg0-macos/codex-arg0XvTQXf/applypatch", True),
        ("tmp/arg0-macos/codex-arg0XvTQXf/not-an-alias", False),
        ("tmp/arg0-macos/codex-arg0XvTQX/applypatch", False),
        ("tmp/arg0-macos/codex-arg0XvTQXfg/applypatch", False),
        ("tmp/arg0-macos/other-XvTQXf/applypatch", False),
        ("tmp/arg0-windows/codex-arg0XvTQXf/applypatch", False),
        ("turn_metadata_1.sqlite", False),
    ],
)
def test_unverified_macos_arg0_links_are_refused(
    tmp_path: Path, relative: str, foreign: bool
) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    target = codex
    if foreign:
        target = tmp_path / "evil"
        target.write_text("#!/bin/sh\n", encoding="utf-8")
        target.chmod(0o755)
    link = native / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    with pytest.raises(CodexAgentHomeError, match="unauthorized"):
        _prepare(projection, native, sessions, codex)


def test_codex_0144_personality_marker_passes_the_relaunch_prepare(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    marker = native / ".personality_migration"
    marker.write_text("v1\n", encoding="utf-8")
    _prepare(projection, native, sessions, codex)
    assert marker.read_text(encoding="utf-8") == "v1\n"


@pytest.mark.parametrize(
    "relative",
    [
        ".personality_migration.bak",
        ".personality_migration_v2",
        "personality_migration",
        "nested/.personality_migration",
        ".personality_migration/HOST_PERSONALITY_BAIT.md",
    ],
)
def test_personality_marker_allowlist_is_exact(tmp_path: Path, relative: str) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    candidate = native / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.touch()
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


def test_personality_marker_link_is_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    outside = tmp_path / "outside"
    outside.write_text("v1\n", encoding="utf-8")
    (native / ".personality_migration").symlink_to(outside)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        _prepare(projection, native, sessions, codex)


@pytest.mark.parametrize(
    "relative",
    ["session_index.jsonl.bak", "session_index.json", "archive/session_index.jsonl"],
)
def test_session_index_allowlist_is_exact(tmp_path: Path, relative: str) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    candidate = native / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.touch()
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


@pytest.mark.parametrize(('body', 'admitted'), [
    (b'[tui]\nscreen_reader_detection_done = true\n', True),
    (b'[tui]\nscreen_reader_detection_done = false\n', False),
    (b'[tui]\nscreen_reader_detection_done = true\nother = true\n', False),
    (b'approval_policy = "never"\n[tui]\nscreen_reader_detection_done = true\n', False),
])
def test_only_exact_native_screen_reader_boot_preference_is_admitted(tmp_path, body, admitted):
    projection, native, sessions = _roots(tmp_path)
    (projection / 'config.toml').unlink()
    codex = _codex_bin(tmp_path)
    config = native / 'config.toml'
    config.write_bytes(body)
    config.chmod(0o600)
    if admitted:
        _prepare(projection, native, sessions, codex)
    else:
        with pytest.raises(CodexAgentHomeError, match='unprojected personality'):
            _prepare(projection, native, sessions, codex)


def test_personality_drift_is_still_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    (native / "HOST_PERSONALITY_BAIT.md").write_text(
        "must not load\n", encoding="utf-8"
    )
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


def test_personality_bait_inside_arg0_is_still_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    arg0 = native / "tmp" / "arg0" / "codex-arg0AbC123"
    arg0.mkdir(parents=True)
    (arg0 / ".lock").write_text("", encoding="utf-8")
    # The arg0 directory is not a blanket allowlist: it admits only the four
    # dispatch aliases and the .lock file, so a regular item there is still an
    # unprojected personality item.
    (arg0 / "HOST_PERSONALITY_BAIT.md").write_text(
        "must not load\n", encoding="utf-8"
    )
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


def test_foreign_arg0_alias_is_still_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    arg0 = native / "tmp" / "arg0" / "codex-arg0AbC123"
    arg0.mkdir(parents=True)
    (arg0 / ".lock").write_text("", encoding="utf-8")
    foreign = tmp_path / "evil"
    foreign.write_text("#!/bin/sh\n", encoding="utf-8")
    foreign.chmod(0o755)
    (arg0 / "applypatch").symlink_to(foreign)
    with pytest.raises(CodexAgentHomeError, match="unauthorized"):
        _prepare(projection, native, sessions, codex)


@pytest.mark.parametrize(
    "relative",
    [
        "app-server-control/unapproved.lock",
        "tmp/arg0-macos/unapproved.lock",
        "tmp/arg0-macos/nested/unapproved.lock",
        "tmp/arg0-macos/codex-arg0AbC12/.lock",
    ],
)
def test_runtime_lock_allowlist_is_exact(tmp_path: Path, relative: str) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    candidate = native / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.touch()
    with pytest.raises(CodexAgentHomeError, match="unprojected personality"):
        _prepare(projection, native, sessions, codex)


def test_maintenance_lock_symlink_is_refused(tmp_path: Path) -> None:
    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    foreign = tmp_path / "foreign-lock"
    foreign.touch()
    (native / ".sqlite-maintenance.lock").symlink_to(foreign)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        _prepare(projection, native, sessions, codex)


def test_reparse_sessions_link_is_admitted_and_rogue_junction_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import stat
    from types import SimpleNamespace
    from mobe.core.edge.adapters.harness.codex import native_env

    projection, native, sessions = _roots(tmp_path)
    codex = _codex_bin(tmp_path)
    _prepare(projection, native, sessions, codex)
    (sessions / "2026" / "11" / "rollout.jsonl").parent.mkdir(parents=True)
    (sessions / "2026" / "11" / "rollout.jsonl").write_text("{}\n", encoding="utf-8")

    sessions_entry = native / "sessions"
    rogue = native / "rogue-junction"
    rogue.mkdir()
    real_scandir = native_env.os.scandir

    class _EntryProxy:
        def __init__(self, inner) -> None:
            self._inner = inner
            self.path = inner.path
            self.name = inner.name

        def stat(self, *, follow_symlinks: bool = True):
            meta = self._inner.stat(follow_symlinks=follow_symlinks)
            if not follow_symlinks and Path(self.path) in {sessions_entry, rogue}:
                return SimpleNamespace(
                    st_mode=stat.S_IFDIR | 0o700,
                    st_file_attributes=0x400,
                )
            return meta

    class _ScandirProxy:
        def __init__(self, inner) -> None:
            self._inner = inner

        def __enter__(self):
            return (_EntryProxy(item) for item in self._inner.__enter__())

        def __exit__(self, exc_type, exc, tb):
            return self._inner.__exit__(exc_type, exc, tb)

        def __iter__(self):
            return (_EntryProxy(item) for item in self._inner)

        def close(self) -> None:
            self._inner.close()

    def fake_scandir(directory):
        if isinstance(directory, (str, native_env.os.PathLike)) and Path(directory) == native:
            return _ScandirProxy(real_scandir(directory))
        return real_scandir(directory)

    monkeypatch.setattr(native_env.os, "scandir", fake_scandir)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        _prepare(projection, native, sessions, codex)
    rogue.rmdir()
    _prepare(projection, native, sessions, codex)
    monkeypatch.undo()
