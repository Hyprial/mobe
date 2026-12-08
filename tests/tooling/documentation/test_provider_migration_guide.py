"""Guard ``docs/guides/migration-provider-magpie.md`` against the real CLI surface.

Every ``mobe`` command in a fenced block must exist in ``contract/cli/surface.json``
and use only options that command declares, so the guide cannot tell a user to
run a removed command or flag.  The removed names must still be named in the
guide (that is how a user who searches for them finds it), and they must be gone
from the surface.  The guide must state the C1 known limitation (no way to paste
a sign-in callback URL) and must not send a user to per-agent key commands.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs" / "guides" / "migration-provider-magpie.md"
SURFACE = ROOT / "contract" / "cli" / "surface.json"
REMOVED = ("mobe user provider", "--api-key-stdin")


def surface() -> dict[str, set[str]]:
    commands = json.loads(SURFACE.read_text(encoding="utf-8"))["commands"]
    return {
        entry["path"]: {flag for option in entry["options"] for flag in option["flags"]}
        for entry in commands
    }


def fenced_commands(text: str) -> list[list[str]]:
    commands = []
    for block in re.findall(r"^\s*```[a-z]*\n(.*?)^\s*```", text, re.M | re.S):
        for line in block.splitlines():
            words = shlex.split(line.split("|")[-1].strip())
            if words[:1] == ["mobe"]:
                commands.append(words)
    return commands


def resolve(words: list[str], paths: dict[str, set[str]]) -> tuple[str, list[str]]:
    path = "mobe"
    for word in words[1:]:
        if word.startswith("-") or f"{path} {word}" not in paths:
            break
        path = f"{path} {word}"
    return path, [word.split("=")[0] for word in words if word.startswith("--")]


def test_guide_has_fenced_mobe_commands() -> None:
    commands = fenced_commands(GUIDE.read_text(encoding="utf-8"))

    assert len(commands) == 4
    assert {" ".join(words[:3]) for words in commands} == {
        "mobe provider list",
        "mobe provider logout",
        "mobe provider login",
    }


def test_every_fenced_command_and_option_exists() -> None:
    paths = surface()
    for words in fenced_commands(GUIDE.read_text(encoding="utf-8")):
        path, flags = resolve(words, paths)
        assert path.count(" ") >= 2, words
        assert set(flags) <= paths[path], (words, set(flags) - paths[path])


def test_removed_names_are_named_in_the_guide_and_gone_from_the_surface() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    paths = surface()
    for name in REMOVED:
        assert name in text
    assert not any(path.startswith("mobe user provider") for path in paths)
    assert not any("--api-key-stdin" in flags for flags in paths.values())


def test_guide_states_the_callback_limitation() -> None:
    limits = GUIDE.read_text(encoding="utf-8").split("## 已知限制", 1)[1]

    assert "user.provider.login.callback" in limits
    assert "回调地址" in limits


def test_guide_does_not_send_users_to_per_agent_key_commands() -> None:
    for words in fenced_commands(GUIDE.read_text(encoding="utf-8")):
        assert words[1:3] != ["agent", "provider"], words
        assert words[1:3] != ["agent", "secret"], words
