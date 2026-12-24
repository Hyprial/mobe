"""What cannot travel is named before the stop, and again after it (#2673)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport.source import TeleportRunError

from .support import tree, write


def _plant(move, kind, monkeypatch):
    folder = move.folder("claude", "group/work")
    projects = folder / "claude/projects/-w"
    projects.mkdir(mode=0o700, parents=True, exist_ok=True)
    if kind == "file-link":
        path = projects / "linked.jsonl"
        path.symlink_to(move.source / "workspace/notes.txt")
    elif kind == "folder-link":
        path = folder / "elsewhere"
        path.symlink_to(move.source / "workspace", target_is_directory=True)
    elif kind == "binary":
        path = write(projects / "tool-result", b"\x7fELF rest")
    elif kind == "dropped-name":
        path = write(projects / "providers.json", b"{}")
    else:
        path = write(projects / "unreadable.jsonl", b"x")
        original = Path.open

        def deny(self, *args, **kwargs):
            if self == path:
                raise PermissionError(str(path))
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny)
    return path


KINDS = ("file-link", "folder-link", "binary", "dropped-name", "unreadable")


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_refused_before_anything_is_asked_or_stopped(new_move, monkeypatch, kind, dry_run):
    move = new_move()
    move.fill("claude", "group/work")
    path = _plant(move, kind, monkeypatch)
    before = {item: item.lstat().st_mtime_ns for item in move.source.rglob("*")}
    with pytest.raises(TeleportRunError) as caught:
        move.run(dry_run=dry_run)
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert str(path) in caught.value.message
    assert (move.calls, move.queries) == ([], [])
    assert {item: item.lstat().st_mtime_ns for item in move.source.rglob("*")} == before


@pytest.mark.parametrize("kind", KINDS)
def test_refused_after_the_stop_puts_the_agent_back(new_move, monkeypatch, kind):
    move = new_move()
    move.fill("claude", "group/work")
    before = tree(move.source)
    planted = []
    move.on_stop = lambda: planted.append(_plant(move, kind, monkeypatch))
    with pytest.raises(TeleportRunError) as caught:
        move.run()
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert str(planted[0]) in caught.value.message
    assert move.kinds() == [LifecycleKind.DEACTIVATE, LifecycleKind.CREATE]
    assert move.queries == ["prepare", "abort"]
    assert all((move.source / name).read_bytes() == data for name, data in before.items())
    move.assert_nothing_landed()


def test_message_names_five_files_and_counts_the_rest(new_move):
    move = new_move()
    move.fill("claude", "group/work")
    folder = move.folder("claude", "group/work")
    for index in range(7):
        (folder / f"link-{index}").symlink_to(move.source)
    with pytest.raises(TeleportRunError) as caught:
        move.run(dry_run=True)
    message = caught.value.message
    assert "link-4" in message and "link-5" not in message and "and 2 more" in message


def test_links_and_programs_the_harness_makes_do_not_refuse(new_move):
    move = new_move("codex")
    files = move.fill("codex", "group/work")
    folder = move.folder("codex", "group/work")
    for name in ("tmp/arg0/codex-arg0abc/apply_patch", ".tmp/plugins/link", "plugins/a/link",
                 "claude/plugins/m/link", "claude/debug/latest"):
        (folder / name).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder / name).symlink_to(move.source)
    write(folder / "bin/tool", b"\x7fELF program")
    write(folder / "sessions/.DS_Store", b"finder")
    write(folder / "state_5.sqlite", b"database")
    write(folder / "state_5.sqlite-wal", b"unfinished")
    assert move.run()["ok"] is True
    landed = tree(move.landed_folder("codex", "group/work"))
    assert landed == files | {"state_5.sqlite": b"database", "state_5.sqlite-wal": b"unfinished"}


def test_dry_run_changes_nothing(new_move):
    move = new_move()
    move.fill("claude", "group/work")
    before = tree(move.source)
    assert move.run(dry_run=True)["dryRun"] is True
    assert (move.calls, move.queries) == ([], ["prepare"])
    move.assert_source_kept(before)
    move.assert_nothing_landed()
