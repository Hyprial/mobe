"""Every file of an agent home has one owner, and only what is known to be safe is carried (#2719)."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from mobe.core.app.composition.harness_homes import harness_homes
from mobe.core.runtime.agent.home.native_credential import NATIVE_CREDENTIAL_FILES
from mobe.core.runtime.harness.move import HarnessMovePart
from mobe.core.runtime.ports.interface import entries, member_folder_name
from mobe.kernel import HarnessLaunchSpec

from .support import FILES, KEY, OWN, WAITING, WAITING_FOLDER, cell, database, fates, full_home, part, pi_talk, write

unreadable = pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a file the user cannot read")


def test_every_known_file_has_the_expected_owner(tmp_path):
    home = full_home(tmp_path)
    files = [item for item in part().owns(cell(home)) if not item.secret]
    assert len(files) == len({item.name for item in files})
    owned = {item.name: str(item.fate) for item in files}
    assert {name: owned.get(name) for name, _ in entries(home)} == FILES


def test_no_two_harnesses_declare_the_same_place(tmp_path):
    moving = cell(full_home(tmp_path))
    seen = {}
    for name, home in harness_homes().items():
        for item in HarnessMovePart({name: home}, {}).owns(moving):
            if not item.name.startswith(("model-launch/", "state/migrations/")):
                assert seen.setdefault(item.name, name) == name
    assert "secrets/native/codex/history.jsonl" in seen


@pytest.mark.parametrize("harness", sorted(NATIVE_CREDENTIAL_FILES))
def test_every_installed_login_and_its_copies_stay(tmp_path, harness):
    names = [f"secrets/native/{harness}/{name}{end}" for name in NATIVE_CREDENTIAL_FILES[harness]
             for end in ("", ".incoming", ".previous", ".1")]
    for name in names:
        write(tmp_path, name)
    assert fates(tmp_path) == dict.fromkeys(names, "stays")
    assert list(part().export(cell(tmp_path))) == []


STATE = json.dumps({"hasCompletedOnboarding": True, "primaryApiKey": KEY, "oauthAccount": {"accountUuid": KEY},
                    "projects": {"/work": {"mcpServers": {"tool": {"env": {"TOKEN": KEY}}}}}})
PLACES = {
    "claude": (f"{OWN}/claude/claude", "model-launch/c/claude", "secrets/native/claude", "state/home/.claude"),
    "codex": (f"{OWN}/codex", "model-launch/x", "secrets/native/codex", "state/home/.codex"),
    "pi": (f"{OWN}/pi/agent", "model-launch/p/agent", "secrets/native/pi", "state/home/.pi/agent"),
}
WITH_KEYS = {
    "claude": {
        ".claude.json": STATE, ".claude.json.backup": STATE, "backups/.claude.json.backup.1": STATE,
        ".claude.json.tmp.1.ab": STATE, ".credentials.json": KEY, "settings.json": json.dumps({"env": {"ANTHROPIC_API_KEY": KEY}}),
        "settings.local.json": KEY, "session-env/s/env.sh": KEY, "agents/a.md": KEY, "plugins/config.json": KEY,
    },
    "codex": {
        "auth.json": KEY, "auth.json.1": KEY, ".credentials.json": KEY, "models_cache.json": KEY, "logs_1.sqlite": KEY,
        "config.toml": f'[model_providers.x]\nexperimental_bearer_token = "{KEY}"\n', "shell_snapshots/s.sh": KEY,
    },
    "pi": {
        "auth.json": KEY, "models-store.json": KEY, "extensions/tool.ts": KEY,
        "models.json": json.dumps({"providers": {"x": {"apiKey": KEY, "headers": {"authorization": KEY}}}}),
        "settings.json": json.dumps({"env": KEY}),
    },
}


@pytest.mark.parametrize("harness", sorted(WITH_KEYS))
def test_no_key_is_carried(tmp_path, harness):
    for place in PLACES[harness]:
        for name, text in WITH_KEYS[harness].items():
            write(tmp_path, f"{place}/{name}", text)
    write(tmp_path, "state/home/.claude.json", STATE)
    sent = list(part().export(cell(tmp_path)))
    assert sent
    for item in sent:
        assert KEY not in f"{item.path} {item.target}" and KEY.encode() not in b"".join(item.blocks()), item.path


def test_of_the_claude_state_only_the_finished_onboarding_is_carried(tmp_path):
    write(tmp_path, "secrets/native/claude/.claude.json", STATE)
    write(tmp_path, "state/home/.claude.json", "{" + KEY)
    sent = {item.path: b"".join(item.blocks()) for item in part().export(cell(tmp_path))}
    assert {name: json.loads(body) for name, body in sent.items()} == {
        "secrets/native/claude/.claude.json": {"hasCompletedOnboarding": True}}
    assert fates(tmp_path)["state/home/.claude.json"] == "stays"
    notices = [item for item in part().check(cell(tmp_path)) if "state/home/.claude.json" in item.message]
    assert [item.blocks for item in notices] == [False]


def test_files_the_next_claude_start_copies_again_stay(tmp_path):
    root = "secrets/native/claude"
    write(tmp_path, f"{root}/CLAUDE.md")
    write(tmp_path, f"{root}/skills/own/SKILL.md")
    write(tmp_path, f"{root}/.mobe-projection.json", json.dumps({"projectionDigest": "d", "paths": ["CLAUDE.md"]}))
    assert fates(tmp_path) == {f"{root}/CLAUDE.md": "stays", f"{root}/.mobe-projection.json": "stays",
                               f"{root}/skills/own/SKILL.md": "carried"}


def test_the_setup_token_in_the_key_store_stays(tmp_path):
    assert [(item.name, str(item.fate)) for item in part().owns(cell(tmp_path)) if item.secret] == [
        ("claude/CLAUDE_CODE_OAUTH_TOKEN", "stays")]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_pipe_is_named_and_not_carried(tmp_path):
    write(tmp_path, "state/pi/1_x.jsonl", pi_talk())
    os.mkfifo(tmp_path / "state/pi/pipe")
    assert fates(tmp_path) == {"state/pi/1_x.jsonl": "carried", "state/pi/pipe": "skipped"}
    assert [item.path for item in part().export(cell(tmp_path))] == ["state/pi/1_x.jsonl"]


def test_agy_and_unknown_harnesses_are_refused(tmp_path):
    members = [HarnessLaunchSpec(name, "worker", True) for name in ("claude", "codex", "pi", "agy", "jev")]
    problems = part().check(cell(tmp_path, *members))
    assert all(item.blocks for item in problems)
    assert [item.message.split("(")[1].split(")")[0] for item in problems] == ["agy", "jev"]


@unreadable
def test_a_file_that_cannot_be_read_is_reported(tmp_path):
    write(tmp_path, "state/pi/1_x.jsonl").chmod(0)
    problems = part().check(cell(tmp_path))
    assert problems and all("1_x.jsonl" in item.message and item.blocks for item in problems)


@pytest.mark.parametrize(("in_current", "blocks"), [(True, [False]), (False, [True])])
def test_a_conversation_only_an_older_folder_holds_refuses_the_move(tmp_path, in_current, blocks):
    home = tmp_path.resolve() / "worker"
    home.mkdir(mode=0o700)
    current = f"harness/{member_folder_name('helper')}/pi"
    write(home, f"{WAITING_FOLDER}/sessions/1_x.jsonl", pi_talk())
    write(home, f"{current}/sessions/{'1_x' if in_current else '1_y'}.jsonl", pi_talk(name="x" if in_current else "y"))
    problems = part().check(cell(home, replace(WAITING, session_ref="x")))
    assert [item.blocks for item in problems if "older version" in item.message] == blocks


def blocking(home):
    return [item.message for item in part().check(cell(home)) if item.blocks]


def test_a_damaged_codex_database_is_found_before_the_move(tmp_path):
    path = write(tmp_path, "secrets/native/codex/state_5.sqlite", "not a database, but long enough" * 60)
    message, = blocking(tmp_path)
    assert str(path) in message and "not a database" in message


def test_a_locked_codex_database_is_found_before_the_move(tmp_path):
    path = database(tmp_path, ("u", "/u"))
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("BEGIN EXCLUSIVE")
        message, = blocking(tmp_path)
    assert str(path) in message and "locked" in message
    assert blocking(tmp_path) == []


@pytest.mark.parametrize("text", ["damaged", "", '{"type": "message"}\n'])
def test_a_damaged_pi_header_is_found_before_the_move(tmp_path, text):
    path = write(tmp_path, "state/pi/1_x.jsonl", text)
    message, = blocking(tmp_path)
    assert str(path) in message


@pytest.mark.parametrize("mode", ["DELETE", "WAL"])
def test_the_check_changes_nothing(tmp_path, mode):
    folder = database(tmp_path, ("u", "/u"), mode=mode).parent
    write(tmp_path, "state/pi/1_x.jsonl", pi_talk())
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert blocking(tmp_path) == []
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_database_in_use_is_read_with_its_latest_changes(tmp_path):
    path = write(tmp_path, "secrets/native/codex/state_5.sqlite", "")
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT)")
        before = path.read_bytes()
        assert blocking(tmp_path) == []
        assert path.read_bytes() == before
