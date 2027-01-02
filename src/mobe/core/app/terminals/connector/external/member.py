"""One ordinary hc member. Only the daemon can construct its worker binding."""

from dataclasses import replace
from uuid import UUID, uuid4

from mobe.core.app.application.actors.communications import approved
from mobe.core.app.application.messaging.inbox_surface.external import MemberCalls
from mobe.core.runtime.harness import external_protocol as protocol, reconcile_snapshot
from mobe.core.runtime.ports import RunFacts, TerminalEvidence, external_wire as wire
from mobe.kernel import WorkerBinding, hc_core_root, hc_core_socket_path

from ... import HcClient
from ...members import (
    active_launch_operation, interrupted_connector, launch_resource_token, member_launch_binding, resumed_terminal_id,
)
from ..process import MemberProcess
from . import MemberRelay
from .notices import Prompts


def _channel(app, agent, spec, channel):
    if (not channel or channel.actor != agent.uri or channel.authority or channel.full_access
            or channel.runtime_context or channel.allowed_tools or channel.mcp_server):
        raise PermissionError("Invalid communication channel")
    return approved(app, agent, spec, launching=True)


class ConnectedMember(MemberProcess):
    def __init__(self, connector, supervisor, observed, spec, token, channel, endpoint):
        super().__init__(connector, supervisor, observed, spec, token, channel, None)
        self.relay = self._make_relay(endpoint)

    def bind_if_confirmed(self):
        """The terminal can appear before its lifecycle receipt has been recorded."""
        if not self._listening and self._identity() is not None:
            super().bind_if_confirmed()

    def _listen(self):
        self.relay.start()

    def host_endpoint(self):
        """The fixed program reports blocked or idle only after opening its own listener."""
        status = self.supervisor.member_status(self.observed)
        if not self._closed and self._listening and status and status[0] in ("blocked", "idle"):
            return wire.host_path(self.relay.path)
        return None

    def _unlisten(self):
        self.prompts.close()
        self.relay.close()

    def _make_relay(self, endpoint):
        app = self.connector.app
        self.prompts = Prompts(
            active=self.reachable, status=lambda: self.supervisor.member_status(self.observed),
            needed=self._needed, client=lambda: HcClient(hc_core_socket_path(app.mobe_home)),
            observation=self.observed,
        )
        return MemberRelay(endpoint, current=self._identity, observed=self.observed,
                           terminal=self._terminal, invoke=self._call, lost=self.prompts.cancel)

    def _terminal(self):
        return self.observed if self._observed() == TerminalEvidence.LIVE else None

    def _identity(self):
        app = self.connector.app
        if app.stop_event.is_set() or self._closed:
            return None
        try:
            row = self.spec
            actor = app.agents.get(row.name)
            binding, login, installation = approved(app, actor, row, require_started=True)
            state = self.connector.desired.load()
            if (binding.agent != self.worker_channel.actor or not app.epoch or row not in state.harnesses
                    or launch_resource_token(state, row) != self.token or self._terminal() is None):
                return None
            return binding, self.observed.launch_id, protocol.fingerprint(app.epoch, str(login), str(installation))
        except Exception:
            return None

    def _calls(self, require_live):
        app = self.connector.app
        identity = self._identity()
        if not identity:
            raise PermissionError("Inactive communication member")
        binding, launch, _ = identity
        worker = WorkerBinding(binding.agent, self.session_ref, app.epoch)
        return MemberCalls(app, binding, launch, worker, require_live=require_live)

    def _call(self, call, live):
        from mobe.core.edge.api import invoke_connector_action

        return invoke_connector_action(self._calls(live), call)

    def _needed(self, deliveries):
        def check():
            if not self.reachable():
                raise PermissionError("Session expired")

        return self._calls(check).needs_hint(deliveries)

    @property
    def dispatch_ready(self):
        return False

    def reachable(self):
        return not self._closed and self.relay.reachable()

    def read_run_facts(self):
        state, kind, since = self.supervisor.member_status(self.observed) or (None, None, None)
        return RunFacts(terminal_observed=True, terminal_status=state,
                        terminal_status_kind=kind, terminal_status_since_ms=since,
                        contact_current=self.reachable())

    def _release(self, *, cleanup):
        super()._release(cleanup=False)


def start_member(owner, supervisor, key, spec, row, token, channel, agent, digest):
    app = owner.app
    if interrupted_connector(app, token):
        raise RuntimeError("Connector rollback is pending")
    _channel(app, agent, spec, channel)
    if not spec.cwd or not digest:
        raise PermissionError("Missing communication workspace")
    state = owner.desired.load()
    binding = member_launch_binding(app, state, spec, token)

    def wanted():
        return (not app.stop_event.is_set() and launch_resource_token(owner.desired.load(), spec) == token
                and bool(approved(app, app.agents.get(spec.name), spec, launching=True)))

    supervisor.ensure_running(wanted=wanted)
    snapshot = supervisor.member_snapshot(key)
    decision = reconcile_snapshot(key, "running", snapshot)
    launched = decision.action == "relaunch"
    if not wanted() or decision.action not in {"adopt", "relaunch"}:
        raise RuntimeError("No unique active communication terminal")
    if launched:
        launch_id = resumed_terminal_id(token, digest) if active_launch_operation(state, spec, token) else uuid4()
        ref = channel.session_ref
    else:
        observed = next(r for r in snapshot if r.ref == decision.observed_ref)
        ref = row.session_ref if row else None
        if (not ref or row.connector_version != spec.connector_version or observed.spec_digest != digest
                or not observed.launch_id or not observed.core_id or not observed.process_pid):
            raise RuntimeError("No verified session for the current terminal")
        launch_id = UUID(hex=observed.launch_id)
        supervisor.observe_existing_member(observed)
    endpoint = hc_core_root(app.mobe_home) / ("e-" + launch_id.hex[:20])
    if launched:
        receipt = supervisor.ensure_running_and_run_terminal(
            wire.command(endpoint), agent_id=key.agent_id, member=key.member, role=key.role,
            spec_digest=digest, launch_id=launch_id, cwd=spec.cwd, keep=False, env={}, wanted=wanted,
        )
        snapshot = supervisor.member_snapshot(key)
        decision = reconcile_snapshot(key, "running", snapshot)
        if decision.action != "adopt" or decision.observed_ref != receipt.address:
            raise RuntimeError("Missing communication terminal receipt")
        observed = next(r for r in snapshot if r.ref == decision.observed_ref)
        if observed.launch_id != launch_id.hex or observed.spec_digest != digest:
            raise RuntimeError("Unconfirmed communication launch")
    process = None
    try:
        if not wanted():
            raise PermissionError("Obsolete launch")
        active = replace(spec, session_ref=ref, status="running")
        process = ConnectedMember(owner, supervisor, observed, active, token, channel, endpoint)
        process.launch_binding = binding
        return owner._register(process)
    except BaseException:
        if process is not None:
            process.detach()
        if launched:
            supervisor.stop_member_terminal(observed)
        raise
