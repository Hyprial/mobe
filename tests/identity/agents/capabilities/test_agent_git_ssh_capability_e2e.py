"""T16/T17: home, git identity and SSH settings that an Agent's terminal gets, up to a real commit and push.

A real daemon with real stored Agents starts the program; only the terminal host is a
stand-in (``restart_world`` says which parts are real).  The environment looked at is the
one in the host's ``terminal.run`` request, so nothing after it can still change a value.
Real git then commits with exactly that environment.

Rewritten on 2026-12-25.  The cases used to start a headless Pi with a granted model key;
an Agent in a terminal may not have one, so that start is refused and neither git nor ssh
was reached.  What became of each old promise:

- T16, kept: the user's own HOME files are left alone.  Changed: HOME is the Agent's own
  one, because an Agent now has a settings folder from its creation; the old Agent had none.
- T17 commit and push, kept: author and committer on the remote are the Agent, not the
  user of the computer.  The rewrite of a push address comes only from the Agent's own
  profile now (``test_git_environment.py`` beside the production connectors).
- T17 partial group, kept and wider: no part of the daemon's own one-shot group arrives,
  not even a complete one.
- Gone: the daemon's ``SSH_AUTH_SOCK`` in the Agent (ruling of 2026-12-09: it stays out),
  the daemon's rewrite group in the Agent (only the Agent's own profile counts), and the
  granted model key, whose refusal has its own tests.

The daemon's own environment holds a foreign value for each of these names in every case.
An Agent whose identity nobody set commits under its own name, never as the user of the
computer (2026-11-04), and none of the three ways to start it is refused because of that.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent.runtime.tool_profile import AgentEmailDomain, AgentToolProfile
from tests.daemon.routing.presence.restart_world import World
from tests.daemon.routing.presence.test_asked_for_after_a_failed_restore import _not_restored
from tests.daemon.routing.presence.test_asked_for_after_a_failed_restore import make_world as make_world

NAME = "writer"
EMAIL = f"agent-{NAME}@{AgentEmailDomain}"
DEFAULT_TEA_LOGIN = AgentToolProfile("default", NAME, EMAIL).tea_login
FOREIGN = {
    "GIT_AUTHOR_NAME": "Computer User", "GIT_AUTHOR_EMAIL": "user@computer.invalid",
    "GIT_COMMITTER_NAME": "Computer User", "GIT_COMMITTER_EMAIL": "user@computer.invalid",
    "GIT_CONFIG_GLOBAL": "/computer/gitconfig", "GIT_SSH_COMMAND": "ssh -F /computer/ssh_config",
    "SSH_AUTH_SOCK": "/computer/agent.sock", "MOBE_TEA_LOGIN": "computer.invalid",
    "MOBE_TOOL_PROFILE_ID": "computer-profile", "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "url.https://computer.invalid/.insteadOf", "GIT_CONFIG_VALUE_0": "https://rewritten.invalid/",
}
TRIPLE = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")


@pytest.fixture(autouse=True)
def foreign_values(monkeypatch):
    for name, value in FOREIGN.items():
        monkeypatch.setenv(name, value)


def _restored(world: World) -> World:
    world.host_can_start = True
    world.restart_daemon(watch=True)
    assert world.running(), world.measure("the Agent was not restored")
    return world


def _handed_over(world: World) -> dict[str, str]:
    """The environment in the last request to start the Agent's program."""
    return [
        frame["params"]["env"] for host in world.hosts for frame in tuple(host.frames)
        if frame["method"] == "terminal.run" and frame["params"]["labels"].get("mobe.member") == world.member
    ][-1]


def _git(environment: dict[str, str], folder: Path, *command: str) -> str:
    return subprocess.run(["git", *command], cwd=folder, env=environment, check=True, capture_output=True, text=True,
                          timeout=60).stdout


def _commit(environment: dict[str, str], folder: Path) -> str:
    """A commit in a repository whose own settings name somebody else; who made it."""
    folder.mkdir()
    _git(environment, folder, "init", "-q")
    _git(environment, folder, "config", "user.name", "Repository User")
    _git(environment, folder, "config", "user.email", "repository@user.invalid")
    (folder / "note.txt").write_text("note\n", encoding="utf-8")
    _git(environment, folder, "add", "note.txt")
    _git(environment, folder, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "note")
    return _git(environment, folder, "log", "-1", "--format=%an|%ae|%cn|%ce").strip()


def _is_the_agents_own(environment: dict[str, str], home: Path) -> None:
    names = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
    assert [environment.get(name) for name in names] == [NAME, EMAIL, NAME, EMAIL]
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
    assert environment["MOBE_TEA_LOGIN"] == DEFAULT_TEA_LOGIN
    assert environment["MOBE_TOOL_PROFILE_ID"].startswith("agent-git-v1-")
    settings = Path(environment["GIT_CONFIG_GLOBAL"])
    assert settings.is_relative_to(home.resolve() / "agents" / "writer")
    assert EMAIL in settings.read_text(encoding="utf-8")


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_t17_a_terminal_gets_the_git_identity_of_its_agent(make_world, harness) -> None:
    world = _restored(make_world(harness))
    _is_the_agents_own(_handed_over(world), world.home)


@pytest.mark.parametrize("way", ["by hand", "by a message"])
def test_an_agent_whose_identity_was_never_set_starts_under_its_own_name(make_world, way) -> None:
    """The third way, the restore after a restart, is the case above."""
    world = _not_restored(make_world())
    answer = world.start_by_hand() if way == "by hand" else world.send("hello")
    assert answer["ok"] and world.wait(world.running), world.measure(way, answer=answer)
    _is_the_agents_own(_handed_over(world), world.home)


@pytest.mark.parametrize("group", ["complete", "partial"])
def test_t17_nothing_of_the_daemons_own_git_and_ssh_settings_arrives(make_world, monkeypatch, group) -> None:
    if group == "partial":
        monkeypatch.delenv("GIT_CONFIG_VALUE_0")
    environment = _handed_over(_restored(make_world()))
    assert not {"SSH_AUTH_SOCK", "GIT_SSH_COMMAND", *TRIPLE}.intersection(environment)
    assert not (set(FOREIGN.values()) - {"1"}).intersection(environment.values())
    assert environment["GIT_AUTHOR_NAME"] == NAME


def test_t17_commit_and_push_carry_the_agents_name_as_without_a_terminal(make_world, monkeypatch, tmp_path) -> None:
    """The name in the environment wins over the repository's own, for both ways to run an Agent.

    An Agent without a terminal got the complete environment, before it is narrowed for a terminal.
    """
    from mobe.core.runtime.harness.runtime import launcher

    complete, narrow = [], launcher.project_interactive_environment

    def noted(environment, **options):
        complete.append(dict(environment))
        return narrow(environment, **options)

    monkeypatch.setattr(launcher, "project_interactive_environment", noted)
    environment = _handed_over(_restored(make_world()))

    in_a_terminal = _commit(environment, tmp_path / "terminal")
    assert in_a_terminal == f"{NAME}|{EMAIL}|{NAME}|{EMAIL}"
    assert in_a_terminal == _commit(complete[-1], tmp_path / "headless")

    remote = tmp_path / "remote.git"
    _git(environment, tmp_path, "init", "-q", "--bare", str(remote))
    _git(environment, tmp_path / "terminal", "push", "-q", str(remote), "HEAD:refs/heads/main")
    assert _git(environment, remote, "log", "--all", "--format=%an|%ae|%cn|%ce").strip() == in_a_terminal


def test_t16_the_home_is_the_agents_own_and_the_users_files_stay(make_world, monkeypatch, tmp_path) -> None:
    user = tmp_path / "user"
    user.mkdir()
    settings = user / ".gitconfig"
    settings.write_text("[user]\n\tname = Computer User\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    world = _restored(make_world())
    environment = _handed_over(world)
    own = world.home.resolve() / "agents" / "writer"
    assert Path(environment["HOME"]) == own / "state" / "home"
    assert Path(environment["XDG_CONFIG_HOME"]).is_relative_to(own)
    assert settings.read_text(encoding="utf-8") == "[user]\n\tname = Computer User\n"
    assert [path.name for path in user.iterdir() if path.name == ".gitconfig"] == [".gitconfig"]
    _is_the_agents_own(environment, world.home)
