"""Handler and producer tests for the edge.api agent port (#1357, #1414).

These cover who produces each member, what each handler forwards, the snapshot
member that replaces a private read in ``agent.rename``, and the member names
that the own-member effects look up by string.
"""

from __future__ import annotations

import ast
import inspect
from contextlib import contextmanager
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.actors.agents_registry import _AgentsRegistryMixin
from mobe.core.app.composition.cells.own_member import effects
from mobe.core.edge.api.ports import AgentPort
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.application_port import FakeAgentPort

_RENAMED = {
    "_handle_agent": "agent_request",
    "_handle_agent_create_with_default": "create_agent_with_default",
    "_handle_agent_migration": "agent_migration_request",
    "_handle_agent_provider_request": "agent_credential_request",
    "_attach_agent": "attach_agent",
    "_detach_agent": "detach_agent",
    "_ipc_agent_cell_get": "agent_cell_get",
    "_ipc_agent_cell_update": "agent_cell_update",
    "_ipc_agent_start": "start_agent",
    "_ipc_agent_tui_attach": "agent_tui_attach",
    "_ipc_down": "lifecycle_down",
    "_agent_status_json": "agent_status_json",
}


def test_the_port_members_replace_the_private_names() -> None:
    assert isinstance(FakeAgentPort(), AgentPort)
    for old, new in _RENAMED.items():
        assert callable(getattr(DaemonApplication, new))
        assert not hasattr(DaemonApplication, old)


@pytest.mark.parametrize(
    ("method", "params", "member", "args", "kwargs"),
    [
        ("agent.list", {"x": 1}, "agent_request", ("agent.list", {"x": 1}), {}),
        ("agent.resolve", {"x": 1}, "agent_request", ("agent.resolve", {"x": 1}), {}),
        ("agent.get", {"x": 1}, "agent_request", ("agent.get", {"x": 1}), {}),
        ("agent.create", {"name": "a"}, "create_agent_with_default", ({"name": "a"},), {}),
        ("agent.start", {"name": "a"}, "start_agent", ({"name": "a"},), {}),
        ("agent.stop", {"name": "a"}, "lifecycle_down", ({"target": "a", "all": False, "agentsOnly": True},), {}),
        ("down", {"all": True}, "lifecycle_down", ({"all": True},), {}),
        ("agent.attach", {"name": "a"}, "attach_agent", ("a",), {}),
        ("agent.detach", {"name": "a"}, "detach_agent", ("a",), {}),
        ("agent.cell.get", {"x": 1}, "agent_cell_get", ({"x": 1},), {"trusted_message_origin": "ipc"}),
        ("agent.cell.update", {"x": 1}, "agent_cell_update", ({"x": 1},), {"trusted_message_origin": "ipc"}),
        ("agent.org.list", {"name": "a"}, "agent_org_listing", ({"name": "a"},), {"listed": None}),
        ("agent.org.add", {"name": "a", "org": "Org"}, "agent_org_listing", ({"name": "a", "org": "Org"},), {"listed": True}),
        ("agent.org.remove", {"name": "a", "org": "Org"}, "agent_org_listing", ({"name": "a", "org": "Org"},), {"listed": False}),
        ("agent.provider.default", {"x": 1}, "agent_credential_request", ("agent.provider.default", {"x": 1}), {"trusted_message_origin": "ipc"}),
        ("agent.provider.login", {"x": 1}, "agent_credential_request", ("agent.provider.login", {"x": 1}), {"trusted_message_origin": "ipc"}),
        ("agent.config.rebind", {"x": 1}, "agent_migration_request", ("agent.config.rebind", {"x": 1}), {}),
    ],
)
def test_the_handler_only_calls_its_port_member(method, params, member, args, kwargs) -> None:
    calls: list[tuple[Any, ...]] = []
    result = {"ok": True}

    def record(self, *a, **k):
        calls.append((a, k))
        return result

    port = type("Port", (FakeAgentPort,), {member: record})()
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    assert binding.handler(port, params, trusted_message_origin="ipc") == result
    assert calls == [(args, kwargs)]


@pytest.mark.parametrize(
    ("method", "params", "member", "argument"),
    [
        ("agent.destroy.preview", {"name": "a"}, "agent_destroy_preview", "a"),
        ("agent.destroy", {"operationId": "preview-1"}, "agent_destroy", {"operationId": "preview-1"}),
    ],
)
def test_destroy_handler_forwards_confirmation_context(method, params, member, argument) -> None:
    calls = []
    result = {"ok": True}

    class Directory:
        def get(self, name):
            return None

    class Port(FakeAgentPort):
        @property
        def agents(self):
            return Directory()

    def record(self, spec, value, *, caller, session):
        calls.append((spec, value, caller, session))
        return result

    port = type("Port", (Port,), {member: record})()
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    assert {"owner", "epoch"} <= set(vars(AgentPort))
    assert binding.preauthorize is not None
    binding.preauthorize(port, params, trusted_message_origin="ipc")
    assert binding.handler(port, params, trusted_message_origin="ipc") is result
    assert calls == [(binding.spec, argument, "user:owner", "ipc:epoch")]


def test_the_rename_handler_answers_with_the_snapshot_status() -> None:
    calls: list[tuple[Any, ...]] = []

    class Directory:
        def get(self, actor):
            calls.append(("get", actor))
            return None

        def rename(self, actor, display_name):
            calls.append(("rename", actor, display_name))
            return "renamed"

    class Port(FakeAgentPort):
        agents = Directory()

        def renamed_agent_status(self, agent):
            calls.append(("status", agent))
            return {"name": agent}

    binding = METHOD_REGISTRY.get("agent.rename")
    assert binding is not None
    result = binding.handler(Port(), {"name": "a", "displayName": "b"}, trusted_message_origin="ipc")
    assert result == {"ok": True, "agent": {"name": "renamed"}}
    assert calls == [("get", "a"), ("rename", "a", "b"), ("status", "renamed")]


def test_the_renamed_status_is_built_inside_the_worker_snapshot() -> None:
    events: list[str] = []

    class App(_AgentsRegistryMixin):
        @contextmanager
        def _worker_status_snapshot(self):
            events.append("enter")
            yield
            events.append("exit")

        def agent_status_json(self, agent):
            events.append(agent)
            return {"name": agent}

    assert object.__new__(App).renamed_agent_status("a") == {"name": "a"}
    assert events == ["enter", "a", "exit"]


def test_the_own_member_effects_look_up_names_the_application_defines() -> None:
    tree = ast.parse(inspect.getsource(effects))
    names = {
        node.args[1].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and ast.unparse(node.args[0]) == "self._app"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value.endswith(("lifecycle_start", "down"))
    }
    assert names == {"_ipc_lifecycle_start", "lifecycle_down"}
    assert all(callable(getattr(DaemonApplication, name, None)) for name in names)
