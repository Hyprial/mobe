"""Compose the private terminal host with the daemon's durable member launch rows."""

from hashlib import sha256
import json
from threading import Lock

from mobe.core.app.lifecycle.program_check import EXPECTED_ROW, record_refused_start, restorable, start_mark
from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.identity import desired_generation
from mobe.kernel import DaemonRequestError, ipc_errors, member_actor_parts, member_actor_uri, parse_agent_uri

from . import HcTransportError, PrivateCoreSupervisor, load_bundled_hc_lock, terminal_errors


_supervisor_lock = Lock()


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


def restore_member(app, state, row):
    if row.headless or row.harness not in {"claude", "pi", "codex", "agy"}:
        return True
    agent = app.agents.get(row.name)
    token = launch_resource_token(state, row)
    if agent is None or not token:
        return False
    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    try:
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
    return decision.action == "adopt" or (decision.action == "relaunch" and restorable(app, row))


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
    row, since = None, start_mark(app)
    try:
        row = _ended_row(app, address)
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
