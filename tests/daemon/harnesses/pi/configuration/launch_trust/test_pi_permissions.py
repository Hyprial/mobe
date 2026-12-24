"""Whose word lets a Pi member terminal trust its folder.

Pi has no tool approval. ``--approve`` answers its only question, whether the folder is trusted.
"""

import json
from dataclasses import replace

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
