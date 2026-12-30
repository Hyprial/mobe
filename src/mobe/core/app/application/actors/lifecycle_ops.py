"""Lifecycle manager start/step execution, the internal start funnel and ``down``.

The agent.start orchestration (``start_agent``) and its B2-2/B2-3
decision records live in the sibling ``agent_start`` package; this mixin
inherits it so the application keeps one lifecycle cluster.

I6-5a: ``lifecycle.start`` calls ``seed_launch_policy`` once the agent record
exists and before the launch, so a claude member's template rules are in its
cell document when the worker-channel factory reads them.  The hook is
bounded and never fails the start.  Once the launch settles it nudges member
reconcile for the agent's cell (``nudge_member_reconcile``), so a member that
failed on missing local facts adopts the harness this start just ran.

S9 items C and E (owner rulings 2026-12-09): the public ``lifecycle.start``
and ``lifecycle.resume.preflight`` are deleted; ``_ipc_lifecycle_start`` is
now only the daemon-internal funnel behind ``agent.start``, the routine
coordinator and member handover.  It keeps its name and ``method`` argument
so those callers and the start-walk inventory scan stay unchanged; the
argument no longer selects behaviour.  ``replaceInteractive``, its incumbent
stop and ``_compensate_replace`` are deleted: a mode switch is ``agent stop``
followed by ``agent start --resume``.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any
from uuid import uuid4
from functools import partial
from mobe.core.edge.adapters.platform.spec import is_adapter_provider
from mobe.core.app.application.messaging.subscription import notify_agent_directory
from mobe.identity import (
    AgentError,
    HandoverNotice,
)
from mobe.kernel import ipc_errors
from mobe.kernel import DaemonRequestError
from mobe.kernel import PortAdmission
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyFacade,
    LocalFirstDeliveryTransport,
    ZenohInboxEndpoint,
)
from mobe.core.edge.adapters.transport.transport import (
    KeySpace,
)
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.kernel import DECLARED_HARNESSES, MEMBER_HARNESSES, HarnessLaunchSpec
from mobe.core.app.composition.cells import (
    nudge_member_reconcile,
    seed_launch_policy,
)
from mobe.core.app.composition  import (
    AgentIdentityProjectionView,
    DomainCommandError,
    HarnessPortClient,
    harness_launch_projection,
)
from mobe.core.app.lifecycle.atomic_lifecycle_ports  import (
    AtomicLifecycleDomainPort,
    HarnessLifecycleDomainPort,
)
from mobe.core.app.correlation.correlation  import CorrelationEventRouter
from mobe.kernel import (
    LIFECYCLE_OPERATION_DEADLINE_SECONDS,
    LIFECYCLE_WAIT_MARGIN_SECONDS,
)
from mobe.core.app.lifecycle_manager  import (
    LifecycleKind,
    LifecycleOperation,
    LifecyclePorts,
    LifecycleSpec,
    LifecycleState,
)
from mobe.core.app.lifecycle.primitives import session_ref_for
from mobe.core.app.lifecycle.lifecycle_coordinator  import (
    LifecycleCoordinator,
    LifecycleReservationOutcomeUnknown,
)
from mobe.core.edge.adapters.transport.network.route_ports  import RouteSpec
from mobe.core.app.route_registration  import (
    RoutePreparationFailed,
    RouteRegistrationClient,
    RouteRegistrationIo,
)
from mobe.core.app.application.wiring.transport import _HarnessActorRegistration
from mobe.core.edge.api.ipc.params import JsonObject, _required_string
from mobe.core.app.application.actors.agent_start import _AgentStartMixin
from mobe.core.app.application.actors.agent_start.preflight import matches_member
from mobe.core.app.application.actors.harness_args import _HarnessArgsLifecycleMixin
from mobe.core.app.application.model_binding.waiting import refuse_start

#: How long lifecycle.start observes the harness actor after the operation
#: commits.  A streaming harness can refuse on the next reconcile tick; a
#: longer wait would delay every successful start, while this window keeps a
#: visible refusal from being reported as success.
START_FAILURE_OBSERVATION_SECONDS = 1.0


def _visible_start_failure(
    rows: tuple[dict[str, object], ...], harness: str, name: str, member: str | None = None
) -> str | None:
    """The harness actor error for ``harness:name`` if it has already settled."""

    for row in rows:
        if row.get("runtime") == harness and matches_member(row, name, member):
            error = row.get("error")
            if error:
                return str(error)
            if row.get("state") == "failed":
                return "harness start failed"
    return None


class _LifecycleOpsMixin(_HarnessArgsLifecycleMixin, _AgentStartMixin):
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _record_native_session(
        self, spec: HarnessLaunchSpec, actor_uri: str, prior_agent: Any
    ) -> None:
        """Record the default member's reported ref on the same agent incarnation."""

        if prior_agent is None or self._harnesses is None:
            return
        native_ref = session_ref_for(
            self._harnesses.session_refs(),
            harness=spec.harness,
            name=spec.name,
            member=spec.member,
        )
        current_agent = self.agents.get(actor_uri)
        if (
            native_ref is not None and current_agent is not None
            and current_agent.last_harness == spec.harness
            and current_agent.entity_token == prior_agent.entity_token
        ):
            replacement = replace(current_agent, last_session_id=native_ref)
            if replacement != current_agent and not self.agents.compare_and_swap(
                current_agent, replacement
            ):
                raise DaemonRequestError(
                    ipc_errors.AGENT_VERSION_CONFLICT,
                    f"{spec.harness} session {native_ref!r} could not update the agent snapshot",
                )

    def _start_lifecycle_manager(
        self,
        *,
        transport: TransportSessionAuthority,
        inbox: DeliveryCustodyFacade,
        local_delivery: LocalFirstDeliveryTransport,
        harnesses: HarnessPortClient,
    ) -> None:
        """Compose the durable cross-domain lifecycle control plane."""

        self._agent_session_domains.cells.attach_harnesses(
            getattr(harnesses.actor, "projection", None)
        )
        router = CorrelationEventRouter(event_sink=self._lifecycle_thread_event)

        agent_port = AtomicLifecycleDomainPort(
            domain="agent",
            router=router,
            generation=lambda: self._agent_session_domains.agent.generation,
            version=lambda: self._agent_session_domains.agent.version,
            submit_domain=self._agent_session_domains.agent.submit,
            wait_domain=self._agent_session_domains.wait_agent_lifecycle,
            retire_receipt=(
                self._agent_session_domains.retire_agent_lifecycle_receipt
            ),
            confirm_receipt_retired=(
                self._agent_session_domains.confirm_agent_lifecycle_receipt
            ),
        )
        harness_port = HarnessLifecycleDomainPort(
            failure_control=harnesses.fail_lifecycle,
            domain="harness",
            router=router,
            generation=lambda: harnesses.generation,
            version=lambda: harnesses.version,
            submit_domain=harnesses.submit_lifecycle,
            wait_domain=harnesses.wait_lifecycle,
            retire_receipt=harnesses.retire_lifecycle_receipt,
            confirm_receipt_retired=harnesses.confirm_lifecycle_receipt_retired,
            release_replay_claim=harnesses.actor.release_lifecycle_replay,
        )

        def register_route(spec: RouteSpec) -> tuple[Any, Any]:
            local = local_delivery.register_actor(spec.route_id)
            combined: _HarnessActorRegistration | None = None
            try:
                network = (
                    transport.declare_liveliness(spec.liveliness_key)
                    if spec.advertise
                    else None
                )
                combined = _HarnessActorRegistration(
                    local,
                    network,
                    actor_uri=spec.route_id,
                    layer="lifecycle-route",
                    event_sink=lambda level, event, **fields: self._log(
                        level, "daemon", event, **fields
                    ),
                )
                try:
                    endpoint = ZenohInboxEndpoint(
                        transport,
                        inbox,
                        spec.route_id,
                        declare_receipts=False,
                    )
                except BaseException as prepare_error:
                    try:
                        combined.close(
                            reason="route-endpoint-start-failed",
                            initiator="lifecycle-manager",
                        )
                    except BaseException as cleanup_error:
                        raise RoutePreparationFailed(
                            f"{type(prepare_error).__name__}: {prepare_error}; "
                            "compound rollback remains pending: "
                            f"{type(cleanup_error).__name__}: {cleanup_error}",
                            liveliness=combined,
                            inbox_closed=True,
                        ) from cleanup_error
                    raise
                return combined, endpoint
            except RoutePreparationFailed:
                raise
            except BaseException as prepare_error:
                if combined is None:
                    try:
                        local.close()
                    except BaseException as cleanup_error:
                        raise RoutePreparationFailed(
                            f"{type(prepare_error).__name__}: {prepare_error}; "
                            "local rollback remains pending: "
                            f"{type(cleanup_error).__name__}: {cleanup_error}",
                            liveliness=local,
                            inbox_closed=True,
                        ) from cleanup_error
                raise

        route_port = RouteRegistrationIo(
            transport,
            lambda _route_id: lambda _selector: b"ok",
            router,
            registration_factory=register_route,
            agent_identity=AgentIdentityProjectionView(self._agent_session_domains),
        )
        from .communications.operator.recovery import interrupted_resumes

        manager = LifecycleCoordinator(
            self.state_db,
            LifecyclePorts(agent_port, harness_port, route_port, interrupted_resumes(self)),
            router,
            event_sink=self._lifecycle_thread_event,
            live_resource=self._harness_resource_is_live,
            journal_store=self._state_persistence.settled_journal,
            combined_shared_receipts=True,
            observation_host_id=self.node_id,
            observation_fence=self._agent_session_domains.cells.operation_fence,
            actor_host=self._agent_session_domains.actor_hosts.host_for("lifecycle"),
            directory_notice=partial(notify_agent_directory, self),
            on_operation_done=lambda op_id: self.__dict__.get("_fresh_start_sessions", {}).pop(op_id, None),
        )
        self._lifecycle_router = router
        self._lifecycle_domain_ports = (agent_port, harness_port)
        self._route_registration = route_port
        self._routes = RouteRegistrationClient(route_port, router)
        self._lifecycle_manager = manager
        self._agent_session_domains.cells.attach_coordinator(manager)

    def _lifecycle_spec(self, spec: HarnessLaunchSpec) -> LifecycleSpec:
        if spec.harness not in MEMBER_HARNESSES:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "agent lifecycle requires a declared worker harness; "
                "use adapter commands for external-platform adapters",
            )
        actor = self._canonical_harness_uri(spec.name, spec)
        keys = KeySpace()
        return LifecycleSpec(
            agent_name=spec.name,
            actor=actor,
            harness=harness_launch_projection(spec),
            route=RouteSpec(
                route_id=actor,
                liveliness_key=keys.actor_liveliness(actor),
                inbox_key=keys.inbox_all(actor),
            ),
        )

    def _run_lifecycle_operation(
        self,
        operation: LifecycleOperation,
        *,
        # Outlast the manager's operation deadline so this wait receives the
        # terminal FAILED it writes, rather than timing out first (card 104164aa
        # (c)).
        timeout: float = (
            LIFECYCLE_OPERATION_DEADLINE_SECONDS + LIFECYCLE_WAIT_MARGIN_SECONDS
        ),
    ) -> Any:
        if operation.kind not in {LifecycleKind.DEACTIVATE, LifecycleKind.REMOVE}:
            refuse_start(self, operation.target.harness)
        manager = self._lifecycle_manager
        if manager is None:
            raise DaemonRequestError(
                ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE,
                "lifecycle manager is not running",
            )
        # Instrumentation for a failure that is otherwise unobservable.  The
        # caller's error carries an operation id but no elapsed and no budget,
        # so an operator reading logs/daemon.jsonl after the fact cannot tell a
        # 3-second refusal from a deadline that expired at 80 seconds
        # (2026-09-22: neither the settle timeout nor the admission refusal
        # wrote anything at all).
        operation_id = operation.operation_id
        kind = operation.kind.value
        budget_ms = int(timeout * 1000)
        started = time.monotonic()
        self._log_lifecycle_operation(
            "info",
            "daemon.lifecycle.operation.submitted",
            operationId=operation_id,
            kind=kind,
            budgetMs=budget_ms,
        )
        try:
            admission = manager.submit(operation)
        except LifecycleReservationOutcomeUnknown as error:
            self._log_lifecycle_operation(
                "error",
                "daemon.lifecycle.reservation.outcome_unknown",
                operationId=operation_id,
                kind=kind,
                elapsedMs=int((time.monotonic() - started) * 1000),
                budgetMs=budget_ms,
                **error.log_fields,
            )
            raise DaemonRequestError(
                ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
                f"lifecycle reservation outcome is unknown: {operation_id}",
                {"operationId": error.operation_id},
            ) from error
        if admission is not PortAdmission.ACCEPTED:
            self._log_lifecycle_operation(
                "error",
                "daemon.lifecycle.operation.refused",
                operationId=operation_id,
                kind=kind,
                admission=admission.value,
                elapsedMs=int((time.monotonic() - started) * 1000),
                budgetMs=budget_ms,
            )
            raise DaemonRequestError(
                (
                    ipc_errors.LIFECYCLE_MANAGER_UNAVAILABLE
                    if manager.crashed
                    else ipc_errors.DAEMON_START_FAILED
                ),
                f"lifecycle operation admission: {admission.value}",
            )
        try:
            result = manager.wait(operation_id, timeout)
        except TimeoutError as error:
            self._log_lifecycle_operation(
                "error",
                "daemon.lifecycle.operation.unsettled",
                operationId=operation_id,
                kind=kind,
                elapsedMs=int((time.monotonic() - started) * 1000),
                budgetMs=budget_ms,
            )
            raise DaemonRequestError(
                ipc_errors.LIFECYCLE_OPERATION_UNSETTLED,
                f"lifecycle operation did not settle: {operation_id}",
            ) from error
        if result.state is not LifecycleState.COMPLETED:
            self._log_lifecycle_operation(
                "error",
                "daemon.lifecycle.operation.failed",
                operationId=operation_id,
                kind=kind,
                state=result.state.value,
                errorCode=result.error_code,
                elapsedMs=int((time.monotonic() - started) * 1000),
                budgetMs=budget_ms,
            )
            raise DaemonRequestError(
                result.error_code or ipc_errors.DAEMON_START_FAILED,
                result.error
                or f"lifecycle operation ended in {result.state.value}",
            )
        self._log_lifecycle_operation(
            "info",
            "daemon.lifecycle.operation.settled",
            operationId=operation_id,
            kind=kind,
            elapsedMs=int((time.monotonic() - started) * 1000),
        )
        if operation.kind in {LifecycleKind.CREATE, LifecycleKind.TRANSFER}:
            launch = operation.target.harness
            if launch.harness in DECLARED_HARNESSES:
                self._ensure_agent(
                    operation.target.actor if launch.member in (None, launch.name) else launch.name,
                    harness=launch.harness,
                    cwd=launch.cwd,
                    args=launch.args,
                    provider=launch.model_provider,
                    model=launch.model,
                )
        return result

    def _harness_resource_is_live(self, resource_key: str, token: str) -> bool:
        """Whether the current active token can still own a running harness."""

        return any(
            resource.resource_key == resource_key
            and resource.active
            and resource.resource_token == token
            and resource.payload.get("status") != "stopped"
            for resource in self.desired_state.load().lifecycle_resources
        )

    def _lifecycle_thread_event(self, event: str, **fields: Any) -> None:
        """Surface lifecycle consumer-thread faults on the daemon event log.

        Both names are runtime-thread events, not startup failures.  They
        sit behind the event-sink seam (a method reference, not a call), so
        the startup-event scanner never classifies them; if this ever moves
        onto a directly-called ``self._log`` site on the startup path, add
        the two names to _STARTUP_EVENT_EXCLUSIONS with that reason.  State
        (_crashed/_last_error, visible via ps) is written by the manager
        before this sink is called, so a logging failure here cannot hide
        the fault.
        """

        if event == "thread_exited":
            self._log("error", "daemon", "daemon.lifecycle.thread_exited", **fields)
        elif event == "thread_recovered":
            self._log("info", "daemon", "daemon.lifecycle.thread_recovered", **fields)
        elif event == "completion_refused":
            self._log("warn", "daemon", "daemon.lifecycle.completion_refused", **fields)
        elif event == "compensation_deadline_failed":
            self._log(
                "error", "daemon", "daemon.lifecycle.compensation_deadline_failed",
                **fields,
            )
        else:
            self._log("error", "daemon", "daemon.lifecycle.thread_error", **fields)

    def _log_lifecycle_operation(self, level: str, event: str, **fields: Any) -> None:
        """Best-effort instrumentation for one lifecycle operation's run.

        The calls below sit on the failure paths of ``_run_lifecycle_operation``
        (a refused admission, a deadline that expired, a terminal non-COMPLETED
        state).  A log sink that raised here would replace the operation's own
        error with a logging error -- the same shape
        ``_mirror_startup_event_to_stderr`` guards against, for the same reason:
        this line exists to describe a failure, so losing it must never be worse
        than the failure it describes.
        """

        try:
            self._log(level, "daemon", event, **fields)
        except Exception:  # noqa: BLE001 - must not mask the failure it describes
            pass

    def _start_failure_with_harness_error(
        self,
        spec: HarnessLaunchSpec,
        error: DaemonRequestError,
        *,
        last_error: str | None = None,
    ) -> DaemonRequestError:
        """Attach the worker's own launch refusal to a start failure (D3).

        A start can fail before its real cause reaches the caller: the pi SDK
        bridge refuses a launch without ``--approve`` on a background
        connect thread, so ``lifecycle.start`` answers with a generic resume or
        deadline code while the concrete refusal sits on the worker's
        ``last_error``.  Carry that text as additive ``data.lastError`` -- the
        outer code and message are untouched -- so the operator sees the real,
        actionable cause.  The text is redacted and bounded; only the static
        reason the launcher/process published travels.
        """
        data = dict(error.data) if isinstance(error.data, dict) else {}
        from mobe.core.edge.adapters.harness.pi.bindings.errors import failure_data

        model_data = failure_data(error.code, str(error))
        if model_data:
            return DaemonRequestError(error.code, str(error), {**data, **model_data})
        if "lastError" in data:
            return error
        detail = last_error if last_error is not None else self._harness_last_error(spec)
        if detail is None:
            return error
        data["lastError"] = detail
        return DaemonRequestError(error.code, str(error), data)

    def _harness_last_error(self, spec: HarnessLaunchSpec) -> str | None:
        harnesses = self._harnesses
        if harnesses is None:
            return None
        try:
            rows = harnesses.status()
        except Exception:  # noqa: BLE001 - diagnostics must not mask the start failure
            return None
        for row in rows:
            detail = row.get("error") if isinstance(row, dict) else None
            if (
                isinstance(row, dict)
                and row.get("runtime") == spec.harness
                and matches_member(row, spec.name, spec.member)
                and isinstance(detail, str)
                and detail
            ):
                from mobe.kernel import redact

                return str(redact(detail))[:500]
        return None

    def _lifecycle_status(self) -> JsonObject:
        """The ps-visible health of the lifecycle consumer thread."""

        manager = self._lifecycle_manager
        if manager is None:
            return {"running": False, "crashed": False, "lastError": None}
        return {
            "running": manager.is_running,
            "crashed": manager.crashed,
            "lastError": manager.last_error,
        }

    def _create_record_before_start(
        self, spec: HarnessLaunchSpec, *, fenced: bool = False
    ) -> None:
        """Create a start's own record first, so its spec names its address.

        Integrator decision D11: with id-form minting on, the official
        address of a record is its ``a.`` id URI, known only once the record
        exists, while ``_lifecycle_spec`` derives the actor, route,
        liveliness and inbox keys before the lifecycle's own ``agent.create``
        step runs.  A raw ``lifecycle.start`` for a name with no record (a
        routine coordinator's ensure, any IPC caller that skips
        ``agent.create``) therefore creates the record here, exactly as that
        step would (``preferred_harness`` from the launch and the step's
        ``managed-launch`` creation origin, nothing else), and the step
        reuses it.  As on the CLI path (A5), a failed start keeps
        the record.  With the switch off the name URI is the official
        address and nothing is created early.  A hosted or foreign-owner
        spec is never created here.

        The registry, not the directory projection, decides whether the
        record exists: a teleport landing writes its record straight into
        the registry, so the projection may not hold it yet.  The early
        create therefore reuses an existing record exactly as the step's
        ``reuse_existing`` create does, which also brings that record into
        the projection; it never refuses a landed name as taken, and the
        start plans at the landed record's own address.

        A ``fenced`` start (``expected_entity_token``) names one existing
        incarnation and never creates: if that record vanished after the
        fence was read, the start must fail AGENT_INCARNATION_MISMATCH
        without minting a new record behind the refusal.
        """

        from mobe.identity import id_form_minting

        if (
            fenced
            or not id_form_minting()
            or spec.pinned_owner not in (None, self.owner)
            or self.agents.get(spec.name) is not None
        ):
            return
        try:
            self.agents.create(
                spec.name,
                capabilities={"creationOrigin": "managed-launch"},
                preferred_harness=spec.harness,
                reuse_existing=True,
            )
        except (AgentError, DomainCommandError) as error:
            raise DaemonRequestError(error.code, str(error)) from error

    def _ipc_lifecycle_start(
        self, method, params, *, expected_entity_token: str | None = None,
        retained_stopped_launch: HarnessLaunchSpec | None = None,
        exclude_stored_pi_approval: bool = False,
        handover_sources: tuple[tuple[str, str | None], ...] = (),
        handover_entity_token: str | None = None,
        promise_session: bool = True,
    ) -> Any:
        if params.get("executionRuntime") is not None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "executionRuntime is unsupported; smolvm runtime has been retired",
            )
        # The IPC key stays "provider" so new CLIs and old daemons can
        # mix in either direction; locally it names a harness.
        harness = _required_string(params.get("provider"), "provider")
        if harness == "external":
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Use agent.start for an approved connection")
        if is_adapter_provider(harness):
            raise DaemonRequestError(
                ipc_errors.USE_ADAPTER_COMMAND,
                "Lark is an external-platform adapter; use 'mobe adapter start <name>'",
            )
        raw_name = _required_string(params.get("name"), "name")
        try:
            # A registered agent is started under its actor whatever spelling
            # names it (id URI, ``a.`` id, display name), as agent.start does:
            # the desired-state intent and workspace are keyed by the actor.
            # Only a name with no record goes through the creation gate.
            registered = self.agents.get(raw_name)
            name = (
                registered.actor
                if registered is not None
                else self.agents.native_actor(raw_name)
            )
        except AgentError as error:
            raise DaemonRequestError(error.code, str(error)) from error
        from mobe.core.app.bootstrap.names import require_agent_name_available
        from mobe.core.domain.cells.interface import refuse_before_first_start, refuse_foreign_owner_launch

        require_agent_name_available(self, name)
        registered = self.agents.get(name)
        if expected_entity_token is not None and (registered is None or registered.entity_token != expected_entity_token):
            raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, "Agent changed before fenced start")
        if registered is None:
            try:
                registered = self.agents.current(name)
            except AgentError as error:
                raise DaemonRequestError(error.code, str(error)) from error
        from .communications.operator import require_unreserved

        require_unreserved(self, registered, params.get("member") or name)
        refuse_before_first_start(registered)
        refuse_foreign_owner_launch(registered, self.owner)
        spec = HarnessLaunchSpec.from_json({**params, "provider": harness, "name": name}, "provider")
        from mobe.core.app.application.model_binding.admission import prepare_start

        spec = prepare_start(self, spec, expected_entity_token=expected_entity_token)
        if spec.effort is not None:
            from mobe.core.runtime.harness.model_provider import (
                ModelProviderError,
                with_reasoning_effort,
            )

            try:
                spec = replace(
                    spec,
                    args=with_reasoning_effort(harness, spec.args, spec.effort),
                    effort=None,
                )
            except ModelProviderError as error:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT, str(error)
                ) from error
        # The agent record is durable launch intent: an explicit request is
        # merged with (and wins over) the harnessArgs stored by an earlier
        # ``agent create``/registration, so a resident pi agent that was once
        # started with ``-- --approve`` starts the same way again.  This is the
        # single funnel for ``mobe start``, daemon restore re-submission and
        # the routine coordinator's wake, which is why the merge lives here.
        effective_args, registered_agent, stored_args = self._effective_harness_args(
            name,
            harness,
            spec.args,
            ignore_stored=params.get("ignoreStoredHarnessArgs") is True,
            **({"exclude_stored_pi_approval": True} if exclude_stored_pi_approval else {}),
            **({"interactive_cwd": spec.cwd} if harness == "pi" and not spec.headless else {}),
        )
        if expected_entity_token is not None and (registered_agent is None or registered_agent.entity_token != expected_entity_token):
            raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, "Agent changed before fenced start")
        spec = replace(spec, args=effective_args)
        fresh_previous: str | None = None
        if "sessionRef" not in params:
            # A managed restart reuses the desired spec but lifecycle.start
            # rebuilds it from the IPC payload.  Keep a session ref learned
            # from the running connector; only the caller can explicitly
            # replace it (card 708).
            prior = next(
                (item for item in self.desired_state.load().harnesses
                 if (item.harness, item.name, item.member or item.name)
                 == (spec.harness, spec.name, spec.member or spec.name)),
                None,
            )
            if prior is not None and prior.session_ref is not None:
                from mobe.core.app.terminals.members import pi_session_holder

                if pi_session_holder(self, spec, prior.session_ref) is None:
                    spec = replace(spec, session_ref=prior.session_ref)
                else:
                    fresh_previous = prior.session_ref
        if spec.pinned_owner is not None and spec.pinned_owner != self.owner:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "start cannot create a foreign-owner entity",
            )
        resume_ref = spec.session_ref if "sessionRef" in params else None
        if resume_ref is not None:
            self._require_resumable_session(spec, resume_ref)
        home_receipt = self._prepare_managed_agent_home(registered_agent)
        if not spec.headless and spec.harness == "codex":
            from .agent_start.preflight import check_codex_launch

            check_codex_launch(self, spec, registered_agent, home_receipt)
        self._create_record_before_start(
            spec, fenced=expected_entity_token is not None
        )
        seed_launch_policy(self, spec.name, spec.harness)
        actor_uri = self._canonical_harness_uri(spec.name, spec)
        named_member = spec.member not in (None, spec.name)
        prior_agent = registered_agent if named_member else self.agents.get(actor_uri)
        if named_member and prior_agent is not None and expected_entity_token is None:
            expected_entity_token = prior_agent.entity_token
        operation_id = str(
            params.get("operationId")
            or f"lifecycle-start:{uuid4().hex}"
        )
        agent_for_restore = self.agents.get(spec.name)
        if expected_entity_token is not None and (agent_for_restore is None or agent_for_restore.entity_token != expected_entity_token):
            raise DaemonRequestError(ipc_errors.AGENT_INCARNATION_MISMATCH, "Agent changed before restore disposition update")
        if agent_for_restore is not None:
            self.agents.clear_restore_disposition(
                spec.name,
                expected_entity_token=agent_for_restore.entity_token,
            )
            self._publish_restore_eligibility(
                spec=spec,
                entity_token=agent_for_restore.entity_token,
                suppressed=False,
            )
        if resume_ref is not None and not spec.headless:
            self._supersede_earlier_member_refs(self._canonical_harness_uri(spec.name, spec), resume_ref)
        self.__dict__.setdefault("_new_conversations", set()).discard(spec.name)
        self.__dict__.setdefault("_promised_sessions", {})[(spec.name, spec.member or spec.name)] = (
            resume_ref if promise_session else None)
        intent_manager = self._lifecycle_manager if fresh_previous is not None else None
        if intent_manager is not None:
            fresh_entry = (spec.harness, spec.name, spec.member or spec.name, None if agent_for_restore is None else agent_for_restore.entity_token, fresh_previous)
            intent_manager.acquire_operation_intent(operation_id, lambda: self.__dict__.setdefault("_fresh_start_sessions", {}).setdefault(operation_id, fresh_entry))
        try:
            target = replace(
                self._lifecycle_spec(spec), expected_entity_token=expected_entity_token,
                retained_stopped=retained_stopped_launch, defer_handover=bool(handover_sources),
            )
            maker = LifecycleOperation.create if expected_entity_token is None else LifecycleOperation.resume
            operation = replace(maker(operation_id, target), observed_entity_token=prior_agent.entity_token if prior_agent is not None else None)
            result = self._run_lifecycle_operation(operation)
        except DaemonRequestError as start_error:
            raise self._start_failure_with_harness_error(spec, start_error) from start_error
        finally:
            if intent_manager is not None:
                intent_manager.release_operation_intent(operation_id)
        established_ref = resume_ref
        if resume_ref is not None:
            # The create operation has settled; readiness is expected to
            # be there already, so the check waits one margin, not a
            # budget of its own.  Capture the worker's own published refusal
            # BEFORE the strict check: on failure it deactivates the worker,
            # which removes the row the refusal lives on.
            last_error = self._harness_last_error(spec)
            try:
                established_ref = self._verify_started_resume(
                    spec, resume_ref, timeout=LIFECYCLE_WAIT_MARGIN_SECONDS,
                    **({"stopped_undo": operation} if retained_stopped_launch is not None else {}),
                )
            except DaemonRequestError as resume_error:
                raise self._start_failure_with_harness_error(
                    spec, resume_error, last_error=last_error
                ) from resume_error
        readiness_confirmed = self._observe_start_readiness(spec.harness, name, member=spec.member)
        self._supersede_earlier_member_refs(self._canonical_harness_uri(spec.name, spec))
        if readiness_confirmed and handover_sources:
            from .agent_start.orchestrator import confirm_member_handover
            confirm_member_handover(self, spec, operation_id, handover_entity_token, handover_sources)
        nudge_member_reconcile(self, spec.name)
        if readiness_confirmed and prior_agent is not None:
            if not named_member:
                self._record_native_session(spec, actor_uri, prior_agent)
            self.agents.record_activity(prior_agent.uri, expected_entity_token=prior_agent.entity_token)
        handover = (
            HandoverNotice(
                actor=prior_agent.actor,
                previous_harness=prior_agent.last_harness,
                previous_session_id=prior_agent.last_session_id,
                next_harness=harness,
            )
            if not named_member and prior_agent is not None
            and prior_agent.last_harness is not None
            and prior_agent.last_harness != harness
            else None
        )
        warnings = self._startup_warnings(spec)
        warnings.extend(self._note_new_conversation(spec, retained_stopped_launch))
        if stored_args and params.get("ignoreStoredHarnessArgs") is True:
            warnings.append(
                "Ignoring stored harness_args for this start only; "
                "the stored map is unchanged."
            )
        elif stored_args:
            warnings.append(
                f"Using stored harness_args for {harness}; explicit launch options take precedence. "
                "Inspect or change them with mobe agent args show|set|clear."
            )
        return {
            "ok": True,
            **({"warnings": warnings} if warnings else {}),
            "id": f"{harness}:{name}",
            "operationId": operation_id,
            "changed": bool(result.completed_effects),
            "actor": (
                actor_uri
                if prior_agent is not None
                else self._canonical_harness_uri(spec.name, spec)
            ),
            **(
                {"sessionRef": established_ref}
                if resume_ref is not None
                else {}
            ),
            **({} if readiness_confirmed else {"readiness": "unconfirmed"}),
            **(
                {"harnessHandover": handover.to_json()}
                if handover is not None
                else {}
            ),
        }

    def _note_new_conversation(
        self, spec: HarnessLaunchSpec, retained: HarnessLaunchSpec | None
    ) -> tuple[str, ...]:
        """Say once that a start did not continue the conversation of the member.

        The terminal connector notes a saved session that is missing (#2542); a
        conversation from before the update is noted here.
        ``agent.list`` shows it as ``restoreStatus: new-session`` until the
        next start of the Agent or of the daemon.
        """

        from mobe.core.runtime.agent.interface import NEW_CONVERSATION_NOTE, take_replaced_session

        shown = self.__dict__.setdefault("_new_conversations", set())
        if retained is not None and take_replaced_session(
            self.state_db, spec.harness, spec.member or spec.name
        ) is not None and spec.session_ref is None:
            shown.add(spec.name)
        return (NEW_CONVERSATION_NOTE,) if spec.name in shown else ()

    def _startup_warnings(self, spec: HarnessLaunchSpec) -> list[str]:
        """What the program of this member reported when it started."""
        return [
            warning
            for row in (self._harnesses.status() if self._harnesses is not None else ())
            if row.get("runtime") == spec.harness and matches_member(row, spec.name, spec.member)
            for warning in row.get("warnings", ())
        ]

    def _observe_start_readiness(self, harness: str, name: str, *, member: str | None = None) -> bool:
        """Wait for readiness or a refusal, whichever the actor reports first.

        The lifecycle operation completes when the launcher returned a
        handle, and that handle alone is not readiness: a streaming harness
        can refuse its own start on the next reconcile tick (Pi P2 trust is
        the production case).  A false readiness after the bounded window is
        reported as unconfirmed, never as a successful ready start.
        """

        wait_ready = getattr(self._harnesses, "wait_ready", None)
        ready = False
        if callable(wait_ready):
            try:
                target = {"member": member} if member not in (None, name) else {}
                ready = bool(wait_ready(harness, name, START_FAILURE_OBSERVATION_SECONDS, **target))
            except DaemonRequestError:
                raise
            except Exception:  # noqa: BLE001 - status below is authoritative
                ready = False
        status = getattr(self._harnesses, "status", None)
        if not callable(status):
            return ready
        error = _visible_start_failure(tuple(status()), harness, name, member)
        if error is not None:
            raise DaemonRequestError(ipc_errors.HARNESS_START_FAILED, error)
        if ready:
            return True
        if callable(wait_ready):
            return False
        deadline = time.monotonic() + START_FAILURE_OBSERVATION_SECONDS
        while time.monotonic() < deadline:
            error = _visible_start_failure(tuple(status()), harness, name, member)
            if error is not None:
                raise DaemonRequestError(ipc_errors.HARNESS_START_FAILED, error)
            time.sleep(0.05)
        return False

    def lifecycle_down(self, params, *, keep_intent: bool = False) -> Any:
        """Stop what ``params`` names: what is saved as running, and what is starting.

        Three starts can still be under way (#2528): a first start, one that
        waits for its next try, and a restart after a crash.  The first two
        belong to a start operation, the third to a saved row whose removal
        finds no process yet, so its launcher call is waited for afterwards.
        That wait needs no saved row: a repeated stop still sees the call.
        The waits for starts share one limit; stopping a saved row has its own.
        A member the cell reconciler started without a saved row is not found.
        """

        deadline = time.monotonic() + LIFECYCLE_WAIT_MARGIN_SECONDS
        state = self.desired_state.load()
        removed: list[str] = []
        pending: tuple[str, ...] = ()
        targets = None
        end_starts = None
        if not is_adapter_provider(params.get("provider")):
            end_starts = getattr(self._harnesses, "end_unfinished_starts", None)
        if end_starts is not None:
            if params.get("all") is not True:
                requested = _required_string(params.get("target"), "target")
                targets = tuple({requested, self._agent_name_for(requested) or requested})
            try:
                ended, pending = end_starts(
                    targets, params.get("provider"), timeout=LIFECYCLE_WAIT_MARGIN_SECONDS
                )
            except DomainCommandError as error:
                raise DaemonRequestError(
                    ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS,
                    f"Not stopped: the daemon is busy with other Agents ({error}). Stop it again.",
                ) from error
            removed.extend(ended)
            state = self.desired_state.load()
        agents_only = params.get("agentsOnly") is True
        if params.get("all") is True:
            if not agents_only and self._lark_client is not None:
                for adapter in state.adapters:
                    self._leave_adapter_stopped(adapter.name)
                    self._lark_client.stop(adapter.name)
                    removed.append(f"{adapter.provider}:{adapter.name}")
            for spec in state.harnesses_to_stop():
                operation_id = f"lifecycle-down:{uuid4().hex}"
                self._run_lifecycle_operation(
                    LifecycleOperation.deactivate(operation_id, self._lifecycle_spec(spec))
                )
                removed.append(f"{spec.harness}:{spec.name}")
        else:
            target = _required_string(params.get("target"), "target")
            harness = params.get("provider")
            matched_adapter = False
            if not agents_only:
                for adapter in state.adapters:
                    if ((harness is None and target in {adapter.name, f"{adapter.provider}:{adapter.name}"})
                            or (harness == adapter.provider and target == adapter.name)):
                        matched_adapter = True
                        if self._lark_client is not None:
                            self._leave_adapter_stopped(adapter.name)
                            self._lark_client.stop(adapter.name)
                            removed.append(f"{adapter.provider}:{adapter.name}")
            lookup: list[str | None] = []

            def resolved_name() -> str | None:
                if not lookup:
                    lookup.append(self._agent_name_for(target))
                return lookup[0]

            for spec in state.harnesses_to_stop():
                named = target == spec.name or resolved_name() == spec.name
                if (
                    harness is None
                    and (named or target == f"{spec.harness}:{spec.name}")
                ) or (harness == spec.harness and named):
                    operation_id = f"lifecycle-down:{uuid4().hex}"
                    target_spec = replace(self._lifecycle_spec(spec), keep_intent=keep_intent)
                    self._run_lifecycle_operation(
                        LifecycleOperation.deactivate(operation_id, target_spec)
                    )
                    removed.append(f"{spec.harness}:{spec.name}")
                    self.__dict__.get("_refused_starts", {}).pop(spec.name, None)
            if not removed and not matched_adapter and not is_adapter_provider(harness):
                # Nothing in desired state matched, but `down` is also the
                # documented remedy when a start is refused. Release the
                # binding anyway so a connector whose spec vanished
                # without a clean stop can never strand its agent's name
                # behind an error that tells the user to run this.
                released = resolved_name()
                if released is not None:
                    self._release_agent_binding(self.agents.uri_for(released))
        if end_starts is not None:
            left = self._harnesses.await_starts_ended(
                targets, params.get("provider"), timeout=deadline - time.monotonic()
            )
            pending = tuple(dict.fromkeys((*pending, *left)))
        if pending:
            raise DaemonRequestError(
                ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS,
                f"Not stopped yet: {', '.join(pending)}. Its last start is still ending and is "
                "normally stopped once it answers. Check again later, and stop it again if "
                "it still runs. Wait before starting it: a start is refused until then.",
            )
        return {"ok": True, "removed": removed}
