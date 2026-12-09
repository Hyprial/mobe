"""A routine coordinator starts only as a bound member (2026-12-09).

Decision: the routine names its coordinator's logical model in ``launch.model``.
The daemon creates the coordinator agent in-process, binds it through the model
configure service (not the transport method and its caller admission) and only
then starts it.  A routine without a logical model is refused with
``ROUTINE_COORDINATOR_UNAVAILABLE`` and the daemon no longer resolves the
``fast`` tier.  A tier launch is refused the same way until the tier to logical
model mapping lands (KP-391).
"""

from __future__ import annotations

from typing import Any

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    rig as rig,
)
from tests.support.model_binding import TEST_MODEL, install_gateway


def _routine(app: Any, launch: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "name": "selfdrive",
        "produces": f"agent:{app.owner}:{app.node_id}:coordinator",
        **({} if launch is None else {"launch": launch}),
    }


def _refused(app: Any, routine: dict[str, Any]) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as refused:
        app._ensure_routine_coordinator(routine, recovering=False)
    return refused.value


def _binding(app: Any) -> dict[str, Any] | None:
    from mobe.core.app.application.model_binding.configure.service import handle

    return handle(app, "status", {"name": "coordinator"})["binding"]


def test_a_routine_without_a_launch_is_refused_without_resolving_a_tier(
    rig: Any, monkeypatch
) -> None:
    app, launcher = rig
    install_gateway(app)
    tiers: list[str] = []
    monkeypatch.setattr(
        "mobe.core.domain.messaging.dispatch.matrix.resolve", tiers.append
    )

    error = _refused(app, _routine(app, None))

    assert error.code == "ROUTINE_COORDINATOR_UNAVAILABLE"
    assert tiers == []
    assert app.agents.get("coordinator") is None
    assert launcher.launches == []


def test_a_tier_launch_is_refused_until_tiers_map_to_logical_models(rig: Any) -> None:
    app, launcher = rig
    install_gateway(app, "gpt-test-luna")

    error = _refused(
        app,
        _routine(
            app,
            {
                "tier": "fast",
                "harness": "codex",
                "provider": None,
                "model": "gpt-test-luna",
                "args": [],
            },
        ),
    )

    assert error.code == "ROUTINE_COORDINATOR_UNAVAILABLE"
    assert app.agents.get("coordinator") is None
    assert launcher.launches == []


def test_a_launch_naming_a_model_vendor_is_refused(rig: Any) -> None:
    app, launcher = rig
    install_gateway(app)

    error = _refused(
        app,
        _routine(
            app,
            {
                "harness": "pi",
                "provider": "zai",
                "model": TEST_MODEL,
                "args": [],
            },
        ),
    )

    assert error.code == "ROUTINE_COORDINATOR_UNAVAILABLE"
    assert app.agents.get("coordinator") is None
    assert launcher.launches == []


def test_a_logical_model_launch_creates_binds_and_starts_the_coordinator(
    rig: Any,
) -> None:
    app, launcher = rig
    install_gateway(app)

    started = app._ensure_routine_coordinator(
        _routine(
            app,
            {
                "harness": "pi",
                "model": TEST_MODEL,
                "cwd": app.test_workspace,
                "args": [],
            },
        ),
        recovering=False,
    )

    assert started["actor"] == app.agents.require("coordinator").uri
    binding = _binding(app)
    assert binding is not None
    assert {
        key: binding["configuration"][key] for key in ("harness", "mode", "model")
    } == {
        "harness": "pi",
        "mode": "headless",
        "model": TEST_MODEL,
    }
    assert len(launcher.launches) == 1


def test_an_unbindable_model_is_refused_and_a_later_pass_binds_the_same_agent(
    rig: Any,
) -> None:
    app, launcher = rig
    gateway = install_gateway(app)
    routine = _routine(
        app,
        {
            "harness": "pi",
            "model": "group/later",
            "cwd": app.test_workspace,
            "args": [],
        },
    )

    error = _refused(app, routine)

    assert error.code == "ROUTINE_COORDINATOR_UNAVAILABLE"
    assert launcher.launches == []
    gateway.models = (*gateway.models, "group/later")
    app._ensure_routine_coordinator(routine, recovering=True)
    assert _binding(app)["configuration"]["model"] == "group/later"
    assert len(launcher.launches) == 1


def _rows(app: Any, name: str) -> list[dict[str, Any]]:
    listed = app.handle("agent.list", {})["agents"]
    shown = app.handle("ps", {})["agents"]
    return [
        next(row for row in rows if row["actor"] == name) for rows in (listed, shown)
    ]


def test_a_coordinator_left_unbound_shows_unbound_in_agent_list_and_ps(
    rig: Any,
) -> None:
    app, _launcher = rig
    gateway = install_gateway(app)
    routine = _routine(
        app,
        {
            "harness": "pi",
            "model": "group/later",
            "cwd": app.test_workspace,
            "args": [],
        },
    )

    _refused(app, routine)

    for row in _rows(app, "coordinator"):
        assert row["modelConfiguration"] == {"state": "unbound", "binding": None}
    gateway.models = (*gateway.models, "group/later")
    app._ensure_routine_coordinator(routine, recovering=True)
    for row in _rows(app, "coordinator"):
        configuration = row["modelConfiguration"]
        assert configuration["state"] == "configured"
        assert configuration["binding"]["configuration"]["model"] == "group/later"
        assert configuration["binding"] == _binding(app)
