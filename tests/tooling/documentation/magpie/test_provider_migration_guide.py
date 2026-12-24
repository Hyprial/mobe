"""Guard ``docs/guides/migration-provider-magpie.md`` against the real CLI surface.

Every ``mobe`` command in a fenced block must exist in ``contract/cli/surface.json``
and use only options that command declares, so the guide cannot tell a user to
run a removed command or flag.  The removed names must still be named in the
guide (that is how a user who searches for them finds it), and they must be gone
from the surface.  The guide must state the C1 known limitation (no way to paste
a sign-in callback URL) and must not send a user to per-agent key commands.

W1 (2026-12-08) adds two checks.  The C2 removal of the ``workerProxy`` setting
must be in the guide: the three removed keys, the code ``mobe config set`` now
returns, and that a leftover section is ignored.  The Windows gap must be named
in the guide's known limitations and registered as KP-225, with every field the
known-problems rules ask for.  The entry must say that the Windows behaviour is
read from code and was not run there, so an untested platform cannot be
reported as working.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
GUIDE = ROOT / "docs" / "guides" / "migration-provider-magpie.md"
SURFACE = ROOT / "contract" / "cli" / "surface.json"
KNOWN = ROOT / "docs" / "reference" / "known-problems.md"
SERVICE = ROOT / "src" / "mobe" / "core" / "edge" / "adapters" / "provider" / "magpie" / "service.py"
REMOVED = ("mobe user provider", "--api-key-stdin")
PROXY_KEYS = ("workerProxy.url", "workerProxy.vendors", "workerProxy.noProxy")
KP_FIELDS = ("现象", "影响", "规避", "决定", "依据", "负责人")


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

    assert len(commands) == 6
    assert {" ".join(words[:3]) for words in commands} == {
        "mobe agent model",
        "mobe agent start",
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


def section(text: str, heading: str) -> str:
    assert heading in text, heading
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_guide_covers_the_removed_worker_proxy_setting() -> None:
    proxy = section(GUIDE.read_text(encoding="utf-8"), "## `workerProxy` 设置已删除")

    for key in PROXY_KEYS:
        assert key in proxy, key
    assert "INVALID_CONFIGURATION" in proxy
    assert "不再读取" in proxy
    assert "NO_PROXY" in proxy


def test_worker_proxy_is_gone_from_the_cli_surface() -> None:
    text = SURFACE.read_text(encoding="utf-8")

    assert "workerProxy" not in text


def test_windows_gap_is_a_known_limitation_and_kp_225() -> None:
    limits = section(GUIDE.read_text(encoding="utf-8"), "## 已知限制")
    known = KNOWN.read_text(encoding="utf-8")
    entry = section(known, "## KP-225 ")

    assert "Windows" in limits and "KP-225" in limits
    assert re.search(r"^\| KP-225 \|.*Windows.*\|.*\|$", known, re.M)
    for field in KP_FIELDS:
        assert f"- {field}" in entry, field
    assert "service_manager_unavailable" in entry
    assert "未在 Windows 上实测" in entry
    assert "PASS" not in entry


def test_kp_225_matches_the_platform_check_it_describes() -> None:
    source = SERVICE.read_text(encoding="utf-8")

    assert "user_service_manager() is None" in source
    assert 'ModelProviderError("service_manager_unavailable", guidance=OPEN_GATEWAY)' in source
