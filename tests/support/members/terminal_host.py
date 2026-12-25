"""A stand-in for the terminal host of member programs.

It answers what the daemon asks of hc: the terminals there are, opening and stopping one, the state each program
reported (``report``) and the lines typed into it. It starts nothing and keeps everything in memory, so it outlives a
daemon of a test as the real host does.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from types import SimpleNamespace

from mobe.core.app.terminals.client import TerminalStatus
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence


class Supervisor:
    def __init__(self):
        self.rows = ()
        self.launches = []
        self.removed = []
        self.status = {}
        self.watchers = []
        self.sent = []

    def member_status(self, observed):
        return self.status.get(observed.launch_id)

    def member_records(self):
        if self.rows is None:
            return None
        records = {}
        for row in self.rows:
            if row.evidence is TerminalEvidence.LIVE:
                state, kind, since = self.status.get(row.launch_id, (None, None, None))
                records[row.key] = SimpleNamespace(address=row.ref, state='live', status_ms=since,
                                                   status=TerminalStatus(state, kind) if state else None)
        return records

    def watch(self, changed):
        self.watchers.append(changed)
        return lambda: self.watchers.remove(changed)

    def report(self, launch_id, state, kind=None, since=1):
        self.status[launch_id] = (state, kind, since)
        for changed in tuple(self.watchers):
            changed(None)

    def require_client(self):
        return self

    def terminal_send(self, address, text):
        live = [row for row in self.rows if row.ref == address and row.evidence is TerminalEvidence.LIVE]
        assert len(live) == 1 and self.status[live[0].launch_id][0] != 'blocked'
        self.sent.append((address, text))

    def observe_existing_member(self, observed):
        assert observed in self.rows

    def ensure_running(self):
        return self

    def member_snapshot(self, key):
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys):
        if self.rows is None:
            return None
        return tuple(row for row in self.rows if row.key in keys)

    def ensure_running_and_run_terminal(self, argv, **kwargs):
        self.launches.append((argv, kwargs))
        key = MemberTerminalKey(kwargs['agent_id'], kwargs['member'], kwargs['role'])
        row = ObservedTerminal(key, str(len(self.launches)), TerminalEvidence.LIVE,
                               kwargs['spec_digest'], 'core', kwargs['launch_id'].hex, process_pid=os.getpid())
        self.rows = (*self.rows, row)
        return SimpleNamespace(address=row.ref)

    def core_absent(self):
        return False

    def stop_member_terminal(self, row, *, ended_only=False):
        current = next(r for r in self.rows if r.ref == row.ref and r.launch_id == row.launch_id)
        if ended_only:
            assert current.evidence is TerminalEvidence.PROGRAM_ENDED
        self.removed.append(current)
        self.rows = tuple(r for r in self.rows if r != current)


def pi_launch_inputs(spec, tmp_path):
    """A pi install and runtime context of their own, and ``spec`` changed to start that pi."""

    home, workspace, native, sessions, projection, sdk = (
        tmp_path / name for name in ('home', 'workspace', 'native', 'sessions', 'projection', 'sdk')
    )
    for path in (home, workspace, native, sessions, projection, sdk):
        path.mkdir(mode=0o700)
    subprocess.run(['git', 'init', '-q', str(workspace)], check=True)
    (sdk / 'package.json').write_text('{"name":"@earendil-works/pi-coding-agent"}')
    binary = sdk / 'pi'
    binary.touch(mode=0o700)
    context = SimpleNamespace(harness='pi', roots=SimpleNamespace(
        workspace_root=workspace, native_root=native, projection_root=projection,
        session_root=sessions, agent_home=home,
    ), environment=lambda: {'HOME': str(home), 'PI_CODING_AGENT_DIR': str(native)})
    spec = replace(spec, harness='pi', cwd=str(workspace), command=(str(binary),),
                   args=('--approve', '--offline'))
    return spec, context
