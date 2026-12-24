"""Compose the private terminal host with the daemon's durable member launch rows."""

from hashlib import sha256
import json
from threading import Lock
from time import monotonic, time_ns
from uuid import uuid4

from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey
from mobe.kernel import DaemonRequestError, ipc_errors, member_actor_parts, member_actor_uri, parse_agent_uri

from . import HcTransportError, PrivateCoreSupervisor, load_bundled_hc_lock, terminal_errors


_supervisor_lock = Lock()
_host_start_lock = Lock()
_HOST_POLL_SECONDS = 0.5
_RELAUNCH_RESERVE_SECONDS = 5.0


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
    recovered = app._member_terminal_bindings.pop(token, None)
    if recovered is not None and recovered.session_id == row.session_ref:
        launch_binding = recovered
    if launch_binding is not None:
        app._agent_liveness.release(launch_binding.actor, expected_revision=launch_binding.revision)
    return True


def _host_answers(app, key, wanted):
    """Whether the terminal host answers for *key* in this restore round.

    After a machine restart no host runs, and one that hangs may answer later.
    The Agents of a round share one start; then each one asks again until shortly
    before the round ends, or until nobody wants this Agent any more.
    """
    supervisor = member_supervisor(app)
    if supervisor.member_snapshot(key) is not None:
        return True
    with _host_start_lock:
        if (supervisor.member_snapshot(key) is None
                and getattr(app, "_host_start_round", None) != app._restore_deadline):
            app._host_start_round = app._restore_deadline
            try:
                supervisor.ensure_running()
            except Exception as error:  # noqa: BLE001 - whatever the reason, the host may still answer in this round
                app._log("warn", "daemon", "member.terminal.host_start_failed", member=key.member,
                         errorType=type(error).__name__, error=str(error)[:300])
    while supervisor.member_snapshot(key) is None:
        if app.stop_event.is_set() or not wanted():
            return False
        if monotonic() >= app._restore_deadline - _RELAUNCH_RESERVE_SECONDS:
            app._log("error", "daemon", "member.terminal.not_restored", member=key.member,
                     detail="The terminal host did not answer, so this Agent was not started again.")
            return False
        app.stop_event.wait(_HOST_POLL_SECONDS)
    return True


def _remember_not_restored(app, agent, row):
    """The Agent keeps its row, says why it does not run, and the next message tries again."""
    app.__dict__.setdefault("_not_restored", set()).add(app._canonical_harness_uri(row.name, row))
    app.__dict__.setdefault("_refused_starts", {})[agent.actor] = (agent.entity_token, {
        "operationId": f"restore-refused:{uuid4().hex}", "code": ipc_errors.HARNESS_START_FAILED,
        "message": "The terminal host did not answer after the daemon restart, so this Agent was not started again. "
                   "The next message to it tries again.",
        "failedAtMs": time_ns() // 1_000_000,
    })


def _forget_not_restored(app, agent, row):
    address = app._canonical_harness_uri(row.name, row)
    if address in app.__dict__.get("_not_restored", ()):
        app._not_restored.discard(address)
        app._refused_starts.pop(agent.actor, None)


def restore_member(app, state, row):
    if row.headless or row.harness not in {"claude", "pi", "codex", "agy"}:
        return True
    agent = app.agents.get(row.name)
    token = launch_resource_token(state, row)
    if agent is None or not token:
        return False
    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    try:
        if not _host_answers(app, key, lambda: launch_resource_token(app.desired_state.load(), row) == token):
            if (launch_resource_token(app.desired_state.load(), row) == token
                    and not app.stop_event.is_set()):
                _remember_not_restored(app, agent, row)
            return False
        _forget_not_restored(app, agent, row)
        supervisor = member_supervisor(app)
        snapshot = supervisor.member_snapshot(key)
    except (OSError, ValueError, HcTransportError):
        app._log("warn", "daemon", "member.terminal.restore_deferred", member=key.member)
        return False
    decision = reconcile_snapshot(key, row.status, snapshot)
    if decision.action == "retain-stopped" and shelve_member_launch(app, row, token):
        observed = next(item for item in snapshot if item.ref == decision.observed_ref)
        if observed.launch_id:
            try:
                supervisor.stop_member_terminal(observed, ended_only=True)
            except (OSError, RuntimeError, HcTransportError):
                app._log("warn", "daemon", "member.terminal.cleanup_deferred", member=key.member)
    return decision.action in ("relaunch", "adopt")


def _ended_row(app, address):
    """The row of a member whose program ended by itself; a stop by the user removes the row."""
    rows = [row for row in app.desired_state.load().harnesses if app._canonical_harness_uri(row.name, row) == address]
    return rows[0] if len(rows) == 1 and rows[0].status == "stopped" else None


def _restore_again(app, address):
    """Restore a member the terminal host gave no answer for; one that still lives is adopted, not started twice.

    One that ended meanwhile gets the row of an ended program here, which the caller then starts.
    """
    row = next((row for row in app.desired_state.load().harnesses
                if row.status == "running" and app._canonical_harness_uri(row.name, row) == address), None)
    if row is None:
        app._not_restored.discard(address)
        return
    member_supervisor(app).ensure_running()
    app._restore_after_the_round(row)


def start_ended_member(app, address):
    try:
        if address in app.__dict__.get("_not_restored", ()):
            _restore_again(app, address)
        row = _ended_row(app, address)
        if row is not None:
            app.start_agent({"name": row.name, "member": row.member or row.name, "harness": row.harness})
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


def has_unread(app, inbox, address):
    parsed = parse_agent_uri(address)
    named = member_actor_parts(parsed[2]) if parsed is not None else None
    agent = app.agents.get(named[0]) if named is not None else None
    sources = {address} if agent is None else {address, agent.uri}
    return any(inbox.has_pending_work(source) and message_reader(app, source) == address for source in sources)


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
