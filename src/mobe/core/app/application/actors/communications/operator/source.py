"""Snapshot the selected member without changing its Cell, launch, or host."""

from __future__ import annotations

from dataclasses import dataclass, replace
import sqlite3

from mobe.core.app.bootstrap.names import require_agent_name_available
from mobe.core.app.composition import harness_launch_projection
from mobe.core.app.lifecycle_manager import LifecycleKind, LifecycleState
from mobe.core.app.terminals import terminal_errors
from mobe.core.app.terminals.members import (
    interrupted_connector, launch_resource_token, member_supervisor, resumed_terminal_id,
)
from mobe.core.app.terminals.supervisor.environment import validate_hc_socket_paths
from mobe.core.domain.cells.interface import attached_earlier
from mobe.core.runtime.harness import external_protocol as protocol
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

from ..access import denied, local_subject
from ..consent import Subject
from ..selection import DispatchBusy, Selections

_RELEASE_PREFIX = "release-v1:"


def has_release_key(choice):
    return choice.intent.target == "revoked" and choice.intent.source.startswith(_RELEASE_PREFIX)


def unavailable():
    return DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Cannot verify the current member. Check its status.")


@dataclass(frozen=True, slots=True)
class Source:
    agent: object | None
    subject: Subject
    login: int
    version: str | None
    legacy: bool
    row: object | None
    token: str | None
    live: tuple
    orgs: list

    def _fingerprint(self, terminals):
        return protocol.fingerprint(
            self.subject.slot, self.version or "", self.token or "", str(self.legacy),
            protocol.wire_bytes(self.row.to_json() if self.row else {}).decode(),
            protocol.wire_bytes(terminals).decode(),
            protocol.wire_bytes(self.orgs).decode(),
        )

    def _handles(self):
        return sorted((r.key.role, r.ref, r.launch_id, r.core_id, r.spec_digest) for r in self.live)

    @property
    def key(self):
        if not self.live or self.row.harness == "external":
            return self._fingerprint(self._handles())
        base = self._fingerprint([])
        return ".".join([base, *(protocol.fingerprint(base, *handle) for handle in self._handles())])

    @property
    def release_key(self):
        """An owner's withdrawal follows the original launch even if its terminal has exited."""
        if not self.row or self.row.harness != "external":
            return self.key
        if not self.token or not self.version:
            raise unavailable()
        spec = harness_launch_projection(self.row)
        base = protocol.fingerprint(self.subject.slot, self.version, self.token,
                                    protocol.wire_bytes(spec.to_payload()).decode())
        if not self.live:
            return _RELEASE_PREFIX + base
        terminal, = self.live
        if terminal.key != MemberTerminalKey(self.agent.agent_id, self.subject.member, "tui"):
            raise unavailable()
        return _RELEASE_PREFIX + base + "." + protocol.fingerprint(base, *self._handles()[0])

    def retiring(self, approved):
        """Only after confirmation may a previously observed hc role already have stopped."""
        if approved.startswith(_RELEASE_PREFIX):
            expected = approved if self.live else approved.partition(".")[0]
            return self.release_key == expected
        if "." not in approved:
            return approved == self._fingerprint(self._handles())
        expected, *handles = approved.split(".")
        actual, *remaining = self.key.split(".")
        return actual == expected and set(remaining) <= set(handles)


def _organizations(app, agent):
    if agent:
        return app.agent_org_listing({"name": agent.actor}, listed=None)["orgs"]
    from mobe.core.edge.api import invoke_registered_request

    rows = invoke_registered_request(app, "org.list", {})["orgs"]
    return [{"org": row["name"], "spaceId": row["spaceId"], "listed": True}
            for row in rows if row.get("role") is not None]


def current_terminals(app, agent):
    supervisor = member_supervisor(app)
    if supervisor.core_absent():
        return ()
    keys = tuple(MemberTerminalKey(agent.agent_id, agent.actor, role) for role in ("tui", "app-server"))
    records = supervisor.member_roles_snapshot(keys)
    if records is None or any(r.evidence == TerminalEvidence.UNKNOWN for r in records):
        raise unavailable()
    live = tuple(r for r in records if r.evidence == TerminalEvidence.LIVE)
    if (not all(r.launch_id and r.core_id and r.spec_digest and r.ref for r in live)
            or len({r.key.role for r in live}) != len(live)
            or len({(r.launch_id, r.core_id) for r in live}) > 1):
        raise unavailable()
    return live


def current_launch(app, name, *, for_change=False):
    """A stop is actionable only after the active launch payload no longer carries a provisional end."""
    state = app.desired_state.load()
    candidates = [r for r in state.harnesses if (r.member or r.name) == name]
    if len(candidates) > 1 or any(row.name != name for row in candidates):
        raise denied()
    resources = {r.resource_key for r in state.lifecycle_resources if r.domain == "harness"
                 and (r.payload.get("member") or r.payload.get("name")) == name}
    if any(r.domain == "harness" and not r.completed and r.resource_key in resources
           for r in state.lifecycle_receipts):
        raise unavailable()
    if not candidates:
        if for_change and any(r.domain == "harness" and r.resource_key == f"harness:external:{name}"
                              and r.active and interrupted_connector(app, r.resource_token)
                              for r in state.lifecycle_resources):
            raise unavailable()
        return None, None
    row, = candidates
    token = launch_resource_token(state, row)
    if for_change and row.harness == "external" and interrupted_connector(app, token):
        raise unavailable()
    if row.status == "running" and not token:
        raise unavailable()
    if for_change and row.harness == "external" and row.status == "stopped":
        if not token or not any(
            r.domain == "harness" and r.resource_key == f"harness:external:{name}" and r.active
            and r.resource_token == token and r.payload == row.to_json() for r in state.lifecycle_resources
        ):
            raise unavailable()
    return row, token


def completed_launch(app, store, agent, choice, row, token):
    """Require the exact completed resume before repairing or withdrawing an unmarked launch."""
    pending = store.pending_launch(choice)
    binding = app._agent_liveness.binding(agent.uri)
    launch = pending or (binding and binding.operation_id)
    if (not launch or not token or row.harness != "external" or row.connector_version != choice.version
            or (binding and binding.operation_id and binding.operation_id != launch)):
        raise unavailable()
    journal = app._state_persistence.settled_journal
    resume = journal.load(launch)
    target = resume.target
    if (resume.operation_id != launch or resume.kind != LifecycleKind.RESUME
            or journal.result(launch).state != LifecycleState.COMPLETED
            or target.actor != agent.uri or target.agent_name != agent.actor
            or target.expected_entity_token != agent.entity_token or resume.observed_entity_token != agent.entity_token
            or harness_launch_projection(row) != replace(target.harness, session_ref=target.harness.session_ref or row.session_ref)
            or journal.forward_resource_token(launch, "harness.ensure") != token):
        raise unavailable()
    return pending


def _connector_digest(app, agent, row):
    from mobe.core.app.composition.cells.member_rows.rows import live_member_digest

    return live_member_digest(app, agent_id=agent.agent_id, member=agent.uri, live_spec=row,
                              env_ref=None, policy_digest=None)


def _verify_rejected_launch(app, store, agent, choice, row, token, live):
    completed_launch(app, store, agent, choice, row, token)
    if not live:
        return
    terminal, = live
    digest = _connector_digest(app, agent, row)
    owner = getattr(app, "_member_terminal_connector", None)
    process = owner.communication(agent.uri) if owner else None
    if (terminal.key != MemberTerminalKey(agent.agent_id, agent.actor, "tui") or terminal.spec_digest != digest
            or terminal.launch_id != resumed_terminal_id(token, digest).hex
            or (process and (process.token != token or process.observed != terminal))):
        raise unavailable()


def source_for(app, name, *, stopping=None, releasing=False):
    with terminal_errors():
        validate_hc_socket_paths(app.mobe_home)
    require_agent_name_available(app, name)
    agent = app.agents.get(name)
    row, token = current_launch(app, name, for_change=True)
    if agent is None:
        principal = app._bound_grantor(app.owner)
        if not principal or row or app.agents.native_actor(name) != name:
            raise denied()
        issuer, uid, login = principal
        subject = Subject(issuer, uid, app.owner, app.node_id, "new", "unassigned", name)
        return Source(None, subject, login, None, False, None, None, (), _organizations(app, None))
    subject, login = local_subject(app, agent)
    if name != subject.member:
        raise denied()
    store = Selections(app.state_dir)
    choice = store.get(subject)
    if stopping and stopping != choice:
        raise denied()
    if choice and choice.phase == "stopping" and not stopping:
        raise unavailable()
    version = stopping.intent.previous if stopping else (choice.version if choice else None)
    if row and row.pinned_owner not in (None, app.owner):
        raise denied()
    rejected_launch = False
    if row and row.harness == "external":
        if not choice or row.connector_version != version:
            raise denied()
        if choice.phase == "needs-recovery":
            rejected_launch = row.status != "stopped"
            if rejected_launch and not releasing:
                raise denied()
        elif not stopping and choice.phase != "external":
            raise denied()
    live = current_terminals(app, agent)
    withdrawing = releasing or (stopping is not None and stopping.intent.target == "revoked")
    failed_connector = withdrawing and row is not None and row.harness == "external" and row.status == "failed"
    if live and (not row or row.headless or (row.status != "running" and not failed_connector) or not token
                 or row.harness != "codex" and any(r.key.role != "tui" for r in live)):
        raise unavailable()
    if rejected_launch:
        _verify_rejected_launch(app, store, agent, choice, row, token, live)
    release_proof = row and row.harness == "external" and (releasing or (stopping and has_release_key(stopping)))
    return Source(agent, subject, login, version, attached_earlier(agent),
                  row, token, live, [] if release_proof else _organizations(app, agent))


def retired_connector(app, agent, choice, target, live):
    """Match the precise terminal observed at release, including after a daemon restart."""
    subject, login = local_subject(app, app.agents.get(agent.actor))
    token = dict(target.deactivate_fences).get("harness")
    if (not token or not target.retire_observed_harness or target.expected_entity_token != agent.entity_token
            or subject != choice.intent.subject or target.actor != agent.uri or target.agent_name != agent.actor
            or target.harness.harness != "external" or target.harness.connector_version != choice.intent.previous
            or len(live) > 1 or (live and live[0].key != MemberTerminalKey(agent.agent_id, subject.member, "tui"))):
        raise unavailable()
    row = HarnessLaunchSpec.from_json(target.harness.to_payload(), "retired connector")
    if live and live[0].spec_digest != _connector_digest(app, agent, row):
        raise unavailable()
    if has_release_key(choice):
        observed = Source(agent, subject, login, choice.intent.previous, False, row, token, live, [])
        if not observed.retiring(choice.intent.source):
            raise unavailable()
        return live[0] if live else None
    if not live:
        raise unavailable()
    orgs = _organizations(app, agent)
    for state in ("running", "failed"):
        observed = Source(agent, subject, login, choice.intent.previous, False, replace(row, status=state),
                          token, live, orgs)
        if observed.key == choice.intent.source:
            return live[0]
    raise unavailable()


def guarded(call):
    try:
        return call()
    except DaemonRequestError:
        raise
    except DispatchBusy:
        raise unavailable() from None
    except (PermissionError, TypeError, ValueError, KeyError):
        raise denied() from None
    except (OSError, sqlite3.Error, RuntimeError):
        raise unavailable() from None
