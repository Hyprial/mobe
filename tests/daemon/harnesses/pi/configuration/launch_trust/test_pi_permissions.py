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


@pytest.fixture
def workspace(launch_inputs, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: launch_inputs[1]["cwd"].parent / "someone"))
    return launch_inputs


@pytest.mark.parametrize("permissions", ["ask", "no-ask-any"])
def test_a_policy_gives_the_same_launch_as_a_typed_approval(workspace, permissions):
    spec, kwargs = workspace
    typed = prepare_pi_terminal(spec, **kwargs)
    untyped = replace(spec, args=tuple(arg for arg in spec.args if arg != "--approve"))
    launch = prepare_pi_terminal(untyped, permissions=permissions, **kwargs)
    assert (launch.argv, launch.environment) == (typed.argv, typed.environment)
    assert "--approve" not in untyped.args


def test_a_policy_never_trusts_more_than_the_workspace(workspace, monkeypatch):
    spec, kwargs = workspace
    spec = replace(spec, args=())
    inner = kwargs["cwd"] / "inner"
    inner.mkdir()
    with pytest.raises(ValueError, match="limited to the member's workspace"):
        prepare_pi_terminal(spec, permissions="ask", **(kwargs | {"cwd": inner}))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: inner))
    with pytest.raises(ValueError, match="limited to the member's workspace"):
        prepare_pi_terminal(spec, permissions="ask", **kwargs)


def test_a_narrowing_policy_is_refused(workspace):
    spec, kwargs = workspace
    with pytest.raises(ValueError, match="do not support"):
        prepare_pi_terminal(spec, permissions="no-ask-listed", **kwargs)
