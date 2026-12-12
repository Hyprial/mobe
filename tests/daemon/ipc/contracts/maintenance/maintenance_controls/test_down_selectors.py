"""B6a ``down`` selector, absent-target, and internal ``keep_intent`` tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors

from .support import (
    FakeLarkClient,
    _close_test_applications as _close_test_applications,
    isolated_app,
    seed_adapter,
    seed_headless_agent,
)


@pytest.mark.parametrize(
    "selector",
    ["name", "name_uri", "agent_id", "id_uri", "provider_prefix"],
)
def test_serving_down_selects_agent_by_every_supported_target_form(
    tmp_path: Path, selector: str
) -> None:
    app, manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")
    agent = app.agents.require("foo")
    target = {
        "name": "foo",
        "name_uri": agent.uri,
        "agent_id": agent.agent_id,
        "id_uri": f"agent:{app.owner}:{app.node_id}:{agent.agent_id}",
        "provider_prefix": "pi:foo",
    }[selector]

    result = app.handle("down", {"target": target})

    assert result == {"ok": True, "removed": ["pi:foo"]}
    assert app.desired_state.load().harnesses == ()
    assert app._agent_liveness.binding(agent.uri) is None
    assert len(manager.operations) == 1
    assert manager.operations[0].target.keep_intent is False


def test_serving_down_provider_selector_filters_harnesses_and_prefixed_targets(
    tmp_path: Path,
) -> None:
    app, manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")
    seed_headless_agent(app, "claude", "bar")

    wrong_provider = app.handle("down", {"target": "foo", "provider": "claude"})
    prefixed_with_provider = app.handle("down", {"target": "pi:foo", "provider": "pi"})
    assert wrong_provider == {"ok": True, "removed": []}
    assert prefixed_with_provider == {"ok": True, "removed": []}
    assert [spec.name for spec in app.desired_state.load().harnesses] == ["bar", "foo"]
    assert manager.operations == []

    matched = app.handle("down", {"target": "foo", "provider": "pi"})
    assert matched == {"ok": True, "removed": ["pi:foo"]}
    assert [spec.name for spec in app.desired_state.load().harnesses] == ["bar"]


@pytest.mark.parametrize(
    "params",
    [
        {"target": "main"},
        {"target": "lark:main"},
        {"target": "main", "provider": "lark"},
        {"target": "main", "agentsOnly": False},
        {"target": "main", "agentsOnly": 1},
        {"target": "main", "agentsOnly": "true"},
        {"target": "main", "agentsOnly": None},
    ],
    ids=[
        "name",
        "prefixed",
        "provider-lark",
        "agents-only-false",
        "agents-only-int",
        "agents-only-str",
        "agents-only-none",
    ],
)
def test_serving_down_adapter_selectors_keep_handler_owned_agents_only_rule(
    tmp_path: Path, params: dict[str, Any]
) -> None:
    lark = FakeLarkClient()
    app, manager = isolated_app(tmp_path, lark_client=lark)
    seed_adapter(app, "main")
    seed_headless_agent(app, "pi", "foo")

    result = app.handle("down", params)

    assert result == {"ok": True, "removed": ["lark:main"]}
    assert lark.stopped == ["main"]
    assert manager.operations == []


def test_serving_down_agents_only_true_skips_adapter_and_missing_client_skips_release(
    tmp_path: Path,
) -> None:
    lark = FakeLarkClient()
    app, _manager = isolated_app(tmp_path, lark_client=lark)
    seed_adapter(app, "main")

    skipped = app.handle("down", {"target": "main", "agentsOnly": True})
    assert skipped == {"ok": True, "removed": []}
    assert lark.stopped == []

    app._lark_client = None
    app.agents.create("main")
    uri = app.agents.uri_for("main")
    app._bind_agent(
        uri, harness="pi", runtime="headless", session_id=None, cwd=str(tmp_path)
    )

    no_client = app.handle("down", {"target": "main"})
    assert no_client == {"ok": True, "removed": []}
    assert app._agent_liveness.binding(uri) is not None


def test_serving_down_all_selector_orders_adapters_before_harnesses_and_retires_containers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lark = FakeLarkClient()
    app, manager = isolated_app(tmp_path, lark_client=lark)
    seed_adapter(app, "main")
    seed_headless_agent(app, "pi", "foo")
    seed_headless_agent(app, "claude", "box", containerized=True)
    retired: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app,
        "_retire_container_artifacts",
        lambda harness, name: retired.append((harness, name)) or [],
    )

    result = app.handle("down", {"all": True, "target": ""})

    assert result == {"ok": True, "removed": ["lark:main", "claude:box", "pi:foo"]}
    assert lark.stopped == ["main"]
    assert retired == [("claude", "box")]
    assert [op.target.agent_name for op in manager.operations] == ["box", "foo"]


def test_serving_down_all_with_agents_only_skips_adapters_and_non_true_all_needs_target(
    tmp_path: Path,
) -> None:
    lark = FakeLarkClient()
    app, _manager = isolated_app(tmp_path, lark_client=lark)
    seed_adapter(app, "main")
    seed_headless_agent(app, "pi", "foo")

    result = app.handle("down", {"all": True, "agentsOnly": True})
    assert result == {"ok": True, "removed": ["pi:foo"]}
    assert lark.stopped == []

    for non_true_all in (False, 1, "true", None):
        with pytest.raises(DaemonRequestError) as caught:
            app.handle("down", {"all": non_true_all})
        assert caught.value.code == ipc_errors.INVALID_ARGUMENT
        assert str(caught.value) == "target must be a non-empty string"


def test_serving_down_absent_targets_and_stranded_binding_release(
    tmp_path: Path,
) -> None:
    app, _manager = isolated_app(tmp_path)
    assert app.handle("down", {"target": "ghost"}) == {"ok": True, "removed": []}

    agent = app.agents.create("stranded")
    app._bind_agent(
        agent.uri, harness="pi", runtime="headless", session_id=None, cwd=str(tmp_path)
    )

    adapter_filtered = app.handle(
        "down", {"target": agent.agent_id, "provider": "lark"}
    )
    assert adapter_filtered == {"ok": True, "removed": []}
    assert app._agent_liveness.binding(agent.uri) is not None

    released = app.handle("down", {"target": agent.agent_id})
    assert released == {"ok": True, "removed": []}
    assert app._agent_liveness.binding(agent.uri) is None


def test_internal_keep_intent_is_honored_on_targeted_call_and_inaccessible_over_ipc(
    tmp_path: Path,
) -> None:
    app, manager = isolated_app(tmp_path)
    seed_headless_agent(app, "pi", "foo")

    kept = app._ipc_down(
        {"target": "foo", "provider": "pi", "agentsOnly": True},
        keep_intent=True,
    )
    assert kept == {"ok": True, "removed": ["pi:foo"]}
    assert manager.operations[-1].target.keep_intent is True
    assert [spec.name for spec in app.desired_state.load().harnesses] == ["foo"]

    wire_result = app.handle(
        "down",
        {"target": "foo", "keep_intent": True, "keepIntent": True},
    )
    assert wire_result == {"ok": True, "removed": ["pi:foo"]}
    assert manager.operations[-1].target.keep_intent is False
    assert app.desired_state.load().harnesses == ()

    seed_headless_agent(app, "pi", "bar")
    all_result = app._ipc_down({"all": True}, keep_intent=True)
    assert all_result == {"ok": True, "removed": ["pi:bar"]}
    assert manager.operations[-1].target.keep_intent is False
    assert app.desired_state.load().harnesses == ()


def test_registry_down_replicates_selectors_absent_targets_and_wire_keep_intent(
    tmp_path: Path,
) -> None:
    lark = FakeLarkClient()
    app, manager = isolated_app(tmp_path, lark_client=lark)
    seed_adapter(app, "main")
    seed_headless_agent(app, "pi", "foo")
    seed_headless_agent(app, "claude", "bar")

    assert METHOD_REGISTRY.invoke(
        app,
        "down",
        {
            "target": "foo",
            "provider": "pi",
            "keep_intent": True,
            "keepIntent": True,
            "legacyExtension": 1,
        },
    ) == {"ok": True, "removed": ["pi:foo"]}
    assert manager.operations[-1].target.keep_intent is False

    assert METHOD_REGISTRY.invoke(
        app, "down", {"target": "main", "provider": "lark"}
    ) == {"ok": True, "removed": ["lark:main"]}
    assert lark.stopped == ["main"]

    assert METHOD_REGISTRY.invoke(
        app, "down", {"all": True, "agentsOnly": True}
    ) == {"ok": True, "removed": ["claude:bar"]}

    assert METHOD_REGISTRY.invoke(app, "down", {"target": "absent"}) == {
        "ok": True,
        "removed": [],
    }
