"""A start says when new messages will not wake the Agent (#2874).

Claude in a terminal that is bound to a Magpie model is not woken by new messages (KP-478). The daemon only says so in
the ``warnings`` of the start; how messages are delivered does not change. The home is short because the socket of the
terminal host must fit the local limit, see ``test_unified_agent_start.py``. A binding is written straight to the store,
so the check that the Agent's cell agrees with it is left out here; ``model_binding/test_admission.py`` covers it.
"""

import shutil
from types import SimpleNamespace

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.agent.interface import logical_configuration
from mobe.kernel import DaemonRequestError
from tests.daemon.desired_state.bindings.test_transactions import candidate
from tests.daemon.ipc.contracts.agent.inventory.enumeration import _application

NOTICE = (
    "This Agent runs in a terminal with a Magpie model, so new messages do not wake it by themselves: "
    "type in the terminal. To receive messages automatically, run it in the background."
)


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start terminal Agents, which Windows refuses first (#2772)."""

    admission = "mobe.core.app.application.model_binding.admission"
    monkeypatch.setattr(f"{admission}.terminal_agents_supported", lambda: True)
    monkeypatch.setattr(f"{admission}.validate_cell", lambda *args: None)


@pytest.fixture
def app(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: f"/fake/{name}")
    instance = _application(tmp_path_factory.mktemp("hc"))
    try:
        yield instance
    finally:
        instance._close()
        instance._close_home_lease()


def _bind(app, agent, configuration):
    store = app.desired_state.model_binding_store
    prepared = store.prepare(agent.agent_id, agent.uri, "op-1", 0, configuration)
    store.finalize(agent.agent_id, agent.uri, "op-1", prepared.request_digest, 0)


def _start(app, monkeypatch, *, harness="claude", mode="interactive", magpie=True, warnings=()):
    agent = app.agents.create("worker")
    if magpie:
        selection = {"model": "group/work", "harness": harness, "mode": mode}
        _bind(app, agent, logical_configuration(agent.uri, selection).to_json())
        app.model_provider = SimpleNamespace(list_models=lambda *, start: ("group/work",))
    launches = []
    monkeypatch.setattr(
        app, "_ipc_lifecycle_start",
        lambda method, params, **fence: launches.append(params) or {"warnings": list(warnings)},
    )
    result = METHOD_REGISTRY.invoke(app, "agent.start", {"name": "worker", "harness": harness, "mode": mode})
    assert result["ok"] and len(launches) == 1
    assert launches[0]["headless"] is (mode == "headless")
    assert ("modelBinding" in launches[0]) is magpie
    return result.get("warnings", [])


def test_claude_in_a_terminal_with_a_magpie_model_says_it_is_not_woken(app, monkeypatch):
    assert _start(app, monkeypatch) == [NOTICE]


def test_the_notice_comes_after_the_other_warnings(app, monkeypatch):
    assert _start(app, monkeypatch, warnings=("another warning",)) == ["another warning", NOTICE]


@pytest.mark.parametrize("case", [
    {"harness": "codex"},
    {"harness": "pi"},
    {"magpie": False},
    {"mode": "headless"},
], ids=["codex", "pi", "claude-without-a-model", "claude-in-the-background"])
def test_other_starts_say_nothing(app, monkeypatch, case):
    assert _start(app, monkeypatch, **case) == []


@pytest.mark.parametrize("older", [
    candidate(),
    {**{key: value for key, value in candidate().items() if key not in {"connectionRef", "configRevision"}},
     "authKind": "native", "nativeAuthRef": "native-1"},
], ids=["connection", "native"])
def test_an_older_kind_of_binding_never_starts_claude_in_a_terminal(app, monkeypatch, older):
    agent = app.agents.create("worker")
    _bind(app, agent, {**older, "harness": "claude", "mode": "interactive"})
    launches = []
    monkeypatch.setattr(app, "_ipc_lifecycle_start", lambda *args, **fence: launches.append(args) or {})
    with pytest.raises(DaemonRequestError):
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "worker", "harness": "claude", "mode": "interactive"})
    assert launches == []
