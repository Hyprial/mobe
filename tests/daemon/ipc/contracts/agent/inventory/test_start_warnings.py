"""agent.start: what the answer says about a start that worked.

The case moved here from ``test_unified_member_start.py`` to stay within the
line limit of one file.
"""

from types import SimpleNamespace
from uuid import uuid4

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from tests.support.members.model_binding import MODEL, child_environment


def test_start_result_names_an_unpassed_no_proxy_without_its_value(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, caplog,
):
    from mobe.core.app.terminals import members
    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from mobe.core.runtime.harness import HarnessLauncher
    from mobe.core.runtime.harness.worker_channel import build_worker_channel
    from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

    supervisor = Supervisor()
    monkeypatch.setattr(app, '_member_terminal_supervisor', supervisor, raising=False)
    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_native_work=lambda _: False),
                                        drain_member_turns=lambda: None,
                                        supervisor_for=members.member_supervisor)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    def complete(spec, worker):
        return child_environment(app, spec, worker, base={'NO_PROXY': 'http://user:synthetic-secret@proxy.example'})

    launcher = HarnessLauncher(interactive_connectors={'claude': connector}, worker_channel_factory=channel,
                               child_environment_factory=complete,
                               python_delivery_gate=python_worker_delivery_gate)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    try:
        started = app.handle('agent.start', {'name': 'worker', 'harness': 'claude', 'cwd': str(tmp_path), 'model': MODEL})
        assert started['running']
        assert 'NO_PROXY was not passed to the Agent, because it contains ://, @, ?, # or a line break and may carry a password.' in started['warnings']
        assert 'synthetic-secret' not in str(started) and 'proxy.example' not in str(started)
        assert 'synthetic-secret' not in caplog.text
    finally:
        connector.close()
