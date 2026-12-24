"""Isolated daemon fixture for the P2 config rebind recovery suites."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.terminals.connector import MemberTerminalConnector

from .config_rebind_support import (
    StubPiProcess,
    close_application,
    new_application,
)


@pytest.fixture
def application(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    StubPiProcess.instances = []
    monkeypatch.setattr(MemberTerminalConnector, "__call__", lambda connector, spec, channel, *_launch: StubPiProcess(
        spec, worker_channel=channel, runtime_launch_custody=connector.app._agent_runtime_launch_custody))
    app = new_application(tmp_path)
    try:
        yield app
    finally:
        close_application(app)
