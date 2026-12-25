"""The process of a member terminal: another number is no proof, and no readable identity is no start.

A terminal keeps one process number for one launch.  When hc reports the same launch with
another number, the daemon can neither call the program running nor end it.  When the
identity of a new program cannot be read, the start fails and leaves no terminal and no
launch folder behind.  Codex has its own launch code, so it has its own case.  The Claude
case needs a program file: the launcher reports any failure as a missing program without one.
"""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import ProcessLivenessState
from tests.daemon.harnesses.interactive.claude_connector.test_codex_production import codex_rig as codex_rig
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig
from tests.daemon.inbox.authority.full_writer.support import authority as authority

_READER = 'mobe.core.app.terminals.connector.process.process_birth_identity'


def test_a_live_terminal_with_another_process_is_unknown_and_is_not_stopped(rig):
    _, launcher = rig.boot()
    process = launcher.start(rig.spec)
    live = rig.host.rows[0]
    assert process.liveness().state is ProcessLivenessState.ALIVE

    rig.host.rows = (replace(live, process_pid=os.getpid() + 1),)
    seen = process.liveness()
    assert (seen.state, seen.observed) == (ProcessLivenessState.UNKNOWN, False)
    with pytest.raises(RuntimeError, match='Cannot verify member terminal before stop'):
        process.stop()
    assert not rig.host.removed

    rig.host.rows = (live,)
    process.stop()
    assert rig.host.removed == [live]


@pytest.mark.parametrize('harness', ['claude', 'codex'])
def test_a_program_without_a_readable_identity_leaves_no_terminal(rig, codex_rig, monkeypatch, harness):
    monkeypatch.setattr(_READER, lambda _pid: None)
    program = Path(rig.spec.command[0])
    program.write_text('')
    program.chmod(0o700)
    connector, launcher = rig.boot()

    with pytest.raises(RuntimeError, match='no verifiable process identity'):
        codex_rig() if harness == 'codex' else launcher.start(rig.spec)

    assert len(rig.host.launches) == 1 and not rig.host.rows
    assert [row.evidence for row in rig.host.removed] == [TerminalEvidence.LIVE]
    assert not list(connector.app.state_dir.glob(f'{harness}-member-*'))
