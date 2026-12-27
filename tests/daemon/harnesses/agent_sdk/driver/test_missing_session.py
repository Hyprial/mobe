"""A saved Claude session that no longer exists is replaced only on full evidence (#2542).

The worker is a small script speaking the JSONL wire: asked to resume, it gives
Claude's own answer on stderr and exits; asked for a new session, it is ready.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import mobe.core.edge.adapters.harness.agent_sdk as agent_sdk
import mobe.core.edge.adapters.harness.agent_sdk.missing_session as missing_session
import mobe.core.runtime.ports.harness.session_files as session_files
from mobe.cli.output.status import render_agent_list
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports.interface import mark_user_named_session
from mobe.kernel import HarnessLaunchSpec

WORKER = """
import json, os, sys, time
options = json.loads(os.environ["MOBE_AGENT_SDK_OPTIONS"])
mode = {mode!r}
resume = options.get("resume")
kept = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", "-work", str(resume) + ".jsonl")
if mode == "honest" and resume is not None and os.path.exists(kept):
    print(json.dumps({{"type": "ready", "sessionId": resume}}), flush=True)
    sys.stdin.readline()
    sys.exit(0)
if mode == "silent":
    time.sleep(30)
if resume is not None:
    answer = "No conversation found with session ID: " + resume
    print("API error: overloaded" if mode == "other" else answer, file=sys.stderr, flush=True)
    sys.exit(1)
if mode == "new-fails":
    sys.exit(1)
print(json.dumps({{"type": "ready", "sessionId": options["sessionId"]}}), flush=True)
sys.stdin.readline()
"""
NOTE = "没有找到之前的会话，已新开"

Launch = Callable[..., agent_sdk.ClaudeAgentSdkProcess]


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Launch]:
    channel = build_worker_channel(
        actor="mobe://test/host/agent/worker", session_ref="channel",
        mobe_home=tmp_path / "home", state_dir=tmp_path / "state", owner="test", node_id="host",
    )
    env = {
        "HOME": str(tmp_path),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "ANTHROPIC_API_KEY": "synthetic",
    }
    started: list[agent_sdk.ClaudeAgentSdkProcess] = []
    monkeypatch.setattr(session_files, "_USER_NAMED", set())

    def build(mode: str = "missing", session_ref: str | None = "old") -> agent_sdk.ClaudeAgentSdkProcess:
        script = tmp_path / f"worker-{mode}.py"
        script.write_text(WORKER.format(mode=mode))
        monkeypatch.setattr(agent_sdk, "sdk_worker_command", lambda **_: (sys.executable, str(script)))
        spec = HarnessLaunchSpec(
            harness="claude", name="worker", headless=True, cwd=str(tmp_path), session_ref=session_ref,
        )
        return start(spec, env)

    def start(spec: HarnessLaunchSpec, environment: dict[str, str]) -> agent_sdk.ClaudeAgentSdkProcess:
        process = agent_sdk.ClaudeAgentSdkProcess(
            spec, env=environment, worker_channel=channel, actor_host_fallback=standalone_actor_host_registry,
        )
        started.append(process)
        return process

    def without_config_directory(script: Path) -> agent_sdk.ClaudeAgentSdkProcess:
        monkeypatch.setattr(agent_sdk, "sdk_worker_command", lambda **_: (sys.executable, str(script)))
        spec = HarnessLaunchSpec(harness="claude", name="worker", headless=True, cwd=str(tmp_path), session_ref="old")
        return start(spec, {key: value for key, value in env.items() if key != "CLAUDE_CONFIG_DIR"})

    build.without_config_directory = without_config_directory

    (tmp_path / "claude" / "projects").mkdir(parents=True)
    try:
        yield build
    finally:
        for process in started:
            process.stop()


def _records(tmp_path: Path) -> list[dict[str, str]]:
    path = tmp_path / "state" / "agents" / "worker" / "replaced-claude-sessions.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _refused(process: agent_sdk.ClaudeAgentSdkProcess, tmp_path: Path) -> None:
    assert not process.wait_ready(timeout=1.5)
    assert (process.session_ref, process.replaced_session) == ("old", None)
    assert _records(tmp_path) == []


@pytest.mark.parametrize("subdirectory", [False, True])
def test_missing_session_starts_a_new_one_and_keeps_the_old_id(
    launch: Launch, tmp_path: Path, subdirectory: bool
) -> None:
    kept = tmp_path / "claude" / "projects" / "-work" / "another.jsonl"
    if subdirectory:
        kept.parent.mkdir()
        kept.write_text("{}\n")

    process = launch()

    assert process.wait_ready(timeout=20)
    assert process.session_ref != "old"
    assert process.replaced_session == "old"
    [record] = _records(tmp_path)
    assert record["missingSessionId"] == "old"
    assert record["sessionId"] == process.session_ref
    assert record["cwd"] == str(tmp_path)
    assert set(record) == {"missingSessionId", "sessionId", "cwd", "replacedAt"}
    assert not subdirectory or kept.read_text() == "{}\n"


def test_two_restarts_in_a_row_both_come_back_and_keep_both_ids(launch: Launch, tmp_path: Path) -> None:
    first = launch()
    assert first.wait_ready(timeout=20)
    first.stop()

    second = launch(session_ref=first.session_ref)

    assert second.wait_ready(timeout=20)
    assert [record["missingSessionId"] for record in _records(tmp_path)] == ["old", first.session_ref]


def test_failed_new_session_is_not_retried_in_a_loop(launch: Launch, tmp_path: Path) -> None:
    process = launch("new-fails")

    assert not process.wait_ready(timeout=4)

    assert (process.session_ref, process.replaced_session) == ("old", None)
    assert len(_records(tmp_path)) == 1


def test_transcript_on_disk_is_never_replaced(launch: Launch, tmp_path: Path) -> None:
    transcript = tmp_path / "claude" / "projects" / "-work" / "old.jsonl"
    transcript.parent.mkdir()
    transcript.write_text("{}\n")

    _refused(launch(), tmp_path)


def test_absent_projects_directory_is_not_evidence(launch: Launch, tmp_path: Path) -> None:
    (tmp_path / "claude" / "projects").rmdir()

    _refused(launch(), tmp_path)


def test_broken_projects_link_is_not_evidence(launch: Launch, tmp_path: Path) -> None:
    projects = tmp_path / "claude" / "projects"
    projects.rmdir()
    projects.symlink_to(tmp_path / "gone", target_is_directory=True)

    _refused(launch(), tmp_path)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions")
@pytest.mark.parametrize("locked", ["projects", "projects/-work"])
def test_unreadable_directory_is_not_evidence(launch: Launch, tmp_path: Path, locked: str) -> None:
    directory = tmp_path / "claude" / locked
    directory.mkdir(exist_ok=True)
    directory.chmod(0)
    try:
        _refused(launch(), tmp_path)
    finally:
        directory.chmod(0o700)


def test_listing_error_is_not_evidence(
    launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.scandir

    def failing(path: str) -> object:
        if str(path).endswith("projects"):
            raise OSError("read error")
        return real(path)

    monkeypatch.setattr(os, "scandir", failing)

    _refused(launch(), tmp_path)


def test_another_claude_error_is_not_evidence(launch: Launch, tmp_path: Path) -> None:
    _refused(launch("other"), tmp_path)


def test_no_answer_yet_is_not_evidence(launch: Launch, tmp_path: Path) -> None:
    _refused(launch("silent"), tmp_path)


def test_start_timeout_is_not_evidence(
    launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = agent_sdk.create_claude_sdk_client
    timed_out: list[object] = []

    def impatient(*args: object, **kwargs: object) -> object:
        client = create(*args, **kwargs)
        client._startup_timeout_seconds = 0.2
        timed_out.append(client)
        return client

    monkeypatch.setattr(agent_sdk, "create_claude_sdk_client", impatient)

    _refused(launch("silent"), tmp_path)
    assert timed_out


def test_unwritable_record_keeps_the_old_session(
    launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(missing_session, "record_replaced_session", full)

    _refused(launch(), tmp_path)


def test_a_session_the_user_named_is_never_replaced(launch: Launch, tmp_path: Path) -> None:
    mark_user_named_session("old")

    _refused(launch(), tmp_path)


def test_only_a_newly_opened_session_is_reported_as_new(launch: Launch, tmp_path: Path) -> None:
    opened = launch("honest")
    assert opened.wait_ready(timeout=20)
    assert opened.replaced_session == "old"
    opened.stop()
    _speak(tmp_path, opened.session_ref)

    continued = launch("honest")

    assert continued.wait_ready(timeout=20)
    assert (continued.session_ref, continued.replaced_session) == (opened.session_ref, None)


def test_a_half_written_record_is_named_in_the_log_without_its_content(launch: Launch, tmp_path: Path) -> None:
    path = _keep(tmp_path)
    path.write_text('{"missingSessionId": "old", "sessionId": "HALF-WRITTEN')

    process = launch()

    assert not process.wait_ready(timeout=1.5)
    log = (tmp_path / "state" / "logs" / "workers" / "claude-worker.jsonl").read_text()
    [failed, *_] = [json.loads(line) for line in log.splitlines() if "worker.session.record_failed" in line]
    assert failed["recordFile"] == str(path)
    assert "HALF-WRITTEN" not in log


def test_first_start_has_nothing_to_replace(launch: Launch, tmp_path: Path) -> None:
    process = launch(session_ref=None)
    minted = process.session_ref

    assert process.wait_ready(timeout=20)
    assert (process.session_ref, process.replaced_session) == (minted, None)
    assert _records(tmp_path) == []


def test_agent_list_says_so_and_tolerates_unknown_values() -> None:
    def rendered(value: str) -> str:
        return str(render_agent_list({"agents": [{"actor": "a2", "restoreStatus": value}]}))

    assert NOTE in rendered("new-session")
    assert NOTE not in rendered("some-later-value") and "some-later-value" in rendered("some-later-value")


def _speak(tmp_path: Path, session_id: str) -> None:
    transcript = tmp_path / "claude" / "projects" / "-work" / f"{session_id}.jsonl"
    transcript.parent.mkdir(exist_ok=True)
    transcript.write_text("{}\n")


def _restore(launch: Launch, session_ref: str = "old") -> str:
    process = launch("honest", session_ref=session_ref)
    assert process.wait_ready(timeout=20)
    session_id = process.session_ref
    process.stop()
    return session_id


def _keep(tmp_path: Path, *pairs: tuple[str, str]) -> Path:
    path = tmp_path / "state" / "agents" / "worker" / "replaced-claude-sessions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(
        json.dumps({"missingSessionId": missing, "sessionId": new}) + "\n" for missing, new in pairs
    ))
    return path


def test_a_saved_id_that_was_not_updated_continues_the_recorded_session(launch: Launch, tmp_path: Path) -> None:
    new = _restore(launch)
    _speak(tmp_path, new)

    assert _restore(launch) == new

    assert [record["sessionId"] for record in _records(tmp_path)] == [new]


def test_the_record_is_followed_to_the_latest_session_that_was_spoken_to(launch: Launch, tmp_path: Path) -> None:
    _keep(tmp_path, ("old", "first"), ("first", "second"), ("second", "never-spoken"), ("old", "also-never"))
    _speak(tmp_path, "first")
    _speak(tmp_path, "second")

    assert _restore(launch) == "second"

    assert len(_records(tmp_path)) == 4


def test_a_record_that_loops_ends_in_one_new_session(launch: Launch, tmp_path: Path) -> None:
    _keep(tmp_path, ("old", "other"), ("other", "old"))

    new = _restore(launch)

    assert new not in {"old", "other"}
    assert len(_records(tmp_path)) == 3


@pytest.mark.parametrize("damage", ["not json\n", "[]\n", "{}\n"])
def test_a_damaged_record_is_not_evidence(launch: Launch, tmp_path: Path, damage: str) -> None:
    path = _keep(tmp_path)
    path.write_text(damage)

    process = launch()

    assert not process.wait_ready(timeout=1.5)
    assert (process.session_ref, process.replaced_session) == ("old", None)
    assert path.read_text() == damage


def test_an_agent_without_its_own_config_directory_is_judged_by_the_user_one(
    launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy (non-P2) launch sets no CLAUDE_CONFIG_DIR; Claude then reads ``HOME/.claude``."""

    projects = tmp_path / ".claude" / "projects" / "-work"
    projects.mkdir(parents=True)
    (projects / "old.jsonl").write_text("{}\n")
    script = tmp_path / "legacy.py"
    script.write_text(
        "import json, os, sys\n"
        "options = json.loads(os.environ['MOBE_AGENT_SDK_OPTIONS'])\n"
        "if 'resume' in options:\n"
        "    print('No conversation found with session ID: ' + options['resume'], file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'type': 'ready', 'sessionId': options['sessionId']}), flush=True)\n"
        "sys.stdin.readline()\n"
    )
    process = launch.without_config_directory(script)

    _refused(process, tmp_path)
    process.stop()
    (projects / "old.jsonl").unlink()
    replaced = launch.without_config_directory(script)

    assert replaced.wait_ready(timeout=20)
    assert replaced.replaced_session == "old"


def test_a_logical_model_launch_without_projects_keeps_the_refusal(launch: Launch, tmp_path: Path) -> None:
    """A gateway launch holds only ``settings.json`` before its first turn (#2581)."""

    (tmp_path / "claude" / "projects").rmdir()
    (tmp_path / "claude" / "settings.json").write_text('{"model": "logical"}\n')

    _refused(launch(), tmp_path)

    assert not (tmp_path / "claude" / "projects").exists()
