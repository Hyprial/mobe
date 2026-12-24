"""Whose word lets a Pi member terminal trust its folder.

Pi has no tool approval. ``--approve`` answers its only question, whether the folder is trusted.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi.interface import prepare_pi_terminal
from tests.daemon.harnesses.pi.configuration.launch_trust.test_terminal_launch import launch_inputs as launch_inputs


def test_without_a_typed_approval_the_launch_is_refused(launch_inputs):
    spec, kwargs = launch_inputs
    with pytest.raises(ValueError, match="requires explicit --approve trust"):
        prepare_pi_terminal(replace(spec, args=()), **kwargs)


def test_a_typed_approval_trusts_the_folder_as_today(launch_inputs):
    spec, kwargs = launch_inputs
    payload = json.loads(prepare_pi_terminal(spec, **kwargs).argv[-1])
    assert payload["projectTrusted"] is True
    assert payload["cwd"] == str(kwargs["cwd"].resolve())


def without_approval(spec):
    return replace(spec, args=tuple(arg for arg in spec.args if arg != "--approve"))


@pytest.fixture
def workspace(launch_inputs, monkeypatch):
    kwargs = launch_inputs[1]
    monkeypatch.setattr(Path, "home", staticmethod(lambda: kwargs["cwd"].parent / "someone"))
    return launch_inputs


@pytest.mark.parametrize("permissions", ["ask", "no-ask-any"])
def test_a_policy_gives_the_same_launch_as_a_typed_approval(workspace, permissions):
    spec, kwargs = workspace
    typed = prepare_pi_terminal(spec, **kwargs)
    untyped = without_approval(spec)
    launch = prepare_pi_terminal(untyped, permissions=permissions, mobe_workspace=True, **kwargs)
    assert (launch.argv, launch.environment) == (typed.argv, typed.environment)
    assert "--approve" not in untyped.args


def test_a_policy_never_trusts_more_than_the_workspace(workspace, monkeypatch):
    spec, kwargs = workspace
    spec = without_approval(spec)
    inner = kwargs["cwd"] / "inner"
    inner.mkdir()
    with pytest.raises(ValueError, match="limited to the member's workspace"):
        prepare_pi_terminal(spec, permissions="no-ask-any", **(kwargs | {"cwd": inner}))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: inner))
    with pytest.raises(ValueError, match="limited to the member's workspace"):
        prepare_pi_terminal(spec, permissions="no-ask-any", **kwargs)


@pytest.mark.parametrize("permissions", [None, "ask", "no-ask-any"])
def test_a_link_is_followed_once_and_named_only_under_a_policy(workspace, permissions):
    spec, kwargs = workspace
    link = kwargs["cwd"].parent / "link"
    link.symlink_to(kwargs["cwd"])
    launch = prepare_pi_terminal(spec, permissions=permissions, **(kwargs | {"cwd": link}))
    assert launch.cwd == (None if permissions is None else kwargs["cwd"].resolve())
    assert launch.argv == prepare_pi_terminal(spec, **kwargs).argv


@pytest.mark.parametrize("permissions", ["ask", "no-ask-any"])
def test_a_workspace_outside_git_starts_as_with_a_typed_approval(workspace, permissions):
    spec, kwargs = workspace
    roots = kwargs["context"].roots
    own = roots.workspace_root = roots.agent_home / "workspace"
    own.mkdir(mode=0o700)
    kwargs = kwargs | {"cwd": own}
    typed = prepare_pi_terminal(spec, **kwargs)
    for asked in (spec, without_approval(spec)):
        launch = prepare_pi_terminal(asked, permissions=permissions, mobe_workspace=True, **kwargs)
        assert (launch.argv, launch.cwd) == (typed.argv, own.resolve())
    link = own.parent / "link-to-workspace"
    link.symlink_to(own)
    linked = prepare_pi_terminal(
        without_approval(spec), permissions=permissions, mobe_workspace=True, **(kwargs | {"cwd": link}))
    assert (linked.argv, linked.cwd) == (typed.argv, own.resolve())


@pytest.mark.parametrize("permissions", ["ask", "no-ask-any"])
def test_only_the_agents_workspace_folder_is_mobes_workspace(workspace, permissions):
    spec, kwargs = workspace
    own, roots = kwargs["cwd"], kwargs["context"].roots
    beside, below, link = own.parent / "beside", own / "below", own.parent / "link"
    beside.mkdir()
    below.mkdir()
    link.symlink_to(own)

    def launch(cwd):
        return prepare_pi_terminal(spec, permissions=permissions, mobe_workspace=True, **(kwargs | {"cwd": cwd}))

    for cwd in (own, link):
        assert launch(cwd).cwd == own.resolve()
    for cwd in (beside, below, own.parent):
        with pytest.raises(ValueError, match="not made by mobe"):
            launch(cwd)
    roots.workspace_root = link
    for cwd in (own, link):
        with pytest.raises(ValueError, match="not made by mobe"):
            launch(cwd)
    assert prepare_pi_terminal(spec, mobe_workspace=True, **kwargs)


def test_a_narrowing_policy_is_refused(workspace):
    spec, kwargs = workspace
    with pytest.raises(ValueError, match="do not support"):
        prepare_pi_terminal(spec, permissions="no-ask-listed", **kwargs)


def test_asking_in_a_folder_the_user_named_is_refused_as_today(workspace):
    spec, kwargs = workspace
    with pytest.raises(ValueError, match="requires explicit --approve trust"):
        prepare_pi_terminal(without_approval(spec), permissions="ask", **kwargs)
    with pytest.raises(ValueError, match=r"Run: `mobe agent start pi .* -- --approve"):
        prepare_pi_terminal(without_approval(spec), permissions="ask", **kwargs)
    typed = prepare_pi_terminal(spec, permissions="ask", **kwargs)
    assert typed.argv == prepare_pi_terminal(spec, **kwargs).argv


@pytest.mark.parametrize("name", [".pi/settings.json", ".pi/extensions", ".agents/skills"])
def test_a_workspace_that_gains_project_files_loses_trust_at_the_next_launch(workspace, name):
    spec, kwargs = workspace
    spec = without_approval(spec)
    (kwargs["cwd"] / ".pi").mkdir()
    assert prepare_pi_terminal(spec, permissions="ask", mobe_workspace=True, **kwargs)
    (kwargs["cwd"] / name).mkdir(parents=True)
    with pytest.raises(ValueError, match="requires explicit --approve trust"):
        prepare_pi_terminal(spec, permissions="ask", mobe_workspace=True, **kwargs)
