"""The published ``session.turn.refresh`` is gone; members refresh privately.

Decision: hc-terminal-backend plan S9 item B (owner ruling 2026-12-09,
recorded in docs/design/hc-terminal-backend-plan-2026-11-27.md).  Since the
interactive session table left with layer F, the published refresh only
fenced, validated and refused.  It is retired without a shim; interactive
carriers report through the private ``agent.member.turn.refresh`` on their
member relay, whose params and result keep the shape they had when they were
borrowed from the retired declaration.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.ipc.router import _IPC_STATS_METHODS
from mobe.core.edge.api.request_catalog.agent.member import REPORT_REGISTRY
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.runtime._owned_applications import (
    owned_applications as owned_applications,
)

_METHOD = "session.turn.refresh"
_ROOT = Path(__file__).resolve().parents[4]


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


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


def test_catalogs_and_contract_drop_session_turn_refresh() -> None:
    baseline = json.loads(
        (_ROOT / "scripts/ci/legacy-method-baseline.json").read_text()
    )["methods"]
    openapi = (_ROOT / "contract/daemon-request/openapi.json").read_text()
    assert _METHOD not in set(METHOD_REGISTRY.names)
    assert _METHOD not in MIGRATED_METHODS
    assert _METHOD not in _IPC_STATS_METHODS
    assert _METHOD not in baseline
    assert f'"{_METHOD}"' not in openapi
    assert not hasattr(DaemonApplication, "_ipc_session_turn_refresh")


def test_daemon_refuses_session_turn_refresh(tmp_path: Path) -> None:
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
        "actor": "agent:writer@node",
        "sessionRef": "ref",
        "schemaVersion": 1,
        "producerEpoch": "producer",
        "seq": 0,
        "openRuns": [],
        "capabilities": {
            "wholeSessionTurns": True,
            "preparation": False,
            "permissionWait": False,
            "producerActivity": False,
        },
    }
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(_METHOD, params)
    assert raised.value.code == ipc_errors.METHOD_NOT_FOUND


def test_member_turn_refresh_keeps_its_shape() -> None:
    bound = REPORT_REGISTRY.get("agent.member.turn.refresh")
    spec = getattr(bound, "spec", bound)
    params = _thaw(spec.params_schema)
    result = _thaw(spec.result_schema)
    assert set(params["properties"]) == {
        "actor", "member", "sessionRef", "producerEpoch",
        "daemonEpoch", "schemaVersion", "seq", "openRuns", "capabilities",
    }
    assert params["properties"]["openRuns"]["maxItems"] == 64
    assert params["properties"]["openRuns"]["items"]["required"] == ["reportId", "phase"]
    assert params["properties"]["capabilities"]["required"] == [
        "wholeSessionTurns", "preparation", "permissionWait", "producerActivity",
    ]
    assert result["required"] == [
        "ok", "schemaVersion", "refreshedAtMs", "applied",
        "resyncCleared", "observationGapCleared", "rejectionReason",
    ]
    assert result["properties"]["rejectionReason"]["enum"] == [
        None, "retired_producer", "producer_history_exhausted",
        "stale_sequence", "mount_unavailable", "stale_daemon_epoch",
    ]
