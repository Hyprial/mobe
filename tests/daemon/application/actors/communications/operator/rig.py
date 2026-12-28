"""Replace only hc observations in the production lifecycle manager."""

from uuid import uuid4

import pytest

from mobe.core.app.composition import AgentIdentityProjectionView
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.ports import WorkerChannel
from mobe.kernel import hc_core_root
from .support import confirmation, prepare


@pytest.fixture
def supervised(operator, monkeypatch):
    rig = operator
    app = rig.app
    app._harnesses.actor._agent_identity = AgentIdentityProjectionView(app._agent_session_domains)
    root = hc_core_root(app.mobe_home)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner = MemberTerminalConnector(app, inbox=app._inbox, drain_member_turns=lambda: None,
                                    supervisor_for=lambda _: rig.supervisor)
    app._member_terminal_connector = owner

    def channel(spec):
        return WorkerChannel(app.agents.require(spec.name).uri, spec.session_ref or str(uuid4()),
                             app.mobe_home, app.state_dir, {}, ())

    launcher = HarnessLauncher(env={}, python_delivery_gate=None, recorded_codex_versions=(),
                               interactive_connectors={"external": owner}, worker_channel_factory=channel)
    native = rig.launcher.start

    def launch(spec):
        if spec.harness != "external":
            return native(spec)
        return launcher.start(spec)

    monkeypatch.setattr(rig.launcher, "start", launch)
    try:
        yield rig
    finally:
        owner.close()


def external(rig, **options):
    return {"name": "foo", "harness": "external", "mode": "interactive",
            "connector": confirmation(rig, prepare(rig), **options)}


def status(rig, **kwargs):
    from mobe.core.app.application.actors.communications.operator import connection_status

    return connection_status(rig.app, {"name": "foo", **kwargs})
