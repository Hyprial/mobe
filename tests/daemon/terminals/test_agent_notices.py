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

    @property
    def program(self):
        return next(reversed(self.server.programs.values()))

    def looks(self):
        return sum(frame["method"] == "terminal.attach" for frame in self.server.frames)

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


@pytest.mark.parametrize("state", ["idle", "done"])
def test_a_message_types_one_line_while_the_program_is_idle(desk, state):
    item = desk()
    row = item.run()
    item.report(row, state)
    item.notices.attach(ADDRESS, row, "claude")
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.program.sent == [NOTICE])
    item.report(row, "blocked", kind="question")
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and ADDRESS in item.changed


@pytest.mark.parametrize("state", ["working", "blocked", "error"])
def test_a_message_during_another_state_waits_for_the_next_idle_one(desk, state):
    item = desk()
    row = item.run()
    item.report(row, state)
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert item.program.typed == b""
    item.report(row, "idle")
    _wait_until(lambda: item.program.sent == [NOTICE])


def test_a_message_that_was_read_in_the_turn_it_arrived_in_needs_no_line(desk):
    item = desk()
    row = item.run()
    item.notices.attach(ADDRESS, row, "claude")
    item.report(row, "working")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    item.untaken.clear()
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert item.program.typed == b""


def test_unread_messages_at_attach_wait_for_the_first_state(desk):
    item = desk()
    row = item.run()
    item.unread.add(ADDRESS)
    item.notices.attach(ADDRESS, row, "claude")
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)


def test_a_message_waits_while_the_program_stands_at_a_question_without_a_state(desk, monkeypatch):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.1)
    item = desk()
    row = item.run()
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.attach(ADDRESS, row, "claude")
    item.notices.arrived(ADDRESS)
    time.sleep(5 * QUIET_SECONDS)
    assert item.tries() == [] and item.refused == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == [{"terminal": row.ref, "text": NOTICE, "if": "idle"}]


def test_a_message_is_announced_once_after_a_long_trust_question(desk, monkeypatch):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.05)
    item = desk()
    row = item.run()
    item.report(row, "blocked", kind="permission", msg="trust this folder")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    for _ in range(5):
        time.sleep(QUIET_SECONDS)
        item.report(row, "blocked", kind="permission", msg="trust this folder")
    assert item.tries() == [] and item.refused == [] and item.started == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == [{"terminal": row.ref, "text": NOTICE, "if": "idle"}]


def test_a_blocked_program_gets_one_line_when_it_is_free_again(desk):
    item = desk()
    row = item.run()
    item.report(row, "blocked", kind="permission")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    for _ in range(3):
        item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.report(row, "working")
    item.report(row, "done")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1


def _turn(item, row, end="idle"):
    item.report(row, "working")
    item.report(row, end)


@pytest.mark.parametrize("end", ["idle", "done"])
def test_a_turn_that_did_not_read_the_message_gets_the_line_again_up_to_the_limit(desk, end):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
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


def test_a_turn_that_ended_with_an_error_gets_the_line_again_when_the_program_is_idle(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    _turn(item, row, "error")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 2)


def test_a_message_that_was_read_but_not_answered_gets_no_second_line(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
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
    item.notices.attach(ADDRESS, row, "claude")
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
    item.notices.attach(ADDRESS, row, "claude")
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


@pytest.mark.parametrize("read", [True, False])
def test_a_message_during_an_open_send_is_forgotten_only_when_the_turn_read_it(desk, read):
    item = desk(response_delays={"terminal.send": 0.5})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    item.report(row, "working")
    for _ in range(3):
        item.notices.arrived(ADDRESS)
    time.sleep(0.5 + QUIET_SECONDS)
    assert len(item.tries()) == 1
    if read:
        item.untaken.clear()
    item.report(row, "idle")
    time.sleep(1.0)
    assert len(item.tries()) == 1 + (not read)


def test_a_message_that_arrives_while_the_earlier_one_is_found_read_gets_its_line(desk):
    """The check for the earlier message says "read" at the moment the next one arrives."""
    item = desk()
    row = item.run()
    item.report(row, "working")
    item.notices.attach(ADDRESS, row, "claude")
    unread, checks = item.notices._unread, []

    def check(address):
        checks.append(address)
        if len(checks) > 1:
            return unread(address)
        item.untaken.add(address)
        item.notices.arrived(address)
        return False

    item.notices._unread = check
    item.notices.arrived(ADDRESS)
    item.report(row, "idle")
    _wait_until(lambda: item.program.sent == [NOTICE])
    assert len(checks) > 1


def test_what_was_read_while_a_line_waited_for_an_earlier_one_gets_no_line(desk):
    item = desk(response_delays={"terminal.send": 0.5})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    _turn(item, row)
    item.untaken.clear()
    time.sleep(1.0)
    assert len(item.tries()) == 1


def test_a_line_for_the_earlier_program_is_not_typed_into_the_next_one(desk):
    item = desk()
    earlier = item.run()
    item.report(earlier, "idle")
    item.notices.attach(ADDRESS, earlier, "claude")
    item.server.finish_terminal(earlier.ref)
    _wait_until(lambda: item.terminals.state(KEY).activity is AgentActivity.STOPPED)
    item.terminals.start(KEY, AgentCommand(("program",), "/", {}))
    row = next(row for row in item.supervisor.member_snapshot(KEY) if row.ref != earlier.ref)
    item.report(row, "idle")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == []
    item.unread.add(ADDRESS)
    item.notices.attach(ADDRESS, row, "claude")
    _wait_until(lambda: [params["terminal"] for params in item.tries()] == [row.ref])


def test_a_line_that_is_still_owed_is_dropped_when_agy_takes_the_place(desk):
    """Also when the earlier program was not detached before."""
    item = desk()
    row = item.run()
    item.report(row, "working")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    item.notices.attach(ADDRESS, row, "agy")
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert (item.looks(), item.tries()) == (0, [])


def test_a_failed_send_is_tried_again_at_the_next_idle_state(desk):
    dropped = {"terminal.send"}
    item = desk(drop_methods=dropped)
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1
    dropped.clear()
    _turn(item, row, "done")
    _wait_until(lambda: len(item.tries()) == 2)


def test_a_box_that_stays_full_is_looked_at_a_few_times_only(desk, monkeypatch):
    """One look and five later ones, for a message and again for a new idle state. Heartbeats repeat the old state."""
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.02)
    item = desk(heartbeat_interval=0.05)
    beats = []
    row = item.run()
    item.program.add("a draft")
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.terminals.subscribe(lambda key, state: beats.append(state.activity))
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    for looks in (6, 12):
        _wait_until(lambda looks=looks: item.looks() == looks)
        time.sleep(1.0)
        assert (item.looks(), item.program.typed, item.program.text) == (looks, b"", "a draft")
        assert beats[-5:] == [AgentActivity.IDLE] * 5
        if looks == 6:
            _turn(item, row, "done")
    item.program.text, item.program.cursor = "", 0
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.program.sent == [NOTICE])
    assert item.refused == []


def test_a_box_that_gets_empty_is_seen_without_a_new_state(desk, monkeypatch):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.4)
    item = desk()
    row = item.run()
    item.program.add("a draft")
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: ADDRESS in item.notices._delayed)
    assert (item.looks(), item.program.typed) == (1, b"")
    item.program.text, item.program.cursor = "", 0
    _wait_until(lambda: item.program.sent == [NOTICE])


def test_a_program_that_is_still_starting_gets_its_line_later(desk, monkeypatch):
    monkeypatch.setattr(notices, "_LATER_SECONDS", 0.4)
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.server.unsettled.add(row.ref)
    with pytest.raises(AgentNotReady, match="still starting"):
        item.terminals.notice(KEY, NOTICE)
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: ADDRESS in item.notices._delayed)
    assert len(item.tries()) == 2
    item.server.unsettled.clear()
    _wait_until(lambda: item.program.sent == [NOTICE])
    assert item.refused == []


def test_after_any_other_refusal_only_a_new_message_tries_again(desk):
    item = desk(late_errors={"terminal.send": "internal"})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.refused == [(ADDRESS, "the operation may already have completed")])
    for end in ("idle", "done"):
        _turn(item, row, end)
        time.sleep(QUIET_SECONDS)
        assert len(item.tries()) == 1
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.refused) == 2)
    assert len(item.tries()) == 2


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("next_message", ["during the check", "later"])
def test_a_check_that_fails_does_not_silence_the_member(desk, next_message):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    unread, checks = item.notices._unread, []

    def check(address):
        checks.append(address)
        if len(checks) > 1:
            return unread(address)
        if next_message == "during the check":
            item.notices.arrived(address)
        raise OSError("the inbox cannot be read")

    item.notices._unread = check
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: checks)
    if next_message == "later":
        time.sleep(QUIET_SECONDS)
        assert item.program.sent == []
        item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.program.sent == [NOTICE])


def test_a_message_starts_a_program_that_ended_during_an_open_send(desk):
    item = desk(response_delays={"terminal.send": 0.5})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    item.notices.detach(ADDRESS, row)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.started == [ADDRESS])
    time.sleep(QUIET_SECONDS)
    assert (item.started, len(item.tries())) == ([ADDRESS], 1)


def test_only_an_arriving_message_starts_an_ended_program(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.unread.add(ADDRESS)
    item.notices.attach(ADDRESS, row, "claude")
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
        agents[name] = agents[_uri(name)] = SimpleNamespace(actor=name, uri=_uri(name), owner="owner", entity_token=name)
        desired.upsert_harness(HarnessLaunchSpec("claude", name, True, member=member or name, cwd=str(tmp_path),
                                                 status=status))
    logged = []
    app = SimpleNamespace(
        stop_event=threading.Event(), desired_state=desired, _inbox=SimpleNamespace(has_pending_work=set(map(_uri, unread)).__contains__),
        agents=SimpleNamespace(get=agents.get), start_agent=lambda params, *, still: start(params),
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
