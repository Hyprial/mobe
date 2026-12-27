"""The line about a new message goes to the member that reads it, also for the shape the GUI builds."""

from __future__ import annotations

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.terminals import notices
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.notices import NOTICE
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from tests.daemon.cells.member_messages.support import Cells
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.terminals.fake_hc.program import FakeProgram


@pytest.fixture
def desk(cells: Cells):
    """The Agent's own member and one called ``harness``, both idle in their terminals."""

    host = Supervisor()
    unread = SimpleNamespace(has_pending_work=lambda address: bool(cells.rows(address)),
                             unfetched_recipient_stats=lambda: cells.app._inbox.unfetched_recipient_stats())
    connector = MemberTerminalConnector(cells.app, inbox=unread, drain_member_turns=lambda: None,
                                        supervisor_for=lambda _: host)
    cells.app._member_terminal_connector = connector
    own, named = cells.start("team"), cells.start("team", "harness")
    terminals = {}
    for address, member in ((own, "team"), (named, "harness")):
        row = ObservedTerminal(MemberTerminalKey("a", member, "tui"), member, TerminalEvidence.LIVE, "", "core",
                               uuid4().hex, process_pid=1)
        host.rows += (row,)
        host.status[row.launch_id] = ("idle", None, 1)
        terminals[address] = row
    yield SimpleNamespace(host=host, connector=connector, terminals=terminals, own=own, named=named)
    connector.close()


def _sent(host, count):
    deadline = time.monotonic() + 5
    while len(host.sent) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)
    return host.sent


@pytest.mark.parametrize("arrival", ["running", "at-attach"])
@pytest.mark.parametrize("entry", ["harness", "own"])
def test_mail_for_the_agent_tells_only_its_entry(cells: Cells, desk, entry, arrival) -> None:
    agent = cells.agent("team")
    cells.publish("team", "harness" if entry == "harness" else agent, agent, "harness")

    def attach():
        for address, row in desk.terminals.items():
            desk.connector.notices.attach(address, row, "claude")

    if arrival == "running":
        attach()
    cells.send(cells.agent("asker"), agent)
    if arrival == "running":
        cells.app._notify_member_terminal(agent)
    else:
        attach()
    assert _sent(desk.host, 1) == [("harness" if entry == "harness" else "team", NOTICE)]


def test_mail_from_a_colleague_tells_the_member_it_names(cells: Cells, desk) -> None:
    agent = cells.agent("team")
    cells.publish("team", agent, agent, "harness")
    for address, row in desk.terminals.items():
        desk.connector.notices.attach(address, row, "claude")
    cells.send(desk.own, desk.named)
    cells.app._notify_member_terminal(desk.named)
    assert _sent(desk.host, 1) == [("harness", NOTICE)]


def test_a_draft_in_the_input_box_keeps_the_message_and_it_stays_unread(cells: Cells, desk, monkeypatch) -> None:
    """Also after the fifth later look, when mobe stops looking."""
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.02)
    agent = cells.agent("team")
    cells.publish("team", agent, agent, "harness")
    row = desk.terminals[desk.own]
    program = desk.host.programs[row.ref] = FakeProgram()
    program.add("a draft")
    desk.connector.notices.attach(desk.own, row, "claude")
    message = cells.send(cells.agent("asker"), agent)
    cells.app._notify_member_terminal(agent)
    deadline = time.monotonic() + 5
    while desk.host.looks < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(1.0)
    assert (desk.host.looks, desk.host.sent, program.text) == (6, [], "a draft")
    assert [item[0] for item in cells.app._inbox.unfetched_recipient_stats()] == [agent]
    assert cells.listed(desk.own) == [message]
    program.text, program.cursor = "", 0
    desk.host.report(row.launch_id, "working")
    desk.host.report(row.launch_id, "idle")
    assert _sent(desk.host, 1) == [("team", NOTICE)]
