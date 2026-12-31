"""One line per member when a message arrives, against the fake hc server."""

import threading
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals import members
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
    assert len(item.tries()) == 1 and item.looks() == 0 and ADDRESS in item.changed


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


def test_a_message_waits_while_the_program_stands_at_a_question_without_a_state(desk):
    item = desk()
    row = item.run()
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.attach(ADDRESS, row, "claude")
    item.notices.arrived(ADDRESS)
    time.sleep(3 * QUIET_SECONDS)
    assert item.tries() == [] and item.looks() == 0 and item.refused == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert item.looks() == 0 and item.tries() == [{"terminal": row.ref, "text": NOTICE, "if": "idle"}]


def test_a_message_is_announced_once_after_a_long_trust_question(desk):
    item = desk()
    row = item.run()
    item.report(row, "blocked", kind="permission", msg="trust this folder")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    for _ in range(3):
        time.sleep(QUIET_SECONDS)
        item.report(row, "blocked", kind="permission", msg="trust this folder")
    assert item.tries() == [] and item.looks() == 0 and item.refused == [] and item.started == []
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    assert item.looks() == 0 and item.tries() == [{"terminal": row.ref, "text": NOTICE, "if": "idle"}]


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
def test_one_arrival_sends_at_most_one_line_across_turns_without_retrying(desk, end):
    """After a single delivery, durable unread remains in inbox; only a new arrival types again."""
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.unread.add(ADDRESS)
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    for _ in range(3):
        _turn(item, row, end)
        time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and item.looks() == 0
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 2)
    assert item.looks() == 0


def test_a_turn_that_ended_with_an_error_does_not_retype_without_a_new_message(desk):
    item = desk()
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    _turn(item, row, "error")
    item.report(row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and item.looks() == 0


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
    item.server._response_delays["terminal.send"] = 1.5
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    for _ in range(3):
        item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and item.looks() == 0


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
    item.notices.arrived(ADDRESS)
    item.untaken.clear()
    time.sleep(1.0)
    assert len(item.tries()) == 1 and item.looks() == 0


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


def test_reattaching_a_member_clears_earlier_owed_notice_and_handles_agy_via_hc_state(desk):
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
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    assert item.looks() == 0


@pytest.mark.parametrize("fault", ["drop", "blocked", "status_mismatch"])
def test_a_failed_send_is_not_retried_until_a_new_message_arrives(desk, fault):
    """First-idle wait stays intact, but once terminal.send is attempted, no failure retries on later idle/done."""
    dropped = {"terminal.send"} if fault == "drop" else set()
    late = {"terminal.send": fault} if fault != "drop" else {}
    item = desk(drop_methods=dropped, late_errors=late)
    row = item.run()
    item.report(row, "working")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    time.sleep(QUIET_SECONDS)
    assert item.tries() == [] and item.looks() == 0
    item.report(row, "idle")
    _wait_until(lambda: len(item.tries()) == 1)
    time.sleep(QUIET_SECONDS)
    dropped.clear()
    item.server._late_errors.clear()
    for end in ("done", "idle"):
        _turn(item, row, end)
        time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 1 and item.looks() == 0 and item.refused == []
    assert ADDRESS in item.untaken
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 2)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 2 and item.looks() == 0 and item.refused == []


def test_a_new_arrival_during_a_failed_send_is_not_swallowed(desk):
    item = desk(late_errors={"terminal.send": "status_mismatch"}, response_delays={"terminal.send": 0.4})
    row = item.run()
    item.report(row, "idle")
    item.notices.attach(ADDRESS, row, "claude")
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 1)
    item.server._late_errors.clear()
    item.server._response_delays.clear()
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 2)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 2 and item.looks() == 0 and item.refused == []


def test_idle_heartbeats_and_still_starting_never_read_screen_or_retry(desk):
    """Heartbeats do not re-send; still-starting consumes the attempted arrival until a new arrival."""
    item = desk(heartbeat_interval=0.05)
    beats = []
    row = item.run()
    item.report(row, "idle")
    item.server.unsettled.add(row.ref)
    with pytest.raises(AgentNotReady, match="still starting"):
        item.terminals.notice(KEY, NOTICE)
    item.notices.attach(ADDRESS, row, "claude")
    item.terminals.subscribe(lambda key, state: beats.append(state.activity))
    item.untaken.add(ADDRESS)
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: len(item.tries()) == 2 and len(beats) >= 5)
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 2 and item.looks() == 0 and item.refused == []
    assert beats[-5:] == [AgentActivity.IDLE] * 5
    item.server.unsettled.clear()
    _turn(item, row, "idle")
    time.sleep(QUIET_SECONDS)
    assert len(item.tries()) == 2 and item.program.sent == [] and item.looks() == 0 and item.refused == []
    item.notices.arrived(ADDRESS)
    _wait_until(lambda: item.program.sent == [NOTICE])
    assert len(item.tries()) == 3 and item.looks() == 0 and item.refused == []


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
    from mobe.core.runtime.agent.interface import logical_configuration

    desired = DesiredStateStore(tmp_path / "desired.json")
    store = desired.model_binding_store
    agents = {}
    seeded = set()
    for key, status in rows.items():
        name, _, member = key.partition("@")
        agent = agents.get(name)
        if agent is None:
            agent = SimpleNamespace(
                agent_id=f"a.{name}", actor=name, uri=_uri(name), owner="owner", entity_token=name
            )
            agents[name] = agents[_uri(name)] = agent
        member_id = member if member and member != name else agent.uri
        if (agent.agent_id, member_id) not in seeded:
            config = logical_configuration(member_id, {"harness": "claude", "model": "group/work"})
            operation = f"seed-{agent.agent_id}-{member_id}"
            prepared = store.prepare(agent.agent_id, member_id, operation, 0, config.to_json())
            store.finalize(agent.agent_id, member_id, operation, prepared.request_digest, 0)
            seeded.add((agent.agent_id, member_id))
        desired.upsert_harness(HarnessLaunchSpec("claude", name, True, member=member or name, cwd=str(tmp_path),
                                                 status=status))
    logged = []
    app = SimpleNamespace(
        stop_event=threading.Event(), desired_state=desired, _inbox=SimpleNamespace(has_pending_native_work=set(map(_uri, unread)).__contains__),
        agents=SimpleNamespace(get=agents.get, require=agents.__getitem__), start_agent=lambda params, *, still: start(params),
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
    condition = threading.Condition(lock)
    attempts = admitted = blocked = 0
    release = threading.Event()
    timed_out = []

    def start(params):
        with condition:
            running.append(params["name"])
            most.append(len(running))
            condition.notify_all()
        if not release.wait(timeout=10.0):
            with lock:
                timed_out.append(params["name"])
        with lock:
            running.remove(params["name"])
            done.append(params["name"])
        raise RuntimeError("a failed start does not hold the others")

    app, logged = _members(tmp_path, dict.fromkeys(names, "stopped"), names, start)
    real_starts = app._member_terminal_connector.notices._starts

    class _ObservedStarts:
        def __enter__(self):
            nonlocal attempts, admitted, blocked
            got = real_starts.acquire(blocking=False)
            with condition:
                attempts += 1
                if got:
                    admitted += 1
                else:
                    blocked += 1
                condition.notify_all()
            if not got and not real_starts.acquire(timeout=10.0):
                with lock:
                    timed_out.append("acquire")
                raise TimeoutError("timed out waiting for start admission slot")
            return self

        def __exit__(self, *_):
            real_starts.release()
            return False

    app._member_terminal_connector.notices._starts = _ObservedStarts()
    members.announce_unread(app)
    try:
        with condition:
            ready = condition.wait_for(
                lambda: attempts == len(names) and len(running) == admitted,
                timeout=5.0,
            )
            snapshot = (attempts, admitted, blocked, len(running))
    finally:
        release.set()
    deadline = time.monotonic() + 10
    while len(logged) < len(names) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ready, snapshot
    assert timed_out == []
    assert snapshot == (
        len(names),
        START_ADMISSION_WIDTH_DEFAULT,
        len(names) - START_ADMISSION_WIDTH_DEFAULT,
        START_ADMISSION_WIDTH_DEFAULT,
    )
    assert sorted(done) == sorted(names) and len(logged) == len(names)
    assert max(most) == START_ADMISSION_WIDTH_DEFAULT
