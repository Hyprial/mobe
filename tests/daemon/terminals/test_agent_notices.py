"""One line per member when a message arrives, against the fake hc server."""

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals import members, notices
from mobe.core.app.terminals.agents import HcAgentTerminals
from mobe.core.app.terminals.notices import NOTICE, AgentNotices
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.ports import (
    AgentActivity, AgentBlocked, AgentCommand, AgentNotReady, AgentTerminalError, MemberTerminalKey,
)
from mobe.kernel import START_ADMISSION_WIDTH_DEFAULT, HarnessLaunchSpec, member_actor_uri
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock, _wait_until

KEY = MemberTerminalKey("a", "m", "tui")
ADDRESS = "agent:owner:node:m"
QUIET_SECONDS = 0.2


class Desk:
    def __init__(self, home, **server_options):
        self.server = FakeHcServer(fake_hc_endpoint(home / "state" / "hc" / "core" / "hc.sock"), **server_options)
        self.supervisor = PrivateCoreSupervisor(home, lock=_lock(), active_launch_rows=[("a", "m")])
        self.terminals = HcAgentTerminals(self.supervisor)
        self.unread, self.untaken, self.started, self.changed, self.refused = set(), set(), [], [], []
        self.notices = AgentNotices(lambda: self.terminals, pending=self.unread.__contains__,
                                    unread=self.untaken.__contains__,
                                    start=self.started.append, changed=self.changed.append,
                                    refused=lambda *words: self.refused.append(words))

    def run(self):
        self.terminals.start(KEY, AgentCommand(("program",), "/", {}))
        (row,) = self.supervisor.member_snapshot(KEY)
        return row

    def report(self, row, state, **fields):
        self.server.emit_status(row.ref, {"state": state, **fields})
        _wait_until(lambda: getattr(self.supervisor.member_records()[KEY].status, "state", None) == state)

    def tries(self):
        return [frame["params"] for frame in self.server.frames if frame["method"] == "terminal.send"]


@pytest.fixture
def desk(tmp_path_factory):
    desks = []

    def build(**server_options):
        desks.append(Desk(tmp_path_factory.mktemp("hc"), **server_options))
        return desks[-1]

    yield build
    for item in desks:
        item.supervisor.close_for_daemon_shutdown()
        item.server.close()


def test_state_follows_what_hc_reports(desk):
    item = desk()
    row = item.run()
    seen = []
    item.terminals.subscribe(lambda key, state: seen.append((key, state.activity)))
    assert item.terminals.state(KEY).activity is AgentActivity.STARTING
    for word, activity in (("working", AgentActivity.WORKING), ("idle", AgentActivity.IDLE),
                           ("done", AgentActivity.IDLE), ("error", AgentActivity.ERROR)):
        item.report(row, word)
        assert item.terminals.state(KEY).activity is activity
        _wait_until(lambda: seen and seen[-1] == (KEY, activity))
    item.report(row, "blocked", kind="permission")
    state = item.terminals.state(KEY)
    assert (state.activity, state.detail) == (AgentActivity.BLOCKED, "permission") and state.since_ms is not None
    with pytest.raises(AgentBlocked):
        item.terminals.notice(KEY, NOTICE)
    item.server.finish_terminal(row.ref)
    _wait_until(lambda: item.terminals.state(KEY).activity is AgentActivity.STOPPED)
    with pytest.raises(AgentTerminalError):
        item.terminals.notice(KEY, NOTICE)


def test_stop_ends_the_program(desk):
    item = desk()
    item.run()
    item.terminals.stop(KEY)
    _wait_until(lambda: item.terminals.state(KEY).activity is AgentActivity.STOPPED)


@pytest.mark.parametrize("state", ["idle", "working", "done", "error"])
def test_a_message_types_one_line_whatever_the_program_does(desk, state):
    item = desk()
    row = item.run()
    item.report(row, state)
    item.notices.attach(ADDRESS, row)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.tries() == [{"terminal": row.ref, "text": NOTICE}])
    item.report(row, "blocked", kind="question")
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and ADDRESS in item.changed


def test_unread_messages_at_attach_wait_for_the_first_state(desk):
    item = desk()
    row = item.run()
    item.unread.add(ADDRESS)
    item.notices.attach(ADDRESS, row)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)


def test_a_blocked_program_gets_one_line_when_it_is_free_again(desk):
    item = desk()
    row = item.run()
    item.report(row, "blocked", kind="permission")
    item.notices.attach(ADDRESS, row)
    for _ in range(3):
        item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.report(row, "working")
    _wait_until(lambda: len(item.tries()) == 1)
    item.report(row, "done")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1


def _turn(item, row, end="idle"):
    item.report(row, "working")
    item.report(row, end)


@pytest.mark.parametrize("end", ["idle", "done", "error"])
def test_a_turn_that_did_not_read_the_message_gets_the_line_again_up_to_the_limit(desk, end):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    for lines in (1, 2, 3):
        _wait_until(lambda lines=lines: len(item.tries()) == lines)
        time.sleep(QUIET_SECONDS)
        _turn(item, row, end)
    time.sleep(QUIET_SECONDS)
    _turn(item, row, end)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 3
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 4)
    time.sleep(QUIET_SECONDS)
    _turn(item, row, end)
    _wait_until(lambda: len(item.tries()) == 5)


def test_a_message_that_was_read_but_not_answered_gets_no_second_line(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    item.report(row, "working")
    item.untaken.clear()
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1


def test_no_second_line_before_the_program_worked(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    item.report(row, "blocked", kind="question")
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1


def test_no_further_line_piles_up_while_hc_holds_one_back(desk):
    """hc keeps a line back while a person has unsent text in the program."""
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    item.server._response_delays["terminal.send"] = 1.5
    _turn(item, row)
    _wait_until(lambda: len(item.tries()) == 2)
    for _ in range(3):
        _turn(item, row)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 2


def test_messages_during_one_open_send_need_one_line(desk):
    item = desk(response_delays={"terminal.send": 0.5})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    for _ in range(3):
        item.notices.arrived(ADDRESS)
    time.sleep(0.5 + QUIET_SECONDS)
    assert len(item.tries()) == 1


def test_a_failed_send_is_tried_again_at_the_next_state(desk):
    dropped = {"terminal.send"}
    item = desk(drop_methods=dropped)
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1
    dropped.clear()
    item.report(row, "working")
    _wait_until(lambda: len(item.tries()) == 2)


@pytest.mark.parametrize("next_report", [True, False])
def test_a_program_that_is_still_starting_gets_its_line_later_once(desk, monkeypatch, next_report):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.6)
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.server.unsettled.add(row.ref)
    item.notices.attach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1
    item.server.unsettled.clear()
    if next_report:
        item.report(row, "working")
    _wait_until(lambda: len(item.tries()) == 2)
    time.sleep(0.6 + QUIET_SECONDS)
    assert len(item.tries()) == 2 and item.refused == []


def test_a_program_that_never_gets_ready_has_one_later_try_only(desk, monkeypatch):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.2)
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.server.unsettled.add(row.ref)
    with pytest.raises(AgentNotReady, match="still starting"):
        item.terminals.notice(KEY, NOTICE)
    item.notices.attach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 3)
    time.sleep(0.8)
    assert len(item.tries()) == 3
    item.report(row, "working")
    _wait_until(lambda: len(item.tries()) == 4)


def test_any_other_refusal_is_shown_and_not_tried_again(desk):
    item = desk(late_errors={"terminal.send": "internal"})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.refused == [(ADDRESS, "the operation may already have completed")])
    item.report(row, "working")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1


def test_only_an_arriving_message_starts_an_ended_program(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.unread.add(ADDRESS)
    item.notices.attach(ADDRESS, row)
    _wait_until(lambda: len(item.tries()) == 1)
    item.notices.detach(ADDRESS, row)
    item.report(row, "working")
    time.sleep(QUIET_SECONDS)
    assert item.started == []
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.started == [ADDRESS])
    assert len(item.tries()) == 1


def _uri(name):
    return f"agent:owner:node:{name}"


def _members(tmp_path, rows, unread, start, entries=None):
    """*rows* maps ``agent`` or ``agent@member`` to a row status."""
    from mobe.core.app.terminals.connector import MemberTerminalConnector

    desired = DesiredStateStore(tmp_path / "desired.json")
    agents = {}
    for key, status in rows.items():
        name, _, member = key.partition("@")
        agents[name] = agents[_uri(name)] = SimpleNamespace(actor=name, uri=_uri(name), owner="owner")
        desired.upsert_harness(HarnessLaunchSpec("claude", name, True, member=member or name, cwd=str(tmp_path),
                                                 status=status))
    logged = []
    app = SimpleNamespace(
        stop_event=threading.Event(), desired_state=desired, _inbox=SimpleNamespace(has_pending_work=set(map(_uri, unread)).__contains__),
        agents=SimpleNamespace(get=agents.get), start_agent=start,
        _lifecycle_manager=SimpleNamespace(start_mark=lambda: 0),
        _harness_entry_member=lambda agent: (entries or {}).get(agent.actor),
        _agent_address=lambda name, owner=None: f"agent:{owner}:node:{name}",
        _canonical_harness_uri=lambda name, row: _uri(member_actor_uri(name, row.member)),
        _log=lambda *args, **fields: logged.append(fields),
    )
    app._member_terminal_connector = MemberTerminalConnector(app, inbox=app._inbox, drain_member_turns=lambda: None)
    return app, logged


def _start_of(name, member=None):
    return {"name": name, "member": member or name, "harness": "claude"}


def test_daemon_start_wakes_an_ended_agent_with_unread_messages(tmp_path):
    started = []
    app, _ = _members(tmp_path, {"ended": "stopped", "running": "running", "nothing-unread": "stopped"},
                      ("ended", "running", "stopped-by-user"), started.append)
    members.announce_unread(app)
    _wait_until(lambda: started)
    time.sleep(QUIET_SECONDS)
    assert started == [_start_of("ended")]


def test_a_daemon_that_stops_starts_no_ended_agent(tmp_path):
    started = []
    app, _ = _members(tmp_path, {"ended": "stopped"}, (), started.append)
    app.stop_event.set()
    members.start_ended_member(app, _uri("ended"))
    assert started == []
    app.stop_event.clear()
    members.start_ended_member(app, _uri("ended"))
    assert started == [_start_of("ended")]


def test_a_message_never_starts_an_agent_the_user_stopped(tmp_path):
    started = []
    app, _ = _members(tmp_path, {"ended": "stopped"}, (), started.append)
    for address in (_uri("stopped-by-user"), "user:owner", _uri("ended")):
        app._member_terminal_connector.message_arrived(address)
    _wait_until(lambda: started)
    time.sleep(QUIET_SECONDS)
    assert started == [_start_of("ended")]


@pytest.mark.parametrize("arrival", ["message", "daemon-start"])
def test_mail_for_an_agent_starts_the_entry_of_its_cell(tmp_path, arrival):
    started = []
    app, _ = _members(tmp_path, {"team": "stopped", "team@harness": "stopped", "team@harness-2": "stopped"},
                      ("team",), started.append, entries={"team": "harness"})
    if arrival == "message":
        app._member_terminal_connector.message_arrived(_uri("team"))
    else:
        members.announce_unread(app)
    _wait_until(lambda: started)
    time.sleep(QUIET_SECONDS)
    assert started == [_start_of("team", "harness")]


def test_many_ended_agents_start_within_the_existing_limit(tmp_path):
    names = [f"m{index}" for index in range(START_ADMISSION_WIDTH_DEFAULT * 5)]
    lock, running, most, done = threading.Lock(), [], [], []

    def start(params):
        with lock:
            running.append(params["name"])
            most.append(len(running))
        time.sleep(0.02)
        with lock:
            running.remove(params["name"])
            done.append(params["name"])
        raise RuntimeError("a failed start does not hold the others")

    app, logged = _members(tmp_path, dict.fromkeys(names, "stopped"), names, start)
    members.announce_unread(app)
    deadline = time.monotonic() + 10
    while len(logged) < len(names) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(done) == sorted(names) and len(logged) == len(names)
    assert max(most) == START_ADMISSION_WIDTH_DEFAULT
