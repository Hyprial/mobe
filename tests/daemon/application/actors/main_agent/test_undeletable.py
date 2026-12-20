"""Every delete or move-away path refuses or skips the main Agent (#1518; #1570 MD-G7)."""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError
from tests.daemon.ipc.owner_topology.support import local_operator_admitted as local_operator_admitted
from tests.identity.agents.home.roots.lifecycle.support import (
    _application,
    _isolated_environment as _isolated_environment,
)


@pytest.fixture
def app(tmp_path):
    application = _application(tmp_path)
    application.handle("agent.create", {"name": "mobe"}, _trusted_message_origin="ipc")
    agent = application.agents.require("mobe")
    application.agents.mark_main("mobe", expected_entity_token=agent.entity_token)
    return application


def call(app, method, params):
    return app.handle(method, params, _trusted_message_origin="ipc")


def refused(app, method, params):
    with pytest.raises(DaemonRequestError) as caught:
        call(app, method, params)
    return caught.value.code


def test_destroy_preview_refuses(app):
    assert refused(app, "agent.destroy.preview", {"name": "mobe"}) == "MAIN_AGENT_UNDELETABLE"
    assert app.agents.get("mobe") is not None


def test_destroy_execute_refuses_a_main_marked_after_preview(app):
    call(app, "agent.create", {"name": "late"})
    preview = call(app, "agent.destroy.preview", {"name": "late"})
    late = app.agents.require("late")
    app._agent_registry._db.execute("UPDATE agents SET is_main = 0")
    app._agent_registry._db.commit()
    app.agents.mark_main("late", expected_entity_token=late.entity_token)
    code = refused(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert code == "MAIN_AGENT_UNDELETABLE"
    assert app.agents.get("late") is not None


def test_internal_destroy_refuses(app):
    with pytest.raises(DaemonRequestError) as caught:
        app._destroy_agent("mobe")
    assert caught.value.code == "MAIN_AGENT_UNDELETABLE"
    assert app.agents.get("mobe") is not None


def test_teleport_refuses_as_not_movable(app):
    assert refused(app, "teleport.run", {"agent": "mobe", "to": "node-2"}) == "MAIN_AGENT_NOT_MOVABLE"
    assert refused(app, "teleport.run", {"agent": "mobe", "to": "node-2", "dryRun": True}) == "MAIN_AGENT_NOT_MOVABLE"


def test_teleport_of_an_ordinary_agent_is_not_refused_as_main(app):
    call(app, "agent.create", {"name": "worker"})
    try:
        call(app, "teleport.run", {"agent": "worker", "to": "node-2", "dryRun": True})
    except DaemonRequestError as error:
        assert error.code not in {"MAIN_AGENT_NOT_MOVABLE", "MAIN_AGENT_UNDELETABLE"}


def test_ordinary_agent_is_still_deletable(app):
    call(app, "agent.create", {"name": "worker"})
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert call(app, "agent.destroy", {"operationId": preview["operationId"]})["destroyed"] is True


def test_pac_gc_skips_the_main_agent(app, tmp_path, monkeypatch):
    from mobe.core.domain.pac.actors import gc

    main = app.agents.require("mobe")
    collector = gc.PacGc(state_dir=tmp_path / "pac", application=app, runtime=None,
                         logger=lambda *args, **kwargs: None, start_thread=False)
    candidate = gc._Candidate("graph-1", main.uri, main.actor, main.entity_token)
    monkeypatch.setattr(collector, "_select", lambda: gc._Selection((candidate,), {}, ()))
    report = collector.run_pass()
    assert report["removed"] == 0 and report["errors"] == 0
    assert report["skipped"] == {"main-agent": 1}
    assert app.agents.get("mobe") is not None
