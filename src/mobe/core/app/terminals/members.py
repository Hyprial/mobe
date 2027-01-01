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
neither does one whose Agent the user stops or deletes meanwhile.  One that names the
saved conversation gets the check of an ordinary start before its try begins: a missing
conversation is refused, never replaced, and the Agent stays as it was.  While the host is
silent nobody knows whether the program still runs: the start fails with that reason
and changes nothing.  A try that is not over after ``_BY_HAND_SECONDS`` goes on, and one
whose start is accepted may still wait for a free start thread, so the answer then is that
the Agent is still being started.  While a try is under way the Agent list says "starting"
instead of the reason of the last one.

Which member reads the mail of an Agent may become known only after the round.  An Agent
the round gave up on before that is looked at once more when it is known.  That wait ends
after ``_ENTRY_WAIT_SECONDS``; the Agent then waits for the next message.  A message to a
member that is not the entry of its cell is refused, so the reason in the Agent list
promises no try to such a member.

Known limits: a message that waits behind other starts reads the Agent only when its turn
comes; a try started for one entry member goes on when the entry changes meanwhile; one
message may give two tries, one at its arrival and one when the round lets the Agent go.

A start that really fails while the daemon begins to stop is not stored as failed; the
next daemon tries that Agent once more.

For an Agent that waits for its user to choose a model (#3026) the host is asked once and not
started; if it does not answer then, a program that still runs is left to the next daemon.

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

from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.identity import AgentAlreadyRunning
from mobe.kernel import (
    START_TIMEOUT_SECONDS_DEFAULT, DaemonRequestError, hc_holder_pipe_present, ipc_errors, member_actor_parts,
    member_actor_uri, parse_agent_uri,
)

from . import (
    HcGenerationIncompatibleError, HcTransportError, PrivateCoreSupervisor, load_bundled_hc_lock, terminal_errors,
    probe_socket_alive,
)
from .old_codex import NOT_CONFIRMED, end_old_codex
from .supervisor.supervisor import HcStartFailedError


_supervisor_lock = Lock()
_host_round_lock = Lock()
_host_start_lock = Lock()
_HOST_POLL_SECONDS = 0.5
_RELAUNCH_RESERVE_SECONDS = 5.0
_MESSAGE_TRY_SECONDS = 60.0
_BY_HAND_SECONDS = 30.0
_ENTRY_WAIT_SECONDS = 300.0
END_IS_FINAL_SECONDS = 30.0
_OLD_END_UNCONFIRMED = "could not confirm the end of the program from before the update"


class SessionInUse(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True

    def __init__(self, message):
        super().__init__(ipc_errors.MODEL_SESSION_BUSY, message)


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


def interrupted_connector(app, token):
    return bool(token and token in getattr(app, "_interrupted_connector_tokens", ()))


def resumed_terminal_id(token, digest):
    """Recover the launch identity of the single explicit resume that acquired this fresh fence."""
    from uuid import NAMESPACE_OID, uuid5

    return uuid5(NAMESPACE_OID, f"mobe:external:resume:{token}:{digest}")


def _preserved_unknown_terminals(app):
    return tuple(app.__dict__.get("_preserved_unknown_terminals", ()))


def member_supervisor(app):
    with _supervisor_lock:
        supervisor = getattr(app, "_member_terminal_supervisor", None)
        if supervisor is None:
            supervisor = PrivateCoreSupervisor(
                app.mobe_home, lock=load_bundled_hc_lock(),
                active_launch_rows_source=lambda: _active_members(app),
                preserved_terminals_source=lambda: _preserved_unknown_terminals(app),
            )
            app._member_terminal_supervisor = supervisor
        return supervisor


def launch_resource_token(state, row):
    resource_key = f"harness:{row.harness}:{row.member or row.name}"
    return next((r.resource_token for r in state.lifecycle_resources
                 if r.domain == "harness" and r.active and r.resource_key == resource_key), None)


def active_launch_operation(state, spec, token):
    key = f"harness:{spec.harness}:{spec.member or spec.name}"
    return next((r.operation_id for r in state.lifecycle_receipts
                 if r.domain == "harness" and r.resource_key == key and not r.completed
                 and r.provenance.resource_token == token), None)


def pi_session_holder(app, spec, session_ref, *, supervisor=None, running=()):
    """The other member of this Agent whose live terminal has the Pi conversation *session_ref* open.

    The terminals decide, so a restarted daemon knows it too. *supervisor* is given by a start that is about to open
    the conversation; it may not go on without an answer from the terminal host.
    """
    if spec.harness != "pi" or spec.headless or session_ref is None:
        return None
    own = spec.member or spec.name
    others = {row.member or row.name: row.member for row in (*app.desired_state.load().harnesses, *running)
              if (row.harness, row.name, row.session_ref) == ("pi", spec.name, session_ref) and not row.headless}
    others.pop(own, None)
    if not others:
        return None
    agent_id = app.agents.require(spec.name).agent_id
    host = supervisor or member_supervisor(app)
    for name, member in others.items():
        rows = host.member_snapshot(MemberTerminalKey(agent_id, member, "tui"))
        if rows is None and supervisor is not None:
            raise RuntimeError("Cannot verify which member has this conversation open")
        if any(row.evidence is not TerminalEvidence.PROGRAM_ENDED for row in rows or ()):
            return name
    return None


def refuse_session_in_use(app, spec, session_ref, holder):
    """Refuse the start; the log and ``agent.list`` say it too, for a start that nobody waits for.

    Only the refused member is remembered. ``agent.list`` asks the terminals who has the conversation at that moment.
    """
    own = spec.member or spec.name
    agent = app.agents.require(spec.name)
    app.__dict__.setdefault("_refused_for_session", {})[(agent.agent_id, own)] = True
    app._log("warn", "daemon", "member.terminal.session_in_use", member=own, usedBy=holder, sessionRef=session_ref)
    raise SessionInUse(f"The conversation {session_ref} is in use by member {holder}. Stop that member, or start "
                       f"{own} without --resume to open a new conversation.")


def remember_member_binding(app, row, token, binding):
    if token and row.session_ref and binding.session_id == row.session_ref:
        app._member_terminal_bindings[token] = binding


def member_launch_binding(app, state, spec, token):
    from mobe.core.app.application.model_binding.waiting import refuse_launch

    refuse_launch(app, spec)
    operation = active_launch_operation(state, spec, token)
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


def clear_ended_member_binding(app, agent, spec, before, socket) -> bool:
    target = spec.member or spec.name
    who = (agent.agent_id, target)
    pending = app.__dict__.setdefault("_old_codex_pending_shelve", {})
    if app.__dict__.get("_old_codex", {}).get(who) != "ended":
        pending.pop(who, None)
        return False
    state = app.desired_state.load()
    row = next((r for r in state.harnesses if (r.harness, r.name, r.member or r.name, r.status)
                == (spec.harness, spec.name, target, "running")), None)
    current_token = None if row is None else launch_resource_token(state, row)
    if before != "ended":
        if current_token:
            pending[who] = current_token
        else:
            pending.pop(who, None)
            return False
    expected_token = pending.get(who)
    if not expected_token or row is None or current_token != expected_token:
        pending.pop(who, None)
        return False
    snapshot = member_supervisor(app).member_snapshot(MemberTerminalKey(agent.agent_id, target, "tui"))
    is_named_pipe = str(socket).lower().startswith("\\\\.\\pipe\\")
    if snapshot is None:
        if probe_socket_alive(socket) or (is_named_pipe and hc_holder_pipe_present(socket)):
            return False
    elif not all(r.evidence in (TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST) for r in snapshot):
        return False
    shelved = shelve_member_launch(
        app, row, expected_token, launch_binding=member_launch_binding(app, state, row, expected_token),
    )
    if shelved:
        pending.pop(who, None)
    return shelved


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


def _not_restored_message(app, row, reason):
    agent, start = app.agents.get(row.name), f"o start it by hand, run `{_start_command(row)}`."
    known = agent is not None and app._harness_entry_member(agent) is not None
    reads_mail = not known or message_reader(app, agent.uri) == app._canonical_harness_uri(row.name, row)
    return (f"This Agent was not started again after the daemon restart: the terminal host {reason}. "
            + (f"The next message to it tries again; t{start}" if reads_mail else f"T{start}"))


def _remember_not_restored(app, row, token, reason):
    if app.stop_event.is_set() or launch_resource_token(app.desired_state.load(), row) != token:
        return
    message = _not_restored_message(app, row, reason)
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
    for address, (owner, token, failure, reason) in tuple(app.__dict__.get("_not_restored", {}).items()):
        if address in tries or owner != name or running.get(address):
            continue
        row = _row_of_launch(state, token)
        if row is not None:
            return {**failure, "message": _not_restored_message(app, row, reason)}
    return None


def with_tries_under_way(app, run_states):
    """The run states by Agent; one that does not run is "starting" while a try to bring it back is under way."""
    shown = dict(run_states)
    for address in tuple(app.__dict__.get("_restoring_on_message", {})):
        entry = app.__dict__.get("_not_restored", {}).get(address)
        agent = app.agents.get(entry[0]) if entry is not None else None
        row = shown.get(agent.uri) if agent is not None else None
        if row is not None and row["state"] in ("unknown", "not-running"):
            shown[agent.uri] = {**row, "state": "starting", "baseState": "starting", "reason": "start-pending",
                                "certainty": "observed", "observationHealth": "current"}
    return shown


def restore_on_message(app, address):
    """A message arrived; the member that reads it is tried once more if the restore could not bring it back."""
    if app.__dict__.get("_not_restored") and parse_agent_uri(address) is not None:
        _try_for_message(app, message_reader(app, address))


def _try_for_message(app, address):
    """One more try for the member at *address*, off this thread."""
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
    """The try whose start began or that is still under way at the bound; None when this start's own is over."""
    until = monotonic() + _BY_HAND_SECONDS
    mine = None
    while True:
        mine = mine or _begin_try(app, address, by_hand=True)
        seen = mine or app._restoring_on_message.get(address)
        over = seen is not None and seen.over
        if seen is not None and seen.starting:
            return seen
        if mine is not None and over:
            return None
        if monotonic() >= until or app.stop_event.wait(_HOST_POLL_SECONDS / 10):
            return None if over else seen


def start_failed(app, begun, seconds):
    """Whether the start of that try failed; one without a result after *seconds* did not."""
    until = monotonic() + seconds
    while (begun is not None and begun.failed is None and not begun.over
           and monotonic() < until and not app.stop_event.wait(_HOST_POLL_SECONDS / 10)):
        continue
    return begun is not None and begun.failed is True


def restore_by_hand(app, name, harness, member, session_ref=None):
    """The row a start by hand brings back and its try, or None when the ordinary launch is to do it.

    That is so when no refused restore stands for that member, and when its program
    turned out to have ended by itself.  A stop by the user removes the row instead.
    A try that has not begun its start is still under way and may start the Agent later.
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
    if session_ref is not None:
        app._require_resumable_session(row, session_ref)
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
        return (row, begun) if now.status == "failed" else None
    if app.stop_event.is_set() and not (begun is not None and begun.starting):
        raise DaemonRequestError(
            ipc_errors.HARNESS_RUNTIME_CLOSING,
            "mobe is stopping, so this start was given up. The Agent keeps its conversation.",
        )
    if begun is not None or _runs(app, row):
        return row, begun
    still = _refused_restore(app, name, harness, member)
    if still is not None and still[3] == _OLD_END_UNCONFIRMED:
        raise DaemonRequestError(ipc_errors.TERMINAL_STILL_FINISHING, NOT_CONFIRMED)
    raise DaemonRequestError(
        ipc_errors.TERMINAL_HOST_UNAVAILABLE,
        f"The Agent was not started{f': the terminal host {still[3]}' if still else ''}. "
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
        _try_for_message(app, address)
        return
    agent = app.agents.get(row.name)
    entry_is_known = agent is None or app._harness_entry_member(agent) is not None
    itself = row.member in (None, row.name)
    if (itself and agent is not None and app._pending_restore_work(agent)) or (
            app._inbox is not None and has_unread(app, app._inbox, address)):
        _try_for_message(app, address)
    elif not entry_is_known:
        _wait_for_the_entry(app, row.name, address)


def _wait_for_the_entry(app, name, address):
    """One wait at a time for each member address: any member of the Agent may turn out to be the entry."""
    with _host_round_lock:
        waiting = app.__dict__.setdefault("_waiting_for_the_entry", set())
        if address in waiting:
            return
        waiting.add(address)

    def wait():
        try:
            _try_once_the_entry_is_known(app, name, address)
        except Exception as error:  # noqa: BLE001 - the message stays; the next one tries again
            app._log("warn", "daemon", "member.terminal.message_start_failed", actor=address,
                     errorType=type(error).__name__, error=str(error)[:300])
        finally:
            waiting.discard(address)

    try:
        Thread(target=wait, name="mobe-restore-entry", daemon=True).start()
    except BaseException:
        waiting.discard(address)
        raise


def _try_once_the_entry_is_known(app, name, address):
    """Mail for the Agent may wait for this member, which nobody can tell before the entry is known."""
    until = monotonic() + _ENTRY_WAIT_SECONDS
    while address in app._not_restored and (agent := app.agents.get(name)) is not None:
        if app._harness_entry_member(agent) is not None:
            if app._inbox is not None and has_unread(app, app._inbox, address):
                _try_for_message(app, address)
            return
        if monotonic() >= until or app.stop_event.wait(_HOST_POLL_SECONDS):
            return


def _restore_again(app, address, begun):
    from mobe.core.app.application.messaging.subscription import notify_agent_directory

    owner = app._not_restored.get(address, (None,))[0]
    try:
        notify_agent_directory(app, owner)
        _restore_once_more(app, address, begun)
    except Exception as error:  # noqa: BLE001 - the message stays; the next one tries again
        app._log("warn", "daemon", "member.terminal.message_start_failed", actor=address,
                 errorType=type(error).__name__, error=str(error)[:300])
    with _host_round_lock:
        app._restoring_on_message.pop(address)
        begun.over = True
    if begun.again:
        _try_for_message(app, address)
    notify_agent_directory(app, owner)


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
    from mobe.core.app.application.model_binding.waiting import waits_for_model
    from mobe.core.app.application.actors.communications import allowed, native_allowed

    if row.harness != "external" and not native_allowed(app, row):
        return False
    if row.headless or row.harness not in {"claude", "pi", "codex", "agy", "external"}:
        return True
    agent = app.agents.get(row.name)
    token = launch_resource_token(state, row)
    if agent is None or not token:
        return False
    if row.harness == "external" and (interrupted_connector(app, token) or not allowed(app, agent, row)):
        return False
    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    if waits_for_model(app, row):
        snapshot = member_supervisor(app).member_snapshot(key)
        return reconcile_snapshot(key, row.status, snapshot).action == "adopt"
    if not end_old_codex(app, agent.agent_id, key.member, row.harness):
        _remember_not_restored(app, row, token, _OLD_END_UNCONFIRMED)
        return False
    snapshot = _read_member(app, row, token, lambda host: host.member_snapshot(key),
                            lambda snapshot: reconcile_snapshot(key, row.status, snapshot).action == "defer")
    return snapshot is not None and reconcile_snapshot(key, row.status, snapshot).action in (
        "adopt", "relaunch", "retain-stopped")


def _ended_launch(app, address):
    """A member whose program ended by itself: its row, the token of its launch and the identity of its Agent.

    A stop by the user removes the row.  An Agent created again under the same name has another identity.
    """
    state = app.desired_state.load()
    rows = [row for row in state.harnesses if app._canonical_harness_uri(row.name, row) == address]
    agent = app.agents.get(rows[0].name) if len(rows) == 1 and rows[0].status == "stopped" else None
    return None if agent is None else (rows[0], launch_resource_token(state, rows[0]), agent.entity_token)


def start_ended_member(app, address):
    """A message arrived for a member whose program ended by itself; a daemon that stops starts nothing.

    What the user stopped, deleted or created again before the launch is not started.  When the user chose
    a model of another program, that program starts in the same folder and takes the record over.
    """
    from mobe.core.app.application.model_binding.waiting import chosen_program, waits_for_model

    try:
        ended = None if app.stop_event.is_set() else _ended_launch(app, address)
        if ended is not None and ended[0].harness != "external" and not waits_for_model(app, ended[0]):
            row = ended[0]
            program = chosen_program(app, row)
            folder = {"cwd": row.cwd} if program != row.harness and row.cwd else {}
            app.start_agent({"name": row.name, "member": row.member or row.name, "harness": program, **folder},
                            still=lambda: not app.stop_event.is_set() and _ended_launch(app, address) == ended)
    except Exception as error:  # noqa: BLE001 - the message stays in the inbox and the next one tries again
        app._log("warn", "daemon", "member.terminal.message_start_failed", actor=address,
                 errorType=type(error).__name__, error=str(error)[:300])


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
    waiting = inbox.has_pending_native_work if taken else {
        row[0] for row in inbox.unfetched_recipient_stats(native_only=True)
    }.__contains__
    return any(waiting(source) and message_reader(app, source) == address for source in sources)


def announce_unread(app, rows=None):
    """Once a restore is done or *rows* got their model, a member's unread messages count as one arrival."""
    connector = getattr(app, "_member_terminal_connector", None)
    if connector is None or app._inbox is None:
        return
    for address in {app._canonical_harness_uri(row.name, row) for row in rows or app.desired_state.load().harnesses}:
        if has_unread(app, app._inbox, address):
            connector.notices.arrived(address, pending=address in connector._fresh)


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
