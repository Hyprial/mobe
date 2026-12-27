"""A single hc observation of the app-server and viewer for a Codex member."""

from dataclasses import dataclass, replace

from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence


@dataclass(frozen=True, slots=True)
class TerminalPair:
    action: str
    server: ObservedTerminal | None = None
    tui: ObservedTerminal | None = None

    def remove(self, supervisor):
        for role in (self.tui, self.server):
            if role is not None:
                supervisor.stop_member_terminal(role, ended_only=role.evidence is TerminalEvidence.PROGRAM_ENDED)


def observe_pair(supervisor, key: MemberTerminalKey) -> TerminalPair:
    keys = (replace(key, role='app-server'), replace(key, role='tui'))
    rows = supervisor.member_roles_snapshot(keys)
    if rows is None:
        return TerminalPair('defer')
    if not rows:
        return TerminalPair('relaunch')
    live = {r.launch_id for r in rows if r.evidence is TerminalEvidence.LIVE}
    generations = {r.launch_id for r in rows}
    if (any(not r.launch_id or not r.core_id or not r.spec_digest or r.evidence is TerminalEvidence.UNKNOWN for r in rows)
            or len({r.core_id for r in rows}) != 1 or len(live) > 1):
        return TerminalPair('defer')
    if len(generations) > 1:
        matching = [r for r in rows if r.launch_id in live]
        if len(matching) != 2 or any(r.evidence is not TerminalEvidence.LIVE for r in matching):
            return TerminalPair('defer')
        rows = matching
    roles = {r.key: r for r in rows}
    if len(roles) != len(rows) or len({r.spec_digest for r in rows}) != 1:
        return TerminalPair('defer')
    server, tui = (roles.get(k) for k in keys)
    if any(r.evidence is TerminalEvidence.PROGRAM_ENDED for r in rows):
        action = 'retain-stopped'
    elif server and tui and all(r.evidence is TerminalEvidence.LIVE for r in rows):
        action = 'adopt'
    else:
        action = 'relaunch'
    return TerminalPair(action, server, tui)


def launch_pair(supervisor, key, generation, run, connect, ended=lambda: None):
    """Run both programs; after a failure *ended* is called once none of this generation is left."""
    keys = (replace(key, role='app-server'), replace(key, role='tui'))
    server = None
    try:
        record = run('app-server')
        first = observe_pair(supervisor, key)
        server = first.server
        if (server is None or first.tui is not None or server.ref != record.address
                or server.launch_id != generation.hex or server.evidence is not TerminalEvidence.LIVE):
            raise RuntimeError('Cannot verify new Codex app-server terminal')
        connect()
        record = run('tui')
        pair = observe_pair(supervisor, key)
        if pair.action != 'adopt' or pair.server != server or pair.tui.ref != record.address:
            raise RuntimeError('Cannot verify new Codex terminal pair')
        return pair
    except BaseException:
        rows = supervisor.member_roles_snapshot(keys)
        for row in reversed(rows or ()):
            if row.launch_id == generation.hex and (server is None or row.core_id == server.core_id):
                supervisor.stop_member_terminal(row)
        if rows is not None:
            ended()
        raise
