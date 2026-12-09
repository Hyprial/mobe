"""The external runtime-launch lease methods are gone from every surface.

Decision: hc-terminal-backend plan S9 item D (owner ruling 2026-12-09, recorded
in docs/design/hc-terminal-backend-plan-2026-11-27.md).  ``mobe agent start``
sends ``agent.start`` and the daemon starts interactive members in
daemon-managed terminals, so the CLI front launchers and the plaintext
``secretEnvironment`` handover they used are deleted together with
``agent.runtime-launch.acquire``, ``.custody`` and ``.release``.  The
daemon-internal launch custody used by headless workers and the terminal
connectors stays.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.cli.commands.common.services import CliServices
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
    "agent.runtime-launch.acquire",
    "agent.runtime-launch.custody",
    "agent.runtime-launch.release",
)
_REMOVED_LAUNCHERS = (
    ("mobe.cli.commands.agent.runtime.claude", "_start_interactive_claude"),
    ("mobe.cli.commands.agent.runtime.sessions", "_start_interactive_pi"),
    ("mobe.cli.commands.agent.runtime.sessions", "_start_interactive_codex"),
    ("mobe.cli.commands.agent.runtime.interactive", "_runtime_launch_custody"),
    ("mobe.cli.commands.agent.runtime.interactive", "_runtime_context_projection"),
    ("mobe.cli.commands.agent.runtime.interactive", "_runtime_context_environment"),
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


def test_catalogs_and_baselines_drop_runtime_launch_methods() -> None:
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
def test_daemon_refuses_runtime_launch_methods(tmp_path: Path, method: str) -> None:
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
    params = {
        "agent.runtime-launch.acquire": {"launchToken": "token"},
        "agent.runtime-launch.custody": {},
        "agent.runtime-launch.release": {"operationId": "op", "leaseToken": "lease"},
    }[method]
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, params)
    assert raised.value.code == ipc_errors.METHOD_NOT_FOUND
    assert callable(getattr(app, "_agent_runtime_launch_custody"))


def test_cli_front_launchers_and_their_wiring_are_gone() -> None:
    import importlib

    for module_name, symbol in _REMOVED_LAUNCHERS:
        module = importlib.import_module(module_name)
        assert not hasattr(module, symbol), (module_name, symbol)
        assert symbol not in CliServices.__dataclass_fields__
