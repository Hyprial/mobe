"""Real launches and resume checks of a member whose harness data an older version stored (#2673)."""

import errno
import json
import os
import signal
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
from mobe.core.engine.transfer.archive.session_files import claude_session_target_in_session_root
from mobe.core.runtime.ports.interface import binding_directory, execution_directory
from mobe.kernel import DaemonRequestError, process_birth_identity
from tests.daemon.application.actors.model_configuration.test_coordinator import setup as setup
from tests.daemon.application.actors.model_configuration.test_gateway_migration import case as case

from .test_directory import old_folder

CODEX = "sessions/2026/12/24/rollout-2026-12-24-{}.jsonl"


needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions")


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


def bound(case, harness):
    app, _, _, _, runtime, selection, first, _ = case
    if harness != "codex":
        runtime.configure_selection("harness", 1, runtime.cell.read()[0].revision, selection | {"harness": harness})
    row = pin(app, replace(first, harness=harness, model=None, model_binding=None, session_ref=None))
    row = replace(row, session_ref="talk")
    app.desired_state.upsert_harness(row)
    return row


def converse(root, row, name):
    if row.harness == "claude":
        path = claude_session_target_in_session_root(root / "claude/projects", row.cwd, name)
    else:
        path = root / (CODEX.format(name) if row.harness == "codex" else f"sessions/2026-12-24_{name}.jsonl")
    return write(root, path.relative_to(root), json.dumps({"type": "session", "id": name}) + "\n")


@pytest.fixture
def two_folders(case, request):
    row = bound(case, request.param)
    home = Path(case[3].home_receipt(case[1].actor).path)
    new, old = binding_directory(row, home), old_folder(row, home)
    converse(new, row, "in-the-new-one")
    converse(old, row, "talk")
    for folder in (new, *new.parents[:2], old, old.parent):
        folder.chmod(0o700)
    return row, new, old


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


@pytest.mark.parametrize("two_folders", ["codex", "claude", "pi"], indirect=True)
def test_a_conversation_left_in_the_old_folder_continues_there_when_both_have_content(case, two_folders):
    app, *_, launch = case
    row, new, old = two_folders
    check(app, row)
    prepared = launch(row)
    assert prepared.model_execution.keep_folder and execution_directory(row, prepared) == old
    in_new = converse(new, row, "talk")
    assert execution_directory(row, launch(row)) == new
    in_new.unlink()
    converse(old, row, "talk").unlink()
    with pytest.raises(DaemonRequestError) as missing:
        check(app, row)
    assert missing.value.code == "RESUME_SESSION_NOT_FOUND" and missing.value.data["reason"] == "not-found"


@pytest.mark.parametrize("two_folders", ["codex", "claude", "pi"], indirect=True)
def test_a_folder_that_fails_only_once_is_not_taken_for_an_empty_one(case, two_folders, monkeypatch):
    app, *_, launch = case
    row, _, old = two_folders
    transcript = converse(old, row, "talk")
    if row.harness == "claude":
        elsewhere = transcript.parent.with_name("-another-project")
        elsewhere.mkdir()
        transcript = transcript.rename(elsewhere / transcript.name)
    folder, real, failures = transcript.parent, os.scandir, []

    def scandir(path="."):
        if not failures and Path(os.fspath(path)) == folder:
            failures.append(path)
            raise PermissionError(errno.EACCES, "Permission denied", str(folder))
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", scandir)
        with pytest.raises(DaemonRequestError) as refused:
            launch(row)
    assert failures and refused.value.data["reason"] == "unusable" and str(folder) in str(refused.value)
    assert execution_directory(row, launch(row)) == old


@needs_permissions
@pytest.mark.parametrize("two_folders", ["codex", "claude", "pi"], indirect=True)
def test_a_link_that_leads_nowhere_does_not_stop_a_start(case, two_folders, tmp_path):
    app, *_, launch = case
    row, new, old = two_folders
    closed = tmp_path / "closed"
    (closed / "inside").mkdir(parents=True)
    for root in (new, old):
        searched = root / ("claude/projects" if row.harness == "claude" else "sessions")
        (searched / "loop").symlink_to(searched / "loop")
        (searched / "gone").symlink_to(tmp_path / "gone")
        (searched / "locked").symlink_to(closed / "inside")
    closed.chmod(0)
    try:
        check(app, row)
        assert execution_directory(row, launch(row)) == old
    finally:
        closed.chmod(0o700)


@needs_permissions
@pytest.mark.parametrize("place", ["new", "old"])
@pytest.mark.parametrize("two_folders", ["claude"], indirect=True)
def test_a_link_without_permission_is_named_when_the_conversation_is_nowhere(case, two_folders, tmp_path, place):
    app, *_, launch = case
    row, new, old = two_folders
    converse(old, row, "talk").unlink()
    closed = tmp_path / "closed"
    (closed / "inside").mkdir(parents=True)
    root = new if place == "new" else old
    link = root / "claude/projects/locked"
    link.symlink_to(closed / "inside")
    closed.chmod(0)
    try:
        for attempt in (lambda: check(app, row), lambda: launch(row)):
            with pytest.raises(DaemonRequestError) as refused:
                attempt()
            assert refused.value.data["reason"] == "unusable"
            assert str(link) in str(refused.value) and "Permission denied" in str(refused.value)
    finally:
        closed.chmod(0o700)
    with pytest.raises(DaemonRequestError) as missing:
        check(app, row)
    assert missing.value.data["reason"] == "not-found"


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="needs POSIX process groups")
def test_the_folder_stays_while_the_group_of_an_ended_leader_still_runs(case, saved, monkeypatch):
    app, *_, launch = case
    row, home, old = saved
    leader = subprocess.Popen(["sh", "-c", "sleep 60 >/dev/null 2>&1 &"], start_new_session=True)
    leader.wait()
    left = {"harnessId": f"codex:{row.member}", "pid": leader.pid, "marker": "proc:1"}
    app._harnesses = SimpleNamespace(orphan_status=lambda: (left,))

    def gone(_pid):
        raise ProcessLookupError

    try:
        assert launch(row).model_execution.keep_folder
        with monkeypatch.context() as patch:
            patch.setattr(admission, "process_birth_identity", gone)
            assert launch(row).model_execution.keep_folder
        assert old.is_dir() and not (home / "harness").exists()
    finally:
        os.killpg(leader.pid, signal.SIGKILL)


@needs_permissions
@pytest.mark.parametrize("place", ["new", "old", "new conversations", "old conversations"])
@pytest.mark.parametrize("two_folders", ["codex", "claude", "pi"], indirect=True)
def test_a_folder_that_cannot_be_read_stops_the_start_and_is_named(case, two_folders, place):
    app, *_, launch = case
    row, new, old = two_folders
    folder = new if place.startswith("new") else old
    if place.endswith("conversations"):
        folder = converse(folder, row, "in-the-new-one").parent
    folder.chmod(0)
    try:
        for attempt in (lambda: check(app, row), lambda: launch(row)):
            with pytest.raises(DaemonRequestError) as refused:
                attempt()
            assert refused.value.data["reason"] == "unusable"
            assert str(folder) in str(refused.value) and "Permission denied" in str(refused.value)
    finally:
        folder.chmod(0o700)
    check(app, row)
    assert execution_directory(row, launch(row)) == old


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
    app, agent, _, registry, *_ = case
    row = bound(case, harness)
    root = binding_directory(row, registry.home_receipt(agent.actor).path)
    converse(root, row, "earlier")
    with pytest.raises(DaemonRequestError) as missing:
        check(app, row)
    assert missing.value.code == "RESUME_SESSION_NOT_FOUND"
    converse(root, row, "talk")
    check(app, row)


def test_claude_opens_no_new_conversation_while_an_old_folder_holds_this_one(tmp_path):
    config = tmp_path / "harness/member/claude/claude"
    write(config, "projects/-work/earlier.jsonl")
    environment = {"CLAUDE_CONFIG_DIR": str(config), "MOBE_AGENT_DIR": str(tmp_path)}
    assert transcript_is_absent(environment, "talk")
    write(tmp_path, "model-launch/older/claude/projects/-work/talk.jsonl")
    assert not transcript_is_absent(environment, "talk")
    assert transcript_is_absent(environment, "never-spoken")


@needs_permissions
@pytest.mark.parametrize("unreadable", ["", "older", "older/claude", "older/claude/projects", "older/claude/projects/-work"])
def test_claude_opens_no_new_conversation_while_an_old_folder_cannot_be_read(tmp_path, unreadable):
    config = tmp_path / "harness/member/claude/claude"
    write(config, "projects/-work/earlier.jsonl")
    write(tmp_path, "model-launch/older/claude/projects/-work/talk.jsonl")
    environment = {"CLAUDE_CONFIG_DIR": str(config), "MOBE_AGENT_DIR": str(tmp_path)}
    folder = tmp_path / "model-launch" / unreadable
    folder.chmod(0)
    try:
        with pytest.raises(ConnectionError, match="no new one was opened") as refused:
            transcript_is_absent(environment, "never-spoken")
        assert str(folder) in str(refused.value) and "Permission denied" in str(refused.value)
    finally:
        folder.chmod(0o700)
    assert transcript_is_absent(environment, "never-spoken")
