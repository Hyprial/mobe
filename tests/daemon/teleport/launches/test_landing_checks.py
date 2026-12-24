"""The source is deleted only after every file was checked and confirmed (#2673)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport.source import TeleportRunError

from .support import HARNESSES, OTHER, tree, write


def _damage(kind, home):
    (path,) = [item for item in (home / "model-launch").rglob(f"*{OTHER}.jsonl")
               if "archived" not in str(item) and "elsewhere" not in str(item)]
    if kind == "missing":
        path.unlink()
    elif kind == "changed":
        data = path.read_bytes()
        path.write_bytes(data[:-2] + b"X\n")
    elif kind == "shorter":
        path.write_bytes(path.read_bytes()[:-1])
    elif kind == "extra":
        write(path.with_name("extra.jsonl"), b"extra\n")


@pytest.mark.parametrize("kind", ["missing", "changed", "shorter", "extra"])
@pytest.mark.parametrize("harness", HARNESSES)
def test_a_damaged_landing_is_undone_and_the_source_put_back(new_move, harness, kind):
    move = new_move(harness)
    move.fill(harness, "group/work")
    before = tree(move.source)
    move.landing.before_placing = lambda home: _damage(kind, home)
    with pytest.raises(TeleportRunError) as caught:
        move.run()
    assert caught.value.code == "TELEPORT_LANDING_FAILED"
    assert move.kinds() == [LifecycleKind.DEACTIVATE, LifecycleKind.CREATE]
    move.assert_source_kept(before)
    move.assert_nothing_landed()


def test_an_existing_folder_is_never_overwritten(new_move):
    move = new_move()
    move.fill("claude", "group/work")
    before = tree(move.source)
    move.landing.before_placing = lambda home: write(
        move.landed_folder("claude", "group/work") / "claude/settings.json", b"taken"
    )
    with pytest.raises(TeleportRunError) as caught:
        move.run()
    assert caught.value.code == "TELEPORT_LANDING_FAILED"
    move.assert_source_kept(before)
    move.assert_nothing_landed()


@pytest.mark.parametrize("step", ["chunk", "persist"])
def test_a_failure_half_way_keeps_the_source_and_restarts_it(new_move, monkeypatch, step):
    move = new_move()
    move.fill("claude", "group/work")
    before = tree(move.source)
    if step == "chunk":
        move.silent.add("chunk")
    else:
        def fail(*_):
            raise OSError("disk full")

        monkeypatch.setattr(move.landing, "persist", fail)
    with pytest.raises(TeleportRunError):
        move.run()
    assert move.kinds() == [LifecycleKind.DEACTIVATE, LifecycleKind.CREATE]
    move.assert_source_kept(before)
    move.assert_nothing_landed()


@pytest.mark.parametrize("answer", ["lost", "other-operation", "other-session"])
def test_without_a_confirmation_for_this_move_nothing_is_deleted(new_move, answer):
    move = new_move()
    move.fill("claude", "group/work")
    before = tree(move.source)
    if answer == "lost":
        move.silent.add("receive")
    else:
        change = {"other-operation": {"operation_id": "op-2"}, "other-session": {"session_ref": OTHER}}[answer]
        move.link.change_reply = lambda reply: replace(reply, **change)
    with pytest.raises(TeleportRunError) as caught:
        move.run()
    assert caught.value.code == "TELEPORT_UNRESOLVED"
    assert move.kinds() == [LifecycleKind.DEACTIVATE]
    move.assert_source_kept(before)
