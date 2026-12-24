"""#2602: Codex marks its work folder as trusted; a stopped Agent must start again."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.harness.codex import CodexAgentHomeError, prepare_codex_runtime_roots
from mobe.core.edge.adapters.harness.codex.projection import (
    codex_projection_item_matches,
    codex_projection_item_reconcilable,
)

BOOT = "[tui]\nscreen_reader_detection_done = true\n"
OWN = 'model = "target-model"\n'


def trust(folder, body='trust_level = "trusted"'):
    return f"[projects.{str(folder)!r}]\n{body}\n"


@pytest.fixture
def home(tmp_path):
    roots = {name: tmp_path / name for name in ("projection", "native", "sessions")}
    for root in roots.values():
        root.mkdir(mode=0o700)
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\n", encoding="utf-8")
    codex.chmod(0o755)

    def put(root, text, mode=0o600):
        path = roots[root] / "config.toml"
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def start():
        prepare_codex_runtime_roots(
            projection_root=roots["projection"], native_root=roots["native"],
            session_root=roots["sessions"], codex_executable=codex.resolve(),
        )

    return put, start, tmp_path / "work"


@pytest.mark.parametrize("extra", ["", BOOT, "second folder"])
def test_an_agent_without_own_config_starts_again(home, extra):
    put, start, work = home
    start()
    text = trust(work) + (trust(work.parent / "other") if extra == "second folder" else extra)
    native = put("native", text)
    start()
    assert native.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("own", [OWN, OWN + trust("/elsewhere", 'trust_level = "untrusted"')])
def test_an_agent_with_own_config_starts_again(home, own):
    put, start, work = home
    put("projection", own)
    start()
    text = own + trust(work)
    native = put("native", text)
    start()
    assert native.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[projects]\n",
        trust("relative/folder"),
        "PROJECT_UNTRUSTED",
        "PROJECT_EXTRA",
        "PROJECT_PLAIN",
        "PROJECT_AND_MODEL",
        "PROJECT_AND_SERVER",
        "PROJECT_AND_OTHER_TUI",
        "PROJECT_BROKEN",
    ],
)
def test_anything_else_is_refused(home, text):
    put, start, work = home
    text = {
        "PROJECT_UNTRUSTED": trust(work, 'trust_level = "untrusted"'),
        "PROJECT_EXTRA": trust(work, 'trust_level = "trusted"\napproval_policy = "never"'),
        "PROJECT_PLAIN": f"[projects]\n{str(work)!r} = \"trusted\"\n",
        "PROJECT_AND_MODEL": OWN + trust(work),
        "PROJECT_AND_SERVER": trust(work) + '[mcp_servers.x]\ncommand = "x"\n',
        "PROJECT_AND_OTHER_TUI": trust(work) + BOOT + "other = true\n",
        "PROJECT_BROKEN": trust(work) + "[tui\n",
    }.get(text, text)
    put("native", text)
    with pytest.raises(CodexAgentHomeError, match="unprojected personality item config.toml"):
        start()


@pytest.mark.parametrize("own", ["", OWN])
@pytest.mark.parametrize("spelling", ["root", "double", "dot", "dots", "link"])
def test_the_root_folder_is_refused(home, own, spelling):
    put, start, work = home
    root = work.anchor
    link = work.parent / "link"
    link.symlink_to(root, target_is_directory=True)
    folder = {
        "root": root, "double": f"{root}/", "dot": f"{root}.", "dots": f"{root}x/..", "link": str(link),
    }[spelling]
    if own:
        put("projection", own)
        start()
    put("native", own + trust(folder))
    with pytest.raises(CodexAgentHomeError, match="drifted" if own else "unprojected personality item config.toml"):
        start()


def test_a_trust_entry_others_can_read_or_a_link_is_refused(home):
    put, start, work = home
    native = put("native", trust(work), mode=0o644)
    with pytest.raises(CodexAgentHomeError, match="is not private"):
        start()
    native.unlink()
    outside = work.parent / "outside.toml"
    outside.write_text(trust(work), encoding="utf-8")
    native.symlink_to(outside)
    with pytest.raises(CodexAgentHomeError, match="unauthorized symbolic link"):
        start()


def test_a_folder_the_own_config_names_cannot_change(home):
    put, start, work = home
    put("projection", OWN + trust(work, 'trust_level = "untrusted"'))
    start()
    put("native", OWN + trust(work))
    with pytest.raises(CodexAgentHomeError, match="drifted"):
        start()


@pytest.mark.parametrize("spelling", ["slash", "dots", "link"])
@pytest.mark.parametrize("level", ["untrusted", "trusted"])
def test_another_spelling_of_a_named_folder(home, spelling, level):
    put, start, work = home
    work.mkdir()
    link = work.parent / "link"
    link.symlink_to(work, target_is_directory=True)
    other = {"slash": f"{work}/", "dots": f"{work.parent}/x/../{work.name}", "link": str(link)}[spelling]
    own = OWN + trust(work, f'trust_level = "{level}"')
    put("projection", own)
    start()
    put("native", own + trust(other))
    if level == "trusted":
        start()
    else:
        with pytest.raises(CodexAgentHomeError, match="drifted"):
            start()


def test_a_relative_name_is_not_read_from_the_daemons_folder(home, monkeypatch):
    put, start, work = home
    monkeypatch.chdir(work.parent)
    own = OWN + trust(work.name, 'trust_level = "untrusted"')
    put("projection", own)
    start()
    put("native", own + trust(work))
    start()


@pytest.mark.parametrize("change", ['model = "other"\n', OWN + "[features]\nx = true\n", ""])
def test_a_trust_entry_does_not_hide_another_change(home, change):
    put, start, work = home
    put("projection", OWN)
    start()
    put("native", change + trust(work))
    with pytest.raises(CodexAgentHomeError, match="drifted"):
        start()


def test_the_sign_in_policy_is_still_repaired_beside_a_trust_entry(tmp_path):
    store = 'cli_auth_credentials_store = "ephemeral"\n'
    desired, current = (store + OWN).encode(), (OWN + trust(tmp_path)).encode()
    assert not codex_projection_item_matches("config.toml", desired, current)
    assert codex_projection_item_reconcilable("config.toml", desired, current)
