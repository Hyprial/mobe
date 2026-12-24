"""Real launches and resume checks of a member whose harness data an older version stored (#2673)."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.resume_support import _ResumeSupportMixin
from mobe.core.app.application.model_binding import admission
from mobe.core.app.application.model_binding.admission import pin
from mobe.core.edge.adapters.harness.agent_sdk.missing_session import transcript_is_absent
from mobe.core.edge.adapters.harness.codex.launch.gateway import gateway_home
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import DaemonRequestError, process_birth_identity
from tests.daemon.application.actors.model_configuration.test_coordinator import setup as setup
from tests.daemon.application.actors.model_configuration.test_gateway_migration import case as case

from .test_directory import old_folder

CODEX = "sessions/2026/12/24/rollout-2026-12-24-{}.jsonl"


def write(root, relative, text="{}\n"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text)
    return path


@pytest.fixture
def saved(case):
    app, agent, _, registry, *_, first, _ = case
    row = replace(first, session_ref="talk")
    app.desired_state.upsert_harness(row)
    home = Path(registry.home_receipt(agent.actor).path)
    old = old_folder(row, home)
    write(old, CODEX.format("talk"))
    for folder in (old, old.parent):
        folder.chmod(0o700)
    return row, home, old


def remember(path, rollout):
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT)")
        database.execute("INSERT INTO threads VALUES ('talk', ?)", (str(rollout),))


def check(app, spec):
    _ResumeSupportMixin._require_resumable_session(app, spec, spec.session_ref)


def test_a_start_continues_the_saved_conversation_from_the_new_folder(case, saved):
    app, *_, launch = case
    row, home, old = saved
    write(old, "config.toml", 'model = "stale"\n')
    remember(old / "state_5.sqlite", old / CODEX.format("talk"))
    check(app, row)
    prepared = launch(row)
    assert old.is_dir() and not (home / "harness").exists()
    root = gateway_home(row, prepared)
    assert root == binding_directory(row, home) and root.is_relative_to(home / "harness")
    assert not old.exists()
    assert (root / CODEX.format("talk")).read_text() == "{}\n"
    assert "stale" not in (root / "config.toml").read_text()
    with closing(sqlite3.connect(root / "state_5.sqlite")) as database:
        assert database.execute("SELECT rollout_path FROM threads").fetchall() == [(str(root / CODEX.format("talk")),)]
    check(app, row)


def test_the_folder_stays_while_a_worker_of_an_earlier_daemon_may_still_run(case, saved, monkeypatch):
    app, *_, launch = case
    row, home, old = saved
    left = {"harnessId": f"codex:{row.member}", "pid": os.getpid(), "marker": process_birth_identity(os.getpid())}
    rows = []
    app._harnesses = SimpleNamespace(orphan_status=lambda: tuple(rows))
    ended = subprocess.Popen([sys.executable, "-c", "input()"], start_new_session=True, stdin=subprocess.PIPE)
    another = process_birth_identity(ended.pid)
    ended.communicate(b"\n")
    database = old / "state_5.sqlite"
    remember(database, home / "elsewhere" / CODEX.format("talk"))
    before = database.read_bytes()
    for unsure in (left, {**left, "marker": None}, {**left, "marker": "opaque"}, {**left, "pid": None}):
        rows[:] = [unsure]
        assert gateway_home(row, launch(row)) == old, unsure
        assert (old / CODEX.format("talk")).is_file() and not (home / "harness").exists()
        assert database.read_bytes() == before
    with monkeypatch.context() as patch:
        patch.setattr(admission, "process_birth_identity", lambda _pid: None)
        rows[:] = [left]
        assert launch(row).model_execution.keep_folder
    for gone in ({**left, "harnessId": "codex:another"}, {**left, "marker": another}, {**left, "pid": ended.pid}):
        rows[:] = [gone]
        assert not launch(row).model_execution.keep_folder, gone
    assert gateway_home(row, launch(row)).is_relative_to(home / "harness") and not old.exists()


def test_a_conversation_left_in_the_old_folder_continues_there_when_both_have_content(case, saved):
    app, *_, launch = case
    row, home, old = saved
    old.rename(old.with_name("aside"))
    new = gateway_home(row, launch(row))
    write(new, CODEX.format("in-the-new-one"))
    old.with_name("aside").rename(old)
    check(app, row)
    prepared = launch(row)
    assert prepared.model_execution.keep_folder and gateway_home(row, prepared) == old
    assert (new / CODEX.format("in-the-new-one")).is_file()
    write(new, CODEX.format("talk"))
    assert gateway_home(row, launch(row)) == new
    for root in (new, old):
        (root / CODEX.format("talk")).unlink()
    with pytest.raises(DaemonRequestError) as missing:
        check(app, row)
    assert missing.value.code == "RESUME_SESSION_NOT_FOUND"


def test_a_model_change_is_still_refused_and_moves_nothing(case, saved):
    app, _, _, _, runtime, selection, _, launch = case
    row, home, old = saved
    runtime.configure_selection("change", 1, runtime.cell.read()[0].revision, selection | {"model": "group/other"})
    changed = pin(app, replace(row, model=None, model_binding=None))
    for attempt in (lambda: check(app, changed), lambda: launch(changed)):
        with pytest.raises(DaemonRequestError) as refused:
            attempt()
        assert refused.value.code == "MODEL_RESUME_MISMATCH"
    assert old.is_dir() and not (home / "harness").exists()


@pytest.mark.parametrize("harness", ["codex", "claude", "pi"])
def test_a_missing_conversation_is_reported_although_the_folder_holds_others(case, harness):
    app, agent, _, registry, runtime, selection, *_ = case
    if harness != "codex":
        runtime.configure_selection("harness", 1, runtime.cell.read()[0].revision, selection | {"harness": harness})
    row = pin(app, replace(case[6], harness=harness, model=None, model_binding=None, session_ref=None))
    row = replace(row, session_ref="talk")
    app.desired_state.upsert_harness(row)
    root = binding_directory(row, registry.home_receipt(agent.actor).path)
    from mobe.core.engine.transfer.archive.session_files import claude_session_target_in_session_root

    def conversation(name):
        if harness == "claude":
            return claude_session_target_in_session_root(root / "claude/projects", row.cwd, name)
        return root / (CODEX.format(name) if harness == "codex" else f"sessions/2026-12-24_{name}.jsonl")

    write(root, conversation("earlier").relative_to(root))
    with pytest.raises(DaemonRequestError) as missing:
        check(app, row)
    assert missing.value.code == "RESUME_SESSION_NOT_FOUND"
    write(root, conversation("talk").relative_to(root), '{"type":"session","id":"talk"}\n')
    check(app, row)


def test_claude_opens_no_new_conversation_while_an_old_folder_holds_this_one(tmp_path):
    config = tmp_path / "harness/member/claude/claude"
    write(config, "projects/-work/earlier.jsonl")
    environment = {"CLAUDE_CONFIG_DIR": str(config), "MOBE_AGENT_DIR": str(tmp_path)}
    assert transcript_is_absent(environment, "talk")
    write(tmp_path, "model-launch/older/claude/projects/-work/talk.jsonl")
    assert not transcript_is_absent(environment, "talk")
    assert transcript_is_absent(environment, "never-spoken")
