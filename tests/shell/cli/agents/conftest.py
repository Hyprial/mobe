"""Shared by the CLI tests that start a terminal Agent.

``mobe agent start`` without ``--headless`` goes to the background on Windows
(#2772). The tests that need the terminal path name this fixture; the package
exports a function called ``start``, so the module is imported by its name.
"""

from importlib import import_module

import pytest


@pytest.fixture
def terminal_agents(monkeypatch):
    start = import_module("mobe.cli.commands.agent.runtime.start")
    monkeypatch.setattr(start, "terminal_agents_supported", lambda: True)
