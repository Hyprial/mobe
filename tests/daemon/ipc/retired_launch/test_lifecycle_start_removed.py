"""The frozen launch methods folded into ``agent.start`` are gone.

Decision: hc-terminal-backend plan S9 items C and E (owner rulings 2026-12-09,
recorded in docs/design/hc-terminal-backend-plan-2026-11-27.md).
``lifecycle.start``, ``lifecycle.resume.preflight``, ``agent.start.preflight``
and ``agent.resume.restore`` were frozen legacy methods whose work now happens
inside the daemon's ``agent.start``; calls return ``METHOD_NOT_FOUND``.
``replaceInteractive`` only reached the daemon through ``lifecycle.start``, so
its switch branch and the compensation it alone used go with it: a mode switch
is ``agent stop`` followed by ``agent start --resume``.  The daemon keeps one
internal start funnel (``_ipc_lifecycle_start``) for ``agent.start``, the routine
coordinator and member handover.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.ipc.router import _IPC_STATS_METHODS
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.runtime._owned_applications import (
    owned_applications as owned_applications,
)

_REMOVED_METHODS = (
    "lifecycle.start",
    "lifecycle.resume.preflight",
    "agent.start.preflight",
    "agent.resume.restore",
)
_ROOT = Path(__file__).resolve().parents[4]


class _Harnesses:
    @staticmethod
    def status() -> tuple[object, ...]:
        return ()


class _Presence:
    @staticmethod
    def actor_online(_actor: str) -> bool:
        return False

    @staticmethod
    def online_actors() -> tuple[str, ...]:
        return ()

    @staticmethod
    def online_mailboxes() -> tuple[str, ...]:
        return ()


def _application(tmp_path: Path) -> DaemonApplication:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node",
        owner="owner",
        mobe_home=home,
        **daemon_dependencies(),
    )
    app._inbox = object()  # type: ignore[assignment]
    app._harnesses = _Harnesses()  # type: ignore[assignment]
    app._presence = _Presence()  # type: ignore[assignment]
    return app


def test_catalogs_and_baselines_drop_the_folded_launch_methods() -> None:
    names = set(METHOD_REGISTRY.names)
    baseline = json.loads(
        (_ROOT / "scripts/ci/legacy-method-baseline.json").read_text()
    )["methods"]
    for method in _REMOVED_METHODS:
        assert method not in names
        assert method not in MIGRATED_METHODS
        assert method not in _IPC_STATS_METHODS
        assert method not in baseline


@pytest.mark.parametrize("method", _REMOVED_METHODS)
def test_daemon_refuses_the_folded_launch_methods(tmp_path: Path, method: str) -> None:
    app = _application(tmp_path)
    params = {
        "lifecycle.start": {"provider": "pi", "name": "worker", "headless": False},
        "lifecycle.resume.preflight": {"provider": "pi", "name": "worker", "sessionRef": "s"},
        "agent.start.preflight": {"name": "worker", "harness": "pi"},
        "agent.resume.restore": {"name": "worker", "expected": {}, "replacement": {}},
    }[method]
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, params)
    assert raised.value.code == ipc_errors.METHOD_NOT_FOUND


def test_replace_interactive_switch_is_gone(tmp_path: Path) -> None:
    app = _application(tmp_path)
    assert not hasattr(DaemonApplication, "_compensate_replace")
    assert callable(getattr(app, "_ipc_lifecycle_start"))
    with pytest.raises(DaemonRequestError) as raised:
        app.handle("agent.start", {
            "name": "worker", "harness": "pi", "mode": "headless",
            "cwd": str(tmp_path), "replaceInteractive": True,
        })
    assert raised.value.code == ipc_errors.INVALID_ARGUMENT
