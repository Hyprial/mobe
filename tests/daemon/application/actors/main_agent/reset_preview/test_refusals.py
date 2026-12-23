"""``agent.reset`` refuses before it changes anything (#1741).

Every condition that would make a later step fail and can be known up front is
checked first.  A refusal states the reason, leaves the runtime, the launch
settings, the stored model bindings and the cell as they were, sends no agents
frame, and keeps the confirmed ``operationId`` usable once the cause is fixed.
"""

from __future__ import annotations

import os

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.agent_directory.support import directory
from tests.daemon.application.actors.main_agent.test_reset import (
    app as app,
    call,
    configured,
    golden_daemon as golden_daemon,
)

posix_modes = pytest.mark.skipif(os.name == "nt", reason="POSIX directory modes")


def cell_settings(app, name):
    """What reset clears in the cell; the background reconcile may add tool policy meanwhile."""

    cell = call(app, "agent.cell.get", {"name": name})["cell"]
    details = cell["params"]["cell.members"]
    return cell["members"], cell["params"]["cell.entry"], {
        ref: (detail.get("kind"), detail.get("model")) for ref, detail in details.items()
    }


def workspace_of(app, name):
    return app.agents.resolve_workspace_path(name)


def open_workspace(app, name, _monkeypatch):
    os.makedirs(workspace_of(app, name), exist_ok=True)
    os.chmod(workspace_of(app, name), 0o755)
    return lambda: os.chmod(workspace_of(app, name), 0o700)


def foreign_git_marker(app, name, _monkeypatch):
    workspace = workspace_of(app, name)
    app._agent_session_domains.agent.prepare_workspace(name)
    os.rename(os.path.join(workspace, ".git"), os.path.join(workspace, "saved"))
    marker = os.path.join(workspace, ".git")
    with open(marker, "w", encoding="utf-8") as stream:
        stream.write("not a repository\n")

    def repair():
        os.remove(marker)
        os.rename(os.path.join(workspace, "saved"), marker)

    return repair


def unreachable_org_source(app, _name, monkeypatch):
    original = app._require_orgfs_runtime

    def unavailable():
        raise RuntimeError("source offline")

    monkeypatch.setattr(app, "_require_orgfs_runtime", unavailable)
    return lambda: monkeypatch.setattr(app, "_require_orgfs_runtime", original)


def connection_to_a_removed_member(app, name, _monkeypatch):
    def write(connections):
        cell = call(app, "agent.cell.get", {"name": name})["cell"]
        params = {key: value for key, value in cell["params"].items() if key != "cell.connections"}
        if connections:
            params["cell.connections"] = connections
        call(app, "agent.cell.update", {
            "name": name, "expectedRevision": cell["revision"], "params": params,
        })

    ref = app.agents.require(name).uri
    write([{"from": ref, "on": "done", "to": name + "-codex"}])
    return lambda: write([])


REFUSALS = [
    pytest.param(open_workspace, "AGENT_HOME_ACCESS_FAILED", ("workspace is not a private directory", "daemon log"),
                 id="workspace-mode", marks=posix_modes),
    pytest.param(foreign_git_marker, "AGENT_HOME_ACCESS_FAILED", ("workspace cannot be version-controlled", "daemon log"), id="workspace-git"),
    pytest.param(unreachable_org_source, "ORG_SOURCE_UNREACHABLE", ("source offline",), id="org-source"),
    pytest.param(connection_to_a_removed_member, "INVALID_ARGUMENT", ("invalid cell structure",),
                 id="cell-connections"),
]


@pytest.mark.parametrize(("break_it", "code", "reasons"), REFUSALS)
def test_a_predictable_failure_is_refused_before_any_change(app, monkeypatch, break_it, code, reasons):
    configured(app, "worker")
    repair = break_it(app, "worker", monkeypatch)
    agent = app.agents.require("worker")
    cell = cell_settings(app, "worker")
    launches = app.desired_state.load()
    touched = []
    stop, store = app._stop_agent_runtime, app.desired_state.model_binding_store
    clear = store.clear_agent_bindings
    monkeypatch.setattr(app, "_stop_agent_runtime",
                        lambda actor, keep: touched.append("stop") or stop(actor, keep=keep))
    monkeypatch.setattr(store, "clear_agent_bindings",
                        lambda agent_id: touched.append("bindings") or clear(agent_id), raising=False)
    with directory(app) as frames:
        params = {"operationId": call(app, "agent.reset.preview", {"name": "worker"})["operationId"]}
        with pytest.raises(DaemonRequestError) as caught:
            call(app, "agent.reset", params)
        assert frames.count() == 0
    assert caught.value.code == code
    assert "nothing was changed" in str(caught.value)
    for reason in reasons:
        assert reason in str(caught.value)
    assert touched == []
    assert app.agents.require("worker") == agent
    assert cell_settings(app, "worker") == cell
    assert app.desired_state.load() == launches

    repair()
    assert call(app, "agent.reset", params)["reset"] is True
    assert touched == ["stop", "bindings"]
    assert app.agents.require("worker").model is None


@pytest.mark.parametrize(("break_it", "detail"), [
    pytest.param(open_workspace, "unsafe-mode", id="workspace-mode", marks=posix_modes),
    pytest.param(foreign_git_marker, "workspace-git", id="workspace-git"),
])
def test_a_workspace_refusal_keeps_host_details_in_the_daemon_log(app, monkeypatch, break_it, detail):
    configured(app, "worker")
    break_it(app, "worker", monkeypatch)
    logged = []
    write = app._log
    monkeypatch.setattr(app, "_log", lambda level, component, event, **fields: (
        logged.append((event, fields)), write(level, component, event, **fields)))
    params = {"operationId": call(app, "agent.reset.preview", {"name": "worker"})["operationId"]}
    with pytest.raises(DaemonRequestError) as caught:
        call(app, "agent.reset", params)
    public = f"{caught.value} {caught.value.data}"
    for private in (os.path.dirname(workspace_of(app, "worker")), ".git", "0700", detail):
        assert private not in public
    refused = [fields for event, fields in logged if event == "agent.reset.workspace_refused"]
    assert [fields["workspace"] for fields in refused] == [str(workspace_of(app, "worker"))]
    assert detail in refused[0]["detail"]


@posix_modes
def test_a_completed_reset_replays_although_the_agent_is_no_longer_ready(app, monkeypatch):
    configured(app, "worker")
    params = {"operationId": call(app, "agent.reset.preview", {"name": "worker"})["operationId"]}
    done = call(app, "agent.reset", params)
    open_workspace(app, "worker", monkeypatch)
    unreachable_org_source(app, "worker", monkeypatch)
    assert call(app, "agent.reset", params) == done
