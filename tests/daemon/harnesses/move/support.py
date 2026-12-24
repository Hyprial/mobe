"""An agent home with every known kind of file, and who owns each of them (#2719).

``None`` is a file the harness part does not claim: it belongs to the Cell part.
"""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from mobe.core.app.composition.harness_conversations import conversation_locators
from mobe.core.app.composition.harness_homes import harness_homes
from mobe.core.runtime.harness.move import HarnessMovePart
from mobe.core.runtime.ports.interface import MovingCell, made_entry, member_folder_name
from mobe.kernel import HarnessLaunchSpec

BINDING = {"bindingRef": "first", "bindingRevision": 1}
OLD_ADDRESS, NEW_ADDRESS = "agent:owner:old:one", "agent:owner:new:one"
OWN = "harness/" + hashlib.sha256(json.dumps(["own"]).encode()).hexdigest()
OTHER = "harness/" + member_folder_name(OLD_ADDRESS)
WAITING = HarnessLaunchSpec("pi", "worker", True, member="helper", model="group/work", model_binding=BINDING)
WAITING_FOLDER = "model-launch/" + hashlib.sha256(
    json.dumps(["helper", "pi", "group/work", "first"], sort_keys=True).encode()).hexdigest()
KEY = "synthetic-key-0123456789"
TALKS_FILE = "state/arrived/conversations.json"

FILES = {
    f"{OWN}/claude/claude/settings.json": "stays",
    f"{OWN}/claude/claude/.credentials.json": "stays",
    f"{OWN}/claude/claude/projects/-old/tool-results/auth.json.txt": "carried",
    f"{OWN}/claude/.config/tool/token": "stays",
    f"{OWN}/codex/config.toml": "stays",
    f"{OWN}/codex/auth.json": "stays",
    f"{OWN}/codex/archived_sessions/rollout-a.jsonl": "carried",
    f"{OWN}/codex/tmp/arg0-linux/codex-arg0abcdef/.lock": "stays",
    f"{OTHER}/pi/agent/models.json": "stays",
    f"{OTHER}/pi/agent/AGENTS.md": "carried",
    f"{OTHER}/pi/agent/auth.json.previous": "stays",
    f"{OWN}/unknown-harness/data": None,
    "model-launch/a/claude/settings.json": "carried",
    "model-launch/a/claude/.credentials.json": "stays",
    "model-launch/a/claude/history.jsonl": "carried",
    "model-launch/b/config.toml": "carried",
    "model-launch/b/auth.json.1": "stays",
    "model-launch/b/sessions/2026/12/24/rollout-b.jsonl": "carried",
    f"{WAITING_FOLDER}/agent/models.json": "carried",
    f"{WAITING_FOLDER}/agent/AGENTS.md": "carried",
    f"{WAITING_FOLDER}/agent/auth.json": "stays",
    "model-launch/unknown/notes": "stays",
    "secrets/native/claude/.credentials.json.incoming": "stays",
    "secrets/native/claude/.claude.json": "stays",
    "secrets/native/claude/backups/.claude.json.backup.1": "stays",
    "secrets/native/claude/something-new": "stays",
    "secrets/native/claude/CLAUDE.md": "carried",
    "secrets/native/.claude-launch-1/.mobe-launch-provisioned": "stays",
    "secrets/native/codex/.auth.json.1f.tmp": "stays",
    "secrets/native/codex/history.jsonl": "carried",
    "secrets/native/pi/models-store.json": "stays",
    "secrets/native/pi/AGENTS.md": "carried",
    "secrets/native/agy/antigravity-oauth-token": "stays",
    "state/sessions/agy/antigravity-cli/antigravity-oauth-token": "stays",
    "state/sessions/claude/-old/agent-1.jsonl": "carried",
    "state/sessions/codex/2026/12/24/rollout-u.jsonl": "carried",
    "state/credential-backups/codex/auth.json.2": "stays",
    "state/replaced-claude-sessions.jsonl": "carried",
    "state/pi/1_x.jsonl": "carried",
    "state/home/.claude.json": "stays",
    "state/home/.codex/auth.json": "stays",
    "state/home/.pi/agent/auth.json": "stays",
    "state/home/.gitconfig": None,
    "state/migrations/m/target-backups/0/auth.json": "stays",
    "state/migrations/m/record.json": "stays",
    "state/home-receipt.json": None,
    "state/arrived/launch.json": None,
    "state/config/token/rev/native/claude/CLAUDE.md": None,
    "secrets/tools/xdg/tool/token": None,
    "secrets.sqlite": None,
    "workspace/auth.json": None,
    "workspace/.claude/settings.json": None,
    "something-new": None,
}
EMPTIED = {"model-launch/a/claude/settings.json", "model-launch/b/config.toml", f"{WAITING_FOLDER}/agent/models.json"}


def write(home, name, text="{}\n"):
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text)
    path.chmod(0o600)
    return path


def database(home, *rows, name="secrets/native/codex/state_5.sqlite", mode="DELETE"):
    path = write(home, name, "")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(f"PRAGMA journal_mode={mode}")
        connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT)")
        connection.executemany("INSERT INTO threads VALUES (?, ?)", rows)
    return path


def pi_talk(cwd="/elsewhere", name="x"):
    return json.dumps({"type": "session", "id": name, "cwd": str(cwd)}) + "\n"


def full_home(root: Path) -> Path:
    home = root.resolve() / "old" / "agents" / "worker"
    home.mkdir(parents=True, mode=0o700)
    for name in FILES:
        write(home, name, pi_talk() if name == "state/pi/1_x.jsonl" else f"content of {name}")
    return home


def part(user_home=Path("/no-such-home"), talked=lambda spec: False):
    return HarnessMovePart(harness_homes(), conversation_locators(), user_home, talked)


def told(**members):
    """What the old device says about the conversation of each member."""
    return made_entry(TALKS_FILE, json.dumps(members).encode())


def cell(home, *members, **changes):
    return MovingCell(home, members, **changes)


def fates(home):
    return {item.name: str(item.fate) for item in part().owns(cell(home)) if not item.secret}
