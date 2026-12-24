"""Real launches and resume checks of a member whose harness data an older version stored (#2673)."""

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.actors.resume_support import _ResumeSupportMixin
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


def check(app, spec):
    _ResumeSupportMixin._require_resumable_session(app, spec, spec.session_ref)


def test_a_start_continues_the_saved_conversation_from_the_new_folder(case, saved):
    app, *_, launch = case
    row, home, old = saved
    write(old, "config.toml", 'model = "stale"\n')
    check(app, row)
    prepared = launch(row)
    assert old.is_dir() and not (home / "harness").exists()
    root = gateway_home(row, prepared)
    assert root == binding_directory(row, home) and root.is_relative_to(home / "harness")
    assert not old.exists()
    assert (root / CODEX.format("talk")).read_text() == "{}\n"
    assert "stale" not in (root / "config.toml").read_text()
    check(app, row)


def test_a_worker_left_by_an_earlier_daemon_blocks_the_move(case, saved):
    app, *_, launch = case
    row, home, old = saved
    left = {"harnessId": f"codex:{row.member}", "pid": os.getpid(), "marker": process_birth_identity(os.getpid())}
    rows = [left]
    app._harnesses = SimpleNamespace(orphan_status=lambda: tuple(rows))
    with pytest.raises(DaemonRequestError) as refused:
        launch(row)
    assert refused.value.code == "TERMINAL_STILL_FINISHING"
    assert old.is_dir() and not (home / "harness").exists()
    for gone in ({**left, "harnessId": "codex:another"}, {**left, "marker": None}, {**left, "pid": None}):
        rows[:] = [gone]
        launch(row)
    rows[:] = [left]
    old.rename(old.with_name("moved-away"))
    launch(row)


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
