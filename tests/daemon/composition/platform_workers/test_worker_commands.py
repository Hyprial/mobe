"""The platform worker roots start as the process command the daemon launches."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[5] / "src"


def _child_environment(home: Path) -> dict[str, str]:
    """What the launcher hands a worker: a pinned home, nothing of this test run."""

    environment = {
        name: value
        for name, value in os.environ.items()
        if name in {"PATH", "LANG", "LC_ALL"}
    }
    environment.update(
        {
            "HOME": str(home),
            "PYTHONPATH": str(SOURCE),
            "PYTHONDONTWRITEBYTECODE": "1",
            "MOBE_HOME": str(home),
        }
    )
    return environment


def _start(command: tuple[str, ...], home: Path) -> subprocess.CompletedProcess[str]:
    """Start the worker command the way the launcher does, without inherited fds."""

    return subprocess.run(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=_child_environment(home),
        close_fds=True,
        timeout=120,
    )


def test_whatsapp_worker_root_reaches_its_argument_check(tmp_path: Path) -> None:
    from mobe.core.app.composition.platform_workers.whatsapp import (
        WHATSAPP_WORKER_COMMAND,
    )

    assert WHATSAPP_WORKER_COMMAND == (
        sys.executable,
        "-P",
        "-m",
        "mobe.core.app.composition.platform_workers.whatsapp",
    )
    home = tmp_path / "home"
    home.mkdir()
    started = _start(WHATSAPP_WORKER_COMMAND, home)

    assert started.returncode == 2
    output = started.stdout
    assert "usage: mobe-adapter-worker" in output
    assert "error: the following arguments are required: --instance-id" in output
    assert "Traceback" not in output
    assert "No module named" not in output
    assert list(home.iterdir()) == []


def test_lark_worker_root_reaches_its_usage_check(tmp_path: Path) -> None:
    from mobe.core.app.composition.platform_workers.lark import LARK_WORKER_COMMAND

    assert LARK_WORKER_COMMAND == (
        sys.executable,
        "-P",
        "-m",
        "mobe.core.app.composition.platform_workers.lark",
    )
    home = tmp_path / "home"
    home.mkdir()
    started = _start(LARK_WORKER_COMMAND, home)

    assert started.returncode == 1
    output = started.stdout
    assert "usage: python -m mobe.core.app.composition.platform_workers.lark NAME" in output
    assert "Traceback" not in output
    assert "No module named" not in output
    assert list(home.iterdir()) == []


def test_lark_worker_root_hands_the_worker_its_app_collaborators(monkeypatch) -> None:
    from mobe.core.app.actor_custody import ActorHostCustody
    from mobe.core.app.composition.platform_workers import lark as root
    from mobe.core.domain.messaging.inbox.contracts.summary import summary_from_text

    calls: list[tuple[list[str] | None, dict[str, object]]] = []

    def capture(arguments: list[str] | None, **kwargs: object) -> int:
        calls.append((arguments, kwargs))
        return 0

    monkeypatch.setattr(root, "run", capture)

    assert root.main(["gateway-a"]) == 0
    [(arguments, kwargs)] = calls
    assert arguments == ["gateway-a"]
    assert sorted(kwargs) == ["alarms", "hosts", "summarize"]
    assert isinstance(kwargs["hosts"], ActorHostCustody)
    assert kwargs["alarms"] is root.LARK_WORKER_ALARMS
    assert kwargs["summarize"] is summary_from_text


def test_whatsapp_worker_root_hands_the_worker_the_tryx_factory(monkeypatch) -> None:
    from mobe.core.app.actor_custody import ActorHostCustody
    from mobe.core.app.composition.platform_workers import whatsapp as root
    from mobe.core.edge.adapters.platform.whatsapp.worker.tryx_driver import create_driver

    calls: list[tuple[list[str] | None, dict[str, object]]] = []

    def capture(arguments: list[str] | None, **kwargs: object) -> int:
        calls.append((arguments, kwargs))
        return 0

    monkeypatch.setattr(root, "run", capture)

    assert root.main(None) == 0
    [(arguments, kwargs)] = calls
    assert arguments is None
    assert sorted(kwargs) == ["factory", "hosts"]
    assert kwargs["factory"] is create_driver
    assert isinstance(kwargs["hosts"], ActorHostCustody)
