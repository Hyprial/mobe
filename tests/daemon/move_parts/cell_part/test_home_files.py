"""Every file of a home has exactly one owner, and the Cell takes what nobody else claims (#2719)."""

import os

import pytest

from mobe.core.domain.cells.kinds.agent.secret_store.store import AgentSecretStore
from mobe.core.runtime.ports.interface import MoveError, entries, made_entry
from tests.daemon.harnesses.move.support import FILES, OWN, pi_talk

from .support import KEY, LOGIN, UNREADABLE, move, write

CELL = {
    f"{OWN}/unknown-harness/data": "stays",
    "secrets/native/unknown-harness/login": "stays",
    "config/CLAUDE.md": "carried",
    "Library/Keychains/login.keychain-db": "stays",
    "something-new": "carried",
    "secret-metrics.jsonl": "stays",
    "secrets/tools/xdg/tool/token": "carried",
    "secrets/tools/xdg/claude/settings": "stays",
    "state/arrived/cell.json": "stays",
    "state/config/token/rev/native/claude/CLAUDE.md": "stays",
    "state/config/token/rev/tools/agent-git-v1-a/ssh_config": "stays",
    "state/config/token/rev/tools/older/gitconfig": "carried",
    "state/config/token/rev/new-kind/file": "carried",
    "state/home/.gitconfig": "carried",
    "state/home/.config/gh/hosts.yml": "carried",
    "state/home/.local/share/claude/versions/1": "stays",
    "state/home/.some-tool/token": "carried",
    "state/home/Library/Keychains/login.keychain-db": "stays",
    "state/home-receipt.json": "stays",
    "state/org-agent-exclusions.json": "stays",
    "workspace/auth.json": "carried",
    "workspace/.claude/settings.json": "carried",
    "workspace/secrets.sqlite": "carried",
}
STORE = {"secrets.sqlite": "stays", ".secret-hmac-key": "stays"}


def test_every_file_and_every_key_has_exactly_one_owner(pair):
    home, receipt = pair.source.home, pair.source.home / "state/home-receipt.json"
    assert receipt.is_file()
    for name in {**FILES, **CELL}:
        if name not in STORE and name != "state/home-receipt.json":
            write(home, name, pi_talk() if name == "state/pi/1_x.jsonl" else "synthetic")
    store = AgentSecretStore(home)
    for service, field, value in (("forge", "FORGE_TOKEN", KEY), ("claude", "CLAUDE_CODE_OAUTH_TOKEN", LOGIN)):
        store.set(service=service, field=field, value=value, actor="user:alice", via="cli", at_ms=1)
    owned = [item for part in (*pair.old.others, pair.old.part) for item in part.owns(pair.source)]
    names = [item.name for item in owned if not item.secret]
    assert sorted(names) == sorted(name for name, _ in entries(home))
    assert sorted((item.name, str(item.fate)) for item in owned if item.secret) == [
        ("claude/CLAUDE_CODE_OAUTH_TOKEN", "stays"), ("forge/FORGE_TOKEN", "carried")]
    of_cell = {item.name: str(item.fate) for item in pair.old.part.owns(pair.source) if not item.secret}
    assert of_cell == {**CELL, **STORE}
    assert {name for name, fate in FILES.items() if fate is None} - set(of_cell) == {"state/arrived/launch.json"}


def test_what_is_not_known_is_carried_and_named(pair):
    for name in ("state/home/.some-tool/token", "state/home/.gitconfig", "state/config/token/rev/native/codex/config.toml", "notes"):
        write(pair.source.home, name)
    problems = {item.message: item.blocks for item in pair.old.part.check(pair.source)}
    assert problems == {
        "Carried, but its program is not known: state/home/.some-tool/token": False,
        "Not carried: state/config/token/rev/native/codex": False,
    }
    sent = {item.path for item in pair.old.part.export(pair.source)}
    assert sent == {"state/home/.some-tool/token", "state/home/.gitconfig", "notes", "config", "state/arrived/cell.json"}


def test_places_that_may_hold_a_login_travel_and_are_named_once(pair):
    carried = {
        "state/home/.ssh": ("id_work", "config"), "state/home/.aws": ("credentials", "sso/cache/a.json"), "state/home/.config/gh": ("hosts.yml",),
        "state/home/.docker/config.json": ("",), "state/home/.netrc": ("",), "state/home/.npmrc": ("",),
        "secrets/tools/xdg/tool": ("token", "more/token"),
    }
    names = [f"{place}/{name}".rstrip("/") for place, inner in carried.items() for name in inner]
    others = ["state/home/.bashrc", "state/home/.cargo/registry/index", "state/home/.docker/buildx/current", "workspace/.ssh/notes"]
    for name in (*names, *others, "secrets/tools/xdg/claude/settings"):
        write(pair.source.home, name)
    problems = pair.old.part.check(pair.source)
    assert sorted((item.message, item.blocks) for item in problems) == sorted([
        *((f"Carried, and may hold a login: {place}", False) for place in carried), ("Not carried: secrets/tools/xdg/claude/settings", False)])
    assert {*names, *others} <= {item.path for item in pair.old.part.export(pair.source)}


def test_a_keychain_is_named_as_not_carried(pair):
    names = {f"{place}Library/Keychains/login.keychain-db" for place in ("", "state/home/")}
    for name in names:
        write(pair.source.home, name)
    assert {(item.message, item.blocks) for item in pair.old.part.check(pair.source)} == {(f"Not carried: {name}", False) for name in names}


@pytest.mark.skipif(UNREADABLE, reason="needs a file the user cannot read")
def test_a_file_that_cannot_be_read_refuses_the_move(pair):
    path = write(pair.source.home, "workspace/notes")
    path.chmod(0)
    assert [(item.message, item.blocks) for item in pair.old.part.check(pair.source)] == [(f"Cannot read {path}", True)]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_pipe_is_named_and_not_carried(pair):
    os.mkfifo(pair.source.home / "pipe")
    assert [(item.message, item.blocks) for item in pair.old.part.check(pair.source)] == [("Not carried: pipe", False)]
    assert "pipe" not in {item.path for item in pair.old.part.export(pair.source)}


def test_files_and_links_land_and_can_be_undone(pair):
    home, new = pair.source.home, pair.target.home
    write(home, "workspace/notes", "text")
    (home / "workspace/inside").symlink_to(home / "workspace/notes")
    (home / "workspace/outside").symlink_to("/elsewhere")
    (home / "workspace/empty").mkdir()
    before = sorted(entries(home))
    assert [(item.message, item.blocks) for item in pair.old.part.check(pair.source)] == [("Not carried: workspace/outside", False)]
    move(pair)
    assert (new / "workspace/notes").read_text() == "text"
    assert os.readlink(new / "workspace/inside") == str(new / "workspace/notes")
    assert not os.path.lexists(new / "workspace/outside")
    assert (new / "workspace/empty").is_dir()
    assert not (new / "state/home-receipt.json").exists()
    pair.new.part.undo(pair.target)
    assert list(entries(new)) == []
    assert sorted(entries(home)) == before


@pytest.mark.parametrize("name", [
    "state/home-receipt.json", "secrets.sqlite", ".secret-hmac-key", "state/arrived/launch.json", "state/arrived/conversations.json",
    "state/config/token/rev/native/pi/settings.json", "secrets/native/codex/auth.json", "state/home/.claude/.credentials.json"])
def test_a_file_that_is_not_of_the_cell_does_not_land(pair, name):
    with pytest.raises(MoveError, match="Not of the Cell"):
        pair.new.part.land(pair.target, [made_entry(name, b"synthetic")])
    assert list(entries(pair.target.home)) == []


def test_nothing_lands_on_or_is_undone_in_the_home_that_is_left(pair):
    before = sorted(entries(pair.source.home))
    with pytest.raises(MoveError):
        pair.old.part.land(pair.source, [])
    with pytest.raises(MoveError):
        pair.old.part.undo(pair.source)
    assert sorted(entries(pair.source.home)) == before
