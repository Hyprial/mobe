"""Compose the private terminal host with the daemon's durable member launch rows.

A restore needs the terminal host, which is gone after a restart of the computer
(#2853).  The first Agent of a restore round that gets no answer starts the host,
once, and asks again until the host answers or the round's time is over; every
other Agent of the round waits for that one result.  While the host answers, no
Agent waits and none asks it more than before.  When hc cannot be installed or
started, the round ends for them at once, with that reason; an installation that
only takes long is waited for.

An Agent that could not be restored keeps its row, so the next daemon restart or
the next message to it tries again; ``_not_restored`` holds the reason for the
Agent list.  It counts only for the launch it was written for and while that
member does not run.  It goes away when a try really started the member or decided
that it is not to run, so later messages do not ask the host.  Readers take the
entry once and pass it along, because a try may remove it meanwhile.  A try
restores only that launch.  A message that is already there when a restore gives up
counts like a new one: each expired round and each arrival gives one try, and a try
gives none.  While the round still holds the Agent, the runtime refuses a try.  The
try then asks once more, and the round asks for one after it let the Agent go.
The runtime forgets an Agent the round let go, and with it a named member would lose
the claim to its address, so that messages to it are refused.  The entry keeps that
claim, whatever a try brings, until the member runs, is stopped or is deleted.

A start by hand is the same try, after the one under way if there is one, so the
Agent keeps its conversation and is not started twice.  The stored row still says
"running" then, and the launch path would refuse it as running already.  The rules
that leave idle Agents alone after a restart do not count for a message or a start
by hand.  A start by hand that names another conversation starts nothing, and
neither does one whose Agent the user stops or deletes meanwhile.  While the host is
silent nobody knows whether the program still runs: the start fails with that reason
and changes nothing.

A program that ended by itself is stored as stopped at once, and that is final only
after this daemon ran on for ``END_IS_FINAL_SECONDS``.  At a shutdown of the computer
the programs may end some time before the daemon, and how a program ended does not
tell: hc 0.1.22 gives the reason "exited" for every end, also by a signal, and Pi
exits with 0 on SIGTERM as it does when its user leaves.  The next daemon takes back
an end that was not final, and one that no daemon saw; a start then removes the dead
records of earlier launches from hc.  Its price: an Agent the user
left less than that time before a shutdown, or while no daemon ran, comes back.
What is stopped through mobe loses its row and does not.
"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
from shlex import quote
from threading import Event, Lock, Thread
from time import monotonic, time_ns
from uuid import uuid4

from mobe.core.app.lifecycle.program_check import EXPECTED_ROW, record_refused_start, restorable, start_mark
from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.identity import AgentAlreadyRunning, desired_generation
from mobe.kernel import (
    START_TIMEOUT_SECONDS_DEFAULT, DaemonRequestError, ipc_errors, member_actor_parts, member_actor_uri, parse_agent_uri,
)

from . import (
    HcGenerationIncompatibleError, HcTransportError, PrivateCoreSupervisor, load_bundled_hc_lock, terminal_errors,
)
from .supervisor.supervisor import HcStartFailedError


_supervisor_lock = Lock()
_host_round_lock = Lock()
_host_start_lock = Lock()
_HOST_POLL_SECONDS = 0.5
_RELAUNCH_RESERVE_SECONDS = 5.0
_MESSAGE_TRY_SECONDS = 60.0
_BY_HAND_SECONDS = 30.0
END_IS_FINAL_SECONDS = 30.0


def _active_members(app):
    state = app.desired_state.load()
    members = {(row.name, row.member or row.name) for row in state.harnesses
               if not row.headless and row.status == "running"}
    pending = {(r.resource_key, r.provenance.resource_token) for r in state.lifecycle_receipts
               if r.domain == "harness" and not r.completed}
    for resource in state.lifecycle_resources:
        if resource.domain == "harness" and (resource.resource_key, resource.resource_token) in pending:
            payload = resource.payload
            if payload.get("headless") is False and payload.get("name"):
                members.add((payload["name"], payload.get("member") or payload["name"]))
    for name, member in members:
        agent = app.agents.get(name)
        if agent is not None:
            yield agent.agent_id, member


def member_supervisor(app):
    with _supervisor_lock:
        supervisor = getattr(app, "_member_terminal_supervisor", None)
        if supervisor is None:
            supervisor = PrivateCoreSupervisor(
                app.mobe_home, lock=load_bundled_hc_lock(),
                active_launch_rows_source=lambda: _active_members(app),
            )
            app._member_terminal_supervisor = supervisor
        return supervisor


def launch_resource_token(state, row):
    resource_key = f"harness:{row.harness}:{row.member or row.name}"
    return next((r.resource_token for r in state.lifecycle_resources
                 if r.domain == "harness" and r.active and r.resource_key == resource_key), None)


def remember_member_binding(app, row, token, binding):
    if token and row.session_ref and binding.session_id == row.session_ref:
        app._member_terminal_bindings[token] = binding


def member_launch_binding(app, state, spec, token):
    key = f'harness:{spec.harness}:{spec.member or spec.name}'
    operation = next((r.operation_id for r in state.lifecycle_receipts
                      if r.domain == 'harness' and r.resource_key == key and not r.completed
                      and r.provenance.resource_token == token), None)
    if operation is None:
        return None
    actor = app._canonical_harness_uri(spec.name, spec)
    binding = app._agent_liveness.binding(actor)
    if (binding is not None and binding.operation_id == operation and binding.harness == spec.harness
            and binding.runtime == 'interactive' and binding.session_id == spec.session_ref):
        return binding
    return None


def shelve_member_launch(app, row, token, *, launch_binding=None):
    if not app.desired_state.shelve_terminal_launch(row, token):
        return False
    ended = launch_resource_token(app.desired_state.load(), row)
    Thread(target=_confirm_end, args=(app, ended), name="mobe-terminal-end", daemon=True).start()
    recovered = app._member_terminal_bindings.pop(token, None)
    if recovered is not None and recovered.session_id == row.session_ref:
        launch_binding = recovered
    if launch_binding is not None:
        app._agent_liveness.release(launch_binding.actor, expected_revision=launch_binding.revision)
    return True


def _confirm_end(app, token):
    told = False
    while not app.stop_event.wait(END_IS_FINAL_SECONDS):
        try:
            app.desired_state.confirm_terminal_end(token)
            return
        except Exception as error:  # noqa: BLE001 - tried again until it is stored or the daemon stops
            if not told:
                app._log("warn", "daemon", "member.terminal.end_not_confirmed", errorType=type(error).__name__)
            told = True


@dataclass(slots=True, eq=False)
class _Try:
    """One try to bring an Agent back: did its start begin, did that fail, is it over, is one more wanted."""

    by_hand: bool
    again: bool = False
    starting: bool = False
    failed: bool | None = None
    over: bool = False


@dataclass(slots=True)
class _HostRound:
    """The one start of the terminal host and the one wait for it in a restore round."""

    deadline: float
    over: Event = field(default_factory=Event)
    answered: bool = False
    problem: str | None = None


def _host_answers(supervisor):
    try:
        return supervisor.member_roles_snapshot(()) is not None
    except (OSError, ValueError, HcTransportError):
        return False


def _installed(app, supervisor, wanted):
    """Whether the installation ended in time; a request waits for it only for a while, the round longer."""
    while True:
        try:
            supervisor.viewer_executable()
            return True
        except TimeoutError:
            if not wanted():
                return False
        app.stop_event.wait(_HOST_POLL_SECONDS)


def _start_host(app, supervisor, wanted):
    """Start or take over the host; returns why no answer can come, or None when one still may.

    The installation comes first, so a stop meanwhile starts nothing.
    """
    problem = "is not installed and could not be installed"
    try:
        with _host_start_lock:
            if _host_answers(supervisor):
                return None
            if not _installed(app, supervisor, wanted):
                return "is still being installed"
            problem = None
            if wanted():
                supervisor.ensure_running(wanted=wanted)
    except Exception as error:  # noqa: BLE001 - the caller asks the host and writes the reason
        if isinstance(error, (HcStartFailedError, HcGenerationIncompatibleError)):
            problem = "could not be started"
        app._log("warn", "daemon", "member.terminal.host_start_failed",
                 errorType=type(error).__name__, error=str(error)[:300])
    return problem


def _launch_name(row):
    return row.harness, row.name, row.member or row.name


def _host_answered_in_round(app, supervisor):
    """The round's shared result: does the host answer before the time is over, and if not, why."""
    deadline = getattr(app, "_restore_deadline", 0.0) - _RELAUNCH_RESERVE_SECONDS

    def wanted():
        if app.stop_event.is_set() or monotonic() >= deadline:
            return False
        running = {_launch_name(row) for row in app.desired_state.interactive_member_specs()}
        return any(not spec.headless and _launch_name(spec) in running for spec in app._restore_targets)

    with _host_round_lock:
        current = getattr(app, "_host_round", None)
        leads = current is None or current.deadline != deadline
        if leads:
            current = app._host_round = _HostRound(deadline)
    if not leads:
        while not current.over.wait(_HOST_POLL_SECONDS):
            if app.stop_event.is_set() or monotonic() >= deadline:
                break
        return current
    try:
        if wanted():
            current.problem = _start_host(app, supervisor, wanted)
        while not (answers := _host_answers(supervisor)) and current.problem is None and wanted():
            app.stop_event.wait(_HOST_POLL_SECONDS)
        current.answered = answers
    finally:
        current.over.set()
    return current


def _start_command(row):
    member = f" --member {quote(row.member)}" if row.member and row.member != row.name else ""
    return f"mobe agent start {row.harness} --name {quote(row.name)}{member}"


def _remember_not_restored(app, row, token, reason):
    if app.stop_event.is_set() or launch_resource_token(app.desired_state.load(), row) != token:
        return
    message = (f"This Agent was not started again after the daemon restart: the terminal host {reason}. "
               f"The next message to it tries again; to start it by hand, run `{_start_command(row)}`.")
    app._log("error", "daemon", "member.terminal.not_restored", member=row.member or row.name, detail=message)
    app.__dict__.setdefault("_not_restored", {})[app._canonical_harness_uri(row.name, row)] = (row.name, token, {
        "operationId": f"restore:{uuid4().hex}", "code": ipc_errors.HARNESS_START_FAILED,
        "message": message, "failedAtMs": time_ns() // 1_000_000,
    }, reason)


def _row_of_launch(state, token):
    """The running row of that launch, or None once it was stopped, changed or deleted."""
    return next((row for row in state.harnesses if row.status == "running"
                 and launch_resource_token(state, row) == token), None)


def waits_for_a_message(app, address):
    """Whether a refused restore stands for *address*; the runtime has no record of that member then."""
    entry = app.__dict__.get("_not_restored", {}).get(address)
    return entry is not None and _row_of_launch(app.desired_state.load(), entry[1]) is not None


def not_restored_failure(app, name, state, running):
    """Why a member of *name* did not come back; *running* tells by address which members run."""
    tries = app.__dict__.get("_restoring_on_message", {})
    for address, (owner, token, failure, _reason) in tuple(app.__dict__.get("_not_restored", {}).items()):
        under_way = tries.get(address)
        if under_way is not None and under_way.starting:
            continue
        if owner == name and not running.get(address) and _row_of_launch(state, token) is not None:
            return failure
    return None


def restore_on_message(app, address):
    """A message arrived; an Agent the restore could not bring back is tried once more, off this thread."""
    if address in app.__dict__.get("_not_restored", {}) and not app.stop_event.is_set():
        _begin_try(app, address, by_hand=False)


def _begin_try(app, address, *, by_hand):
    """One try at a time; None when one is under way, and a message then asks for one more after it."""
    with _host_round_lock:
        tries = app.__dict__.setdefault("_restoring_on_message", {})
        under_way = tries.get(address)
        if under_way is not None:
            under_way.again = under_way.again or not by_hand
            return None
        begun = tries[address] = _Try(by_hand)
    Thread(target=_restore_again, args=(app, address, begun), name="mobe-restore-on-message", daemon=True).start()
    return begun


def _refused_restore(app, name, harness, member):
    """The refused restore of that member whose launch is still wanted: address, row, token and reason."""
    state = app.desired_state.load()
    for address, (owner, token, _failure, reason) in tuple(app.__dict__.get("_not_restored", {}).items()):
        row = _row_of_launch(state, token) if owner == name else None
        if row is not None and harness in (None, row.harness) and (row.member or row.name) == member:
            return address, row, token, reason
    return None


def _try_by_hand(app, address):
    """The try whose start began, or None when this start's own try is over or a bound is reached."""
    until = monotonic() + _BY_HAND_SECONDS
    mine = None
    while monotonic() < until and not app.stop_event.is_set():
        mine = mine or _begin_try(app, address, by_hand=True)
        seen = mine or app._restoring_on_message.get(address)
        if seen is not None and seen.starting:
            return seen
        if mine is not None and mine.over:
            return None
        app.stop_event.wait(_HOST_POLL_SECONDS / 10)
    return None


def start_failed(app, begun, seconds):
    """Whether the start of that try failed; one without a result after *seconds* did not."""
    until = monotonic() + seconds
    while (begun is not None and begun.failed is None and not begun.over
           and monotonic() < until and not app.stop_event.wait(_HOST_POLL_SECONDS / 10)):
        continue
    return begun is not None and begun.failed is True


def restore_by_hand(app, name, harness, member, session_ref=None):
    """The row a start by hand brings back and its try, or None when the ordinary launch is to do it.

    That is so when no refused restore stands for that member, when its program
    turned out to have ended by itself, and when its settings or a missing program
    refused it: the ordinary launch then gives that reason.  A stop by the user removes the row instead.
    Raises the reason when nothing was started.
    """
    found = _refused_restore(app, name, harness, member)
    if found is None or _runs(app, found[1]):
        return None
    address, row, token, _reason = found
    if session_ref not in (None, row.session_ref):
        raise DaemonRequestError(
            AgentAlreadyRunning.code,
            f"This Agent is saved with another conversation ({row.session_ref}). Nothing was started. "
            f"Run `mobe agent stop {quote(name)}` first, then start it with the conversation you want.",
        )
    begun = _try_by_hand(app, address)
    state = app.desired_state.load()
    if _row_of_launch(state, token) is None:
        now = next((item for item in state.harnesses
                    if (item.harness, item.name, item.member) == (row.harness, row.name, row.member)), None)
        if now is None:
            raise DaemonRequestError(
                ipc_errors.HARNESS_START_FAILED,
                "The Agent was stopped or deleted while it was being started. It was not started again.",
            )
        return (row, begun) if begun is not None and now.status == "failed" else None
    if begun is not None or _runs(app, row):
        return row, begun
    still = _refused_restore(app, name, harness, member)
    raise DaemonRequestError(
        ipc_errors.TERMINAL_HOST_UNAVAILABLE,
        f"The Agent was not started: the terminal host {still[3] if still else 'gave no result in time'}. "
        "Nothing changed; it keeps its conversation.",
    )


def _runs(app, row):
    key = f"{row.harness}:{row.member or row.name}"
    return any(item["id"] == key and item["running"] for item in app._harnesses.status())


def retry_for_waiting_message(app, row):
    """The round gave up on *row* and let it go; try once if a message waits or came while it was held."""
    address = app._canonical_harness_uri(row.name, row)
    if address not in app.__dict__.get("_not_restored", {}):
        return
    if address in app.__dict__.get("_restoring_on_message", {}):
        restore_on_message(app, address)
        return
    agent = app.agents.get(row.name)
    has_work = getattr(app._inbox, "has_pending_work", None)
    itself = row.member in (None, row.name)
    if (itself and agent is not None and app._pending_restore_work(agent)) or (callable(has_work) and has_work(address)):
        restore_on_message(app, address)


def _restore_again(app, address, begun):
    try:
        _restore_once_more(app, address, begun)
    except Exception as error:  # noqa: BLE001 - the message stays; the next one tries again
        app._log("warn", "daemon", "member.terminal.message_start_failed", actor=address,
                 errorType=type(error).__name__, error=str(error)[:300])
    with _host_round_lock:
        app._restoring_on_message.pop(address)
        begun.over = True
    if begun.again:
        restore_on_message(app, address)


def _ask_to_restore(app, row, token, wanted):
    """Ask under an id of its own: the runtime keeps the outcome of an id, also a refusal."""
    settlement_id = f"harness:restore:{uuid4().hex}"
    return settlement_id, app._restore_after_the_round(row, token, settlement_id, wanted)


def _restore_once_more(app, address, begun):
    entry = app._not_restored.get(address)
    if entry is None:
        return
    row = _row_of_launch(app.desired_state.load(), entry[1])
    if row is None or _runs(app, row):
        app._not_restored.pop(address, None)
        return
    until = monotonic() + _MESSAGE_TRY_SECONDS
    problem = _start_host(app, member_supervisor(app),
                          lambda: not app.stop_event.is_set() and monotonic() < until)
    concluded = _HostRound(app._restore_deadline - _RELAUNCH_RESERVE_SECONDS, problem=problem)
    concluded.over.set()
    with _host_round_lock:
        app._host_round = concluded
    wanted = "by-hand" if begun.by_hand else "message"
    settlement_id, started = _ask_to_restore(app, row, entry[1], wanted)
    if started is None and not app.stop_event.wait(_HOST_POLL_SECONDS):
        settlement_id, started = _ask_to_restore(app, row, entry[1], wanted)
    if started is None:
        return
    begun.starting = started
    until = monotonic() + 2 * START_TIMEOUT_SECONDS_DEFAULT
    while (started and app._harnesses.restore_result(settlement_id) is None
           and monotonic() < until and not app.stop_event.wait(_HOST_POLL_SECONDS / 10)):
        continue
    result = app._harnesses.restore_result(settlement_id) if started else None
    begun.failed = None if result is None else result.failed > 0
    if app._not_restored.get(address) is entry:
        app._not_restored.pop(address, None)


def _read_member(app, row, token, read, unknown):
    """What *read* gives; it is asked again once a host that gave no answer does.  Says why if it stays unknown."""
    reason = "gave no clear state for its terminal"
    try:
        supervisor = member_supervisor(app)
        result = read(supervisor)
        if unknown(result) and not _host_answers(supervisor):
            shared = _host_answered_in_round(app, supervisor)
            if not shared.answered or not _host_answers(supervisor):
                reason = shared.problem or "did not answer"
        if unknown(result):
            result = read(supervisor)
        if not unknown(result):
            return result
    except (OSError, ValueError, HcTransportError):
        result = None
    app._log("warn", "daemon", "member.terminal.restore_deferred", member=row.member or row.name)
    _remember_not_restored(app, row, token, reason)
    return result


def restore_member(app, state, row):
    if row.headless or row.harness not in {"claude", "pi", "codex", "agy"}:
        return True
    agent = app.agents.get(row.name)
    token = launch_resource_token(state, row)
    if agent is None or not token:
        return False
    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    snapshot = _read_member(app, row, token, lambda host: host.member_snapshot(key),
                            lambda snapshot: reconcile_snapshot(key, row.status, snapshot).action == "defer")
    if snapshot is None:
        return False
    action = reconcile_snapshot(key, row.status, snapshot).action
    return action == "adopt" or (action in ("relaunch", "retain-stopped") and restorable(app, row))


def _unread(app, member, error):
    app._log("warn", "daemon", "member.terminal.running_unread", member=member, errorType=type(error).__name__)


def member_may_run(app, spec):
    """Whether this member may already have a program: then nothing new has to be launched for it.

    What cannot be read counts as not running: the caller then refuses, which starts and stops nothing.
    """
    member = spec.member or spec.name
    harnesses = app._harnesses
    try:
        rows = harnesses.status() if harnesses is not None else ()
    except Exception as error:  # noqa: BLE001 - the terminal below may still show the program
        _unread(app, member, error)
        rows = ()
    for row in rows:
        named = row.get("member") or str(row.get("id", "")).partition(":")[2] or row.get("name")
        if (row.get("runtime") == spec.harness and row.get("name") == spec.name and named == member
                and (row.get("running") or row.get("starting"))):
            return True
    try:
        agent = app.agents.get(spec.name)
        if agent is None:
            return False
        snapshot = member_supervisor(app).member_snapshot(MemberTerminalKey(agent.agent_id, member, "tui"))
    except Exception as error:  # noqa: BLE001 - see the docstring
        _unread(app, member, error)
        return False
    ended = (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST)
    return any(item.evidence not in ended for item in snapshot or ())


def _ended_row(app, address):
    """The row of a member whose program ended by itself; a stop by the user removes the row."""
    rows = [row for row in app.desired_state.load().harnesses if app._canonical_harness_uri(row.name, row) == address]
    return rows[0] if len(rows) == 1 and rows[0].status == "stopped" else None


def start_ended_member(app, address):
    """A message arrived for a member whose program ended by itself; a daemon that stops starts nothing."""
    row, since = None, start_mark(app)
    try:
        row = None if app.stop_event.is_set() else _ended_row(app, address)
        if row is not None:
            asked = EXPECTED_ROW.set(desired_generation(row))
            try:
                app.start_agent({"name": row.name, "member": row.member or row.name, "harness": row.harness})
            finally:
                EXPECTED_ROW.reset(asked)
    except Exception as error:  # noqa: BLE001 - the message stays in the inbox and the next one tries again
        app._log("warn", "daemon", "member.terminal.message_start_failed", actor=address,
                 errorType=type(error).__name__, code=getattr(error, "code", None))
        if row is not None:
            record_refused_start(app, row, error, since)


def message_reader(app, address):
    """The member that reads mail sent to *address*: for an Agent's own address, the entry of its cell."""
    agent = app.agents.get(address)
    entry = app._harness_entry_member(agent) if agent is not None and agent.uri == address else None
    if entry is None or entry == address:
        return address
    return app._agent_address(member_actor_uri(agent.actor, entry), agent.owner)


def has_unread(app, inbox, address, *, taken=True):
    """Whether a message waits for this member; with ``taken=False`` only one that nobody has read yet."""
    parsed = parse_agent_uri(address)
    named = member_actor_parts(parsed[2]) if parsed is not None else None
    agent = app.agents.get(named[0]) if named is not None else None
    sources = {address} if agent is None else {address, agent.uri}
    waiting = inbox.has_pending_work if taken else {row[0] for row in inbox.unfetched_recipient_stats()}.__contains__
    return any(waiting(source) and message_reader(app, source) == address for source in sources)


def announce_unread(app):
    """Once a restore is done, a member's unread messages count as one arrival."""
    connector = getattr(app, "_member_terminal_connector", None)
    if connector is None or app._inbox is None:
        return
    for address in {app._canonical_harness_uri(row.name, row) for row in app.desired_state.load().harnesses}:
        if has_unread(app, app._inbox, address):
            connector.notices.arrived(address)


def live_terminal_digest(app, agent_id, member):
    key = MemberTerminalKey(agent_id, member, "tui")
    snapshot = member_supervisor(app).member_snapshot(key)
    decision = reconcile_snapshot(key, "running", snapshot)
    if decision.action != "adopt":
        return None
    return next(item.spec_digest for item in snapshot if item.ref == decision.observed_ref)


def _resolve_attach(app, params):
    agent = app.agents.get(params["name"])
    if agent is None:
        raise DaemonRequestError(ipc_errors.AGENT_NOT_FOUND, "Agent does not exist.")
    member = params.get("member", agent.actor)
    state = app.desired_state.load()
    rows = [row for row in state.harnesses if row.name == agent.actor and (row.member or row.name) == member
            and not row.headless and row.harness in {"claude", "pi", "codex", "agy"} and row.status == "running"]
    if not rows:
        return {"state": "ended"}, None
    if len(rows) != 1:
        return {"state": "pending"}, None
    row = rows[0]
    token = launch_resource_token(state, row)
    key = MemberTerminalKey(agent.agent_id, member, "tui")
    supervisor = member_supervisor(app)
    snapshot = supervisor.member_snapshot(key)
    decision = reconcile_snapshot(key, row.status, snapshot)
    action = decision.action
    observed = next((item for item in snapshot or () if item.ref == decision.observed_ref), None)
    if action == "retain-stopped":
        return {"state": "ended"}, None
    if not token or action != "adopt" or observed is None:
        return {"state": "pending"}, None
    current = app.desired_state.load()
    if row not in current.harnesses or launch_resource_token(current, row) != token:
        return {"state": "pending"}, None
    identity = (key.agent_id, member, key.role, token, observed.core_id, observed.ref, observed.launch_id)
    ref = sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    return {"state": "attach", "terminal": ref}, observed


def _check_operator_peer(app, peer_pid):
    """Refuse a viewer whose peer process is a terminal this daemon manages.

    This is a loop guard, not admission: a managed member terminal that
    attached to itself would feed its own output back.  Owner methods admit
    every local caller (#1637); this check stays because the loop is a
    functional fault whoever the caller is.  It reads only the terminals the
    connector holds.  The refusal carries LOCAL_OPERATOR_REQUIRED (KP-308).
    """
    connector = getattr(app, "_member_terminal_connector", None)
    if connector is not None and peer_pid is not None and connector.owns_peer(peer_pid):
        raise DaemonRequestError(ipc_errors.LOCAL_OPERATOR_REQUIRED, "Terminal viewer requires a local operator.")


def started_member_refs(app, spec):
    state = app.desired_state.load()
    member = spec.member or spec.name
    row = next((item for item in state.harnesses if item.name == spec.name and item.harness == spec.harness
                and (item.member or item.name) == member and not item.headless and item.status == "running"), None)
    if row is None or not row.session_ref:
        return {}
    result, _ = _resolve_attach(app, {"name": row.name, "member": member})
    return {"sessionRef": row.session_ref, **({"terminal": result["terminal"]} if "terminal" in result else {})}


def query_attach(app, params):
    _check_operator_peer(app, getattr(app._ipc_peer, "pid", None))
    with terminal_errors():
        result, _ = _resolve_attach(app, params)
    return result


def start_viewer(app, params, terminal_ref, tty_fd, peer_pid):
    _check_operator_peer(app, peer_pid)
    if query_attach(app, params).get("terminal") != terminal_ref:
        raise DaemonRequestError(ipc_errors.TERMINAL_HOST_UNAVAILABLE, "Member terminal changed before attach.")
    supervisor = member_supervisor(app)
    with terminal_errors():
        executable = supervisor.viewer_executable()
        result, observed = _resolve_attach(app, params)
        if observed is None or result.get("terminal") != terminal_ref:
            raise DaemonRequestError(ipc_errors.TERMINAL_HOST_UNAVAILABLE, "Member terminal changed before attach.")
        return supervisor.start_viewer(executable, observed.ref, tty_fd)
