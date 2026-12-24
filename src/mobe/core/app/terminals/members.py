"""Compose the private terminal host with the daemon's durable member launch rows.

Where terminal Agents are not supported (Windows, #2772), ``restore_member``
does not ask the terminal host; the launch itself then refuses with its reason.
"""

from dataclasses import replace
from hashlib import sha256
import json
from threading import Lock

from mobe.core.runtime.harness import reconcile_snapshot
from mobe.core.runtime.ports import MemberTerminalKey
from mobe.kernel import DaemonRequestError, ipc_errors, process_exited_unreaped, terminal_agents_supported

from . import HcTransportError, PrivateCoreSupervisor, load_bundled_hc_lock, terminal_errors
from .supervisor.pair import observe_pair


_supervisor_lock = Lock()

_NOT_STOPPED = "Not stopped: the terminal service cannot be checked. Make sure it works, then stop it again."
_UNLISTED = "Not stopped: process {0} is still running, but the terminal service no longer lists it. End process {0}, then stop it again."
STOP_WAY_OUT = "If you still see that program, close it, then stop it again. If that is still refused, restart the computer."
_UNCONFIRMED = f"Not stopped: the terminal service no longer lists the program, and it cannot be confirmed that it has stopped. {STOP_WAY_OUT}"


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


def unended_program(identities) -> tuple[int, bool] | None:
    """(pid, identity confirmed) of a recorded program not surely ended; an unreadable one has not."""
    from mobe.core.edge.api import recorded_process_status

    for pid, marker in identities:
        if pid and not process_exited_unreaped(pid, marker or ""):
            if (status := recorded_process_status(pid, marker or "")) not in ("pid-missing", "identity-mismatch"):
                return pid, status == "alive"
    return None


def revive_terminal_service(app, spec, refusal=DaemonRequestError, text=_NOT_STOPPED,
                            unlisted=_UNLISTED, unconfirmed=_UNCONFIRMED) -> None:
    """Before a stop, start the terminal service once; refuse, keeping the record, if it still cannot be read."""
    supervisor = getattr(app, "_member_terminal_supervisor", None)
    actor, member = getattr(app._harnesses, "actor", None), spec.member or spec.name
    terminal = supervisor is not None and not spec.headless and spec.harness in {"claude", "pi", "codex"}
    status = actor.read_harness(f"{spec.harness}:{member}") if terminal and actor is not None else None
    if status is None or not status.running or (agent := app.agents.get(spec.name)) is None:
        return
    key = MemberTerminalKey(agent.agent_id, member, "tui")
    try:
        keys = (key, replace(key, role="app-server"))
        if (rows := supervisor.member_roles_snapshot(keys)) is None:
            supervisor.ensure_running()
            rows = supervisor.member_roles_snapshot(keys)
        if rows is None:
            raise RuntimeError("Cannot verify member terminal")
        listed = status.pid in {row.process_pid for row in rows}
        alive = None if listed else unended_program(((status.pid, status.identity_marker),))
    except Exception as error:
        app._log("warn", "daemon", "member.terminal.restart_failed", member=member, error=str(error))
        raise refusal(ipc_errors.HARNESS_IO_FAILED, text) from error
    if alive:
        raise refusal(ipc_errors.HARNESS_IO_FAILED, unlisted.format(alive[0]) if alive[1] else unconfirmed)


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
    if row.headless or row.harness not in {"claude", "pi", "codex"} or not terminal_agents_supported():
        return True
    agent = app.agents.get(row.name)
    token = launch_resource_token(state, row)
    if agent is None or not token:
        return False
    key = MemberTerminalKey(agent.agent_id, row.member or row.name, "tui")
    try:
        supervisor = member_supervisor(app)
        if row.harness == 'codex':
            pair = observe_pair(supervisor, key)
            if pair.action == 'retain-stopped' and shelve_member_launch(app, row, token):
                pair.remove(supervisor)
            return pair.action in ('adopt', 'relaunch')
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


def live_terminal_digest(app, agent_id, member, *, paired=False):
    key = MemberTerminalKey(agent_id, member, "tui")
    if paired:
        pair = observe_pair(member_supervisor(app), key)
        return pair.tui.spec_digest if pair.action == 'adopt' else None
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
            and not row.headless and row.harness in {"claude", "pi", "codex"} and row.status == "running"]
    if not rows:
        return {"state": "ended"}, None
    if len(rows) != 1:
        return {"state": "pending"}, None
    row = rows[0]
    token = launch_resource_token(state, row)
    key = MemberTerminalKey(agent.agent_id, member, "tui")
    supervisor = member_supervisor(app)
    if row.harness == 'codex':
        pair = observe_pair(supervisor, key)
        action, observed = pair.action, pair.tui
    else:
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
