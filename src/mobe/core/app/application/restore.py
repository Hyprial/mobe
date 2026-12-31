"""Startup restore: adapter/harness restoration, eligibility projection, dormant wake scans and the restore gate thread."""

from __future__ import annotations

from __future__ import annotations
import threading
from dataclasses import replace
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any, TYPE_CHECKING
from mobe.kernel import AdmissionResult
from mobe.core.domain.pac.contracts.restore import PacRestoreFacts
from mobe.core.app.application.messaging.subscription import notify_agent_directory, start_agent_directory
from mobe.core.app.application.model_binding.waiting import waits_for_model
from mobe.core.runtime.ports import BoundedCadence
from mobe.identity import (
    Agent,
)
from mobe.identity import (
    RestorePolicyError,
    desired_generation,
    is_inactive,
)
from mobe.kernel import DaemonStartupPhase
from mobe.kernel import PortAdmission
from mobe.kernel import HarnessLaunchSpec, ipc_errors
from mobe.core.app.composition  import (
    DomainCommandError,
)
from mobe.core.runtime.harness.runtime.ports  import (
    RestoreEligibilityProjection,
)
from mobe.core.app.lifecycle_manager  import (
    LifecycleOperation,
    LifecycleState,
)
if TYPE_CHECKING:
    pass

from mobe.core.app.application.initialization.restore_round import (
    _RESTORE_POLL_SECONDS,
    RESTORE_ROUND_SECONDS,
    _restore_key,
    _RestoreRoundMixin,
)
from mobe.core.app.application.startup import (
    _mirror_startup_event_to_stderr,
)


class _RestoreMixin(_RestoreRoundMixin):
    """Application cluster mixin; the state owner is DaemonApplication."""

    _adapters_to_restore: Mapping[str, threading.Lock] = {}

    def _restore_adapters(self) -> None:
        """Start the declared adapters one by one, off the serving path.

        The lock makes the check and the start one step: a stop either comes
        first and leaves nothing to start, or waits and stops what started.
        """

        assert self._lark_client is not None
        attempted = 0
        restored = 0
        failed = 0
        for name in sorted(self._adapters_to_restore):
            if self.stop_event.is_set():
                break
            with self._adapters_to_restore[name]:
                if name in self._adapters_stopped_early:
                    continue
                attempted += 1
                try:
                    self._lark_client.start(name)
                    restored += 1
                except (DomainCommandError, RuntimeError):
                    failed += 1
        self._log(
            "info",
            "adapter",
            "adapter.recovery.completed",
            attempted=attempted,
            restored=restored,
            failed=failed,
        )

    def _leave_adapter_stopped(self, name: str) -> None:
        """Called before a stop: restore no longer starts this adapter.

        It waits for a start of this adapter that is under way, at most as long
        as ``LarkPortClient`` waits for one command (15 seconds).
        """

        lock = self._adapters_to_restore.get(name)
        if lock is not None:
            with lock:
                self._adapters_stopped_early.add(name)

    def _pending_restore_work(self, agent: Agent) -> bool:
        """Whether durable work waits for ``agent`` under any key it reads.

        The keys are its official address (``_consumer_read_keys``, the key
        the headless runtime pull and the session fetch drain) and its bare
        name.
        """

        inbox = self._inbox
        if inbox is None:
            return False
        keys = (*self._consumer_read_keys(agent.uri), agent.actor)
        reader = getattr(inbox, "has_pending_work", None)
        if not callable(reader):
            reader = getattr(inbox, "pending_messages", None)
            if not callable(reader):
                return False
        return any(reader(key) for key in keys)

    def _pac_restore_fact(self, actor: str) -> PacRestoreFacts | None:
        authority = self._pac_graph_authority
        reader = getattr(authority, "restore_facts", None)
        if not callable(reader):
            return None
        try:
            return reader(actor)
        except Exception as error:  # noqa: BLE001 - unavailable facts fail open
            self._log(
                "warn",
                "daemon",
                "restore-pac-facts-degraded",
                actor=actor,
                errorType=type(error).__name__,
            )
            return None

    def _publish_restore_eligibility(
        self,
        *,
        spec: HarnessLaunchSpec,
        entity_token: str,
        suppressed: bool,
    ) -> None:
        harnesses = self._harnesses
        if harnesses is None:
            return
        submit = getattr(harnesses, "submit_restore_eligibility", None)
        if not callable(submit):
            return
        current_agent = self.agents.projection(spec.name)
        if current_agent is None or current_agent.entity_token != entity_token:
            return
        current_spec = next(
            (
                item
                for item in self.desired_state.load().harnesses
                if item.harness == spec.harness and item.name == spec.name
            ),
            None,
        )
        if (
            current_spec is None
            or desired_generation(current_spec) != desired_generation(spec)
        ):
            return
        with self._restore_eligibility_lock:
            self._restore_eligibility_version += 1
            version = self._restore_eligibility_version
        eligibility = RestoreEligibilityProjection(
            actor=spec.name,
            entity_token=entity_token,
            desired_generation=desired_generation(spec),
            suppressed=suppressed,
            source_generation=self._agent_session_domains.agent.generation,
            source_version=version,
        )
        if self._restore_classifying:
            with self._restore_eligibility_lock:
                if (
                    spec.name in self._pending_restore_eligibility
                    or len(self._pending_restore_eligibility)
                    < self._restore_eligibility_capacity
                ):
                    self._pending_restore_eligibility[spec.name] = eligibility
            return
        admission = submit(eligibility)
        with self._restore_eligibility_lock:
            if admission is PortAdmission.ACCEPTED:
                self._pending_restore_eligibility.pop(spec.name, None)
            elif (
                spec.name in self._pending_restore_eligibility
                or len(self._pending_restore_eligibility)
                < self._restore_eligibility_capacity
            ):
                self._pending_restore_eligibility[spec.name] = eligibility
        if admission is PortAdmission.OVERLOADED:
            self._log(
                "warn",
                "daemon",
                "harness.restore_eligibility_overloaded",
                actor=spec.name,
            )

    def _retry_restore_eligibility(self) -> None:
        harnesses = self._harnesses
        if harnesses is None:
            return
        submit = getattr(harnesses, "submit_restore_eligibility", None)
        if not callable(submit):
            return
        with self._restore_eligibility_lock:
            pending = tuple(self._pending_restore_eligibility.items())[
                : self._restore_eligibility_batch
            ]
        for actor, eligibility in pending:
            if not self._restore_eligibility_current(eligibility):
                with self._restore_eligibility_lock:
                    if self._pending_restore_eligibility.get(actor) == eligibility:
                        self._pending_restore_eligibility.pop(actor, None)
                continue
            admission = submit(eligibility)
            if admission is PortAdmission.ACCEPTED:
                with self._restore_eligibility_lock:
                    if self._pending_restore_eligibility.get(actor) == eligibility:
                        self._pending_restore_eligibility.pop(actor, None)
            elif admission is PortAdmission.OVERLOADED:
                break

    def _restore_eligibility_current(
        self, eligibility: RestoreEligibilityProjection
    ) -> bool:
        agent = self.agents.projection(eligibility.actor)
        if agent is None or agent.entity_token != eligibility.entity_token:
            return False
        spec = next(
            (
                item
                for item in self.desired_state.load().harnesses
                if item.name == eligibility.actor
            ),
            None,
        )
        return bool(
            spec is not None
            and desired_generation(spec) == eligibility.desired_generation
        )

    def _restore_policy_or_degraded(self):
        """Retain the dev refresh entry through the policy storage owner."""
        try:
            self._restore_policy.refresh(wait=True)
            projection = self._restore_policy.projection()
            if projection.degraded is not None:
                raise RestorePolicyError(projection.degraded)
        except (OSError, RestorePolicyError, TimeoutError) as error:
            if self._restore_policy_degraded != str(error):
                self._log("warn", "daemon", "restore-policy-degraded",
                          errorType=type(error).__name__, detail=str(error)[:500])
            self._restore_policy_degraded = str(error)
            return None
        self._restore_policy_degraded = None
        return projection.policy

    def _restore_threshold_for_status(self) -> int:
        return self._restore_policy.projection().policy.threshold_ms

    def _is_restore_suppressed_spec(self, spec: HarnessLaunchSpec) -> bool:
        """Legacy query entry, with incarnation-fenced owner mutations."""
        agent = self.agents.get(spec.name)
        projection = self.agents.projection(spec.name)
        if agent is None or projection is None or projection.restore_disposition is None:
            return False
        disposition = projection.restore_disposition
        policy = self._restore_policy_or_degraded()
        try:
            allowed = (
                policy is None
                or disposition.desired_generation != desired_generation(spec)
                or self._pending_restore_work(agent)
                or policy.policy_for(agent.actor) == "always"
                or projection.block is not None
            )
        except Exception as error:  # noqa: BLE001 - unreadable override restores
            self._restore_policy_degraded = str(error)
            allowed = True
        if allowed:
            self.agents.clear_restore_disposition(
                agent.actor, expected_entity_token=agent.entity_token,
                expected_desired_generation=disposition.desired_generation,
                expected_disposition_token=disposition.disposition_token,
            )
            return False
        return True

    def _classify_restore_specs(
        self, specs: tuple[HarnessLaunchSpec, ...], *, wanted: str | None = None
    ) -> tuple[HarnessLaunchSpec, ...]:
        """The launches to start; *wanted* says a "message" or a start "by-hand" asked for them."""
        specs = self._merge_stored_harness_args(specs)
        from mobe.core.app.application.model_binding.facts import pin_saved_session

        asked = {"wanted": wanted} if wanted else {}
        return tuple(pin_saved_session(self, spec) for spec in self._classify_activity_restore_specs(specs, **asked))

    def _merge_stored_harness_args(
        self, specs: tuple[HarnessLaunchSpec, ...]
    ) -> tuple[HarnessLaunchSpec, ...]:
        """Re-apply each agent's stored harnessArgs to the desired-state row.

        Desired state is the row that was written by an earlier start; the
        agent record is the same intent's durable home.  A ``mobe start``
        whose explicit args were merged at admission already wrote the merged
        value here, but a row persisted before that merge (or edited out of
        band) must still restore with the stored flags -- otherwise a resident
        pi agent loses its ``--approve`` on the next daemon restart.
        """

        merged: list[HarnessLaunchSpec] = []
        for spec in specs:
            if spec.harness == "external":
                merged.append(spec)
                continue
            args, _agent, _stored = self._effective_harness_args(
                spec.name,
                spec.harness,
                spec.args,
                ignore_stored=False,
                reject_invalid=False,
                **({"interactive_cwd": spec.cwd} if spec.harness == "pi" and not spec.headless else {}),
            )
            merged.append(spec if args == spec.args else replace(spec, args=args))
        return tuple(merged)

    def _classify_activity_restore_specs(self, specs, *, wanted=None):
        self._restore_policy_or_degraded()
        policy_projection = self._restore_policy.projection()
        if policy_projection.degraded is not None or self._restore_policy_degraded is not None:
            if self._restore_policy_degraded_version != policy_projection.version:
                self._restore_policy_degraded_version = policy_projection.version
                self._log(
                    "warn",
                    "daemon",
                    "restore-policy-degraded",
                    detail=policy_projection.degraded or self._restore_policy_degraded,
                )
            for spec in specs:
                agent = self.agents.get(spec.name)
                if agent is None:
                    continue
                self.agents.clear_restore_disposition(
                    agent.actor,
                    expected_entity_token=agent.entity_token,
                )
                self._publish_restore_eligibility(
                    spec=spec,
                    entity_token=agent.entity_token,
                    suppressed=False,
                )
            return specs
        policy = policy_projection.policy
        restored: list[HarnessLaunchSpec] = []
        before = set(self._restore_activity_unknown)
        self._restore_activity_unknown.difference_update(spec.name for spec in specs)
        now_ms = self._restore_now_ms()
        for spec in specs:
            agent = self.agents.get(spec.name)
            projection = self.agents.projection(spec.name)
            if agent is None or projection is None:
                restored.append(spec)
                continue
            pac = self._pac_restore_fact(agent.actor)
            if pac is None:
                restored.append(spec)
                self._publish_restore_eligibility(
                    spec=spec,
                    entity_token=agent.entity_token,
                    suppressed=False,
                )
                continue
            if wanted != "by-hand" and bool(getattr(pac, "terminal", False)):
                self.agents.clear_restore_disposition(
                    agent.actor,
                    expected_entity_token=agent.entity_token,
                )
                self._publish_restore_eligibility(
                    spec=spec,
                    entity_token=agent.entity_token,
                    suppressed=False,
                )
                continue
            agent_policy = policy.policy_for(agent.actor)
            pending = wanted is not None or self._pending_restore_work(agent) or bool(
                getattr(pac, "pending_work", False)
            )
            blocked = projection.block is not None
            # #1803 item 5: a held graph with no current requested work keeps
            # its workers down, and a *block* is not work -- a blocked worker of
            # an idle held graph is still pre-spawned work, so the suppression
            # outranks it.  A request (pending above) or an explicit ``always``
            # policy still restores; the coordinator starts the worker on demand
            # through the normal up path.
            held_idle = bool(getattr(pac, "held_idle", False)) and not pending
            override = (
                "pending-work"
                if pending
                else ("per-agent" if agent_policy == "always" else "none")
            )
            activity_unknown = agent.last_active_at_ms is None
            effective_activity = (
                agent.last_active_at_ms
                if agent.last_active_at_ms is not None
                else agent.created_at_ms
            )
            idle_age_ms = max(0, now_ms - effective_activity)
            inactive = is_inactive(
                effective_activity,
                now_ms=now_ms,
                threshold_ms=policy.threshold_ms,
            )
            should_restore = override != "none" or (
                not held_idle
                and (
                    blocked
                    or (
                        agent_policy != "never"
                        and (activity_unknown or not inactive)
                    )
                )
            )
            if should_restore:
                self.agents.clear_restore_disposition(
                    agent.actor,
                    expected_entity_token=agent.entity_token,
                )
                restored.append(spec)
                if activity_unknown:
                    self._restore_activity_unknown.add(agent.actor)
                    self.agents.record_activity(agent.actor)
                self._publish_restore_eligibility(
                    spec=spec,
                    entity_token=agent.entity_token,
                    suppressed=False,
                )
                continue
            self.agents.suppress_restore(
                agent.actor,
                desired_generation=desired_generation(spec),
                last_active_at_ms=agent.last_active_at_ms,
                idle_age_ms=idle_age_ms,
                restore_threshold_ms=policy.threshold_ms,
                restore_override=(
                    "per-agent"
                    if agent_policy == "never"
                    else ("pac-held-idle" if held_idle else "none")
                ),
                activity_unknown=False,
            )
            self._publish_restore_eligibility(
                spec=spec,
                entity_token=agent.entity_token,
                suppressed=True,
            )
            self._log(
                "info", "daemon", "harness.restore.idle_suppressed",
                actor=agent.uri, idleAgeMs=idle_age_ms,
                restoreThresholdMs=policy.threshold_ms,
            )
        for actor in before ^ self._restore_activity_unknown:
            notify_agent_directory(self, actor)
        return tuple(restored)

    def _legacy_restore_wake_running(self, operation_id, spec):
        """Observe the old CREATE object; never re-submit it as RESUME.

        None defers while an accepted legacy operation is still in progress.
        Lookup/status failures propagate to the caller's fail-closed retry path.
        A receipt alone is not proof that the worker is currently running.
        """
        try:
            receipt = self._lifecycle_manager.result(operation_id)
        except KeyError:
            return False
        if receipt.operation_id != operation_id:
            raise RuntimeError("legacy wake receipt identity mismatch")
        if receipt.state in {LifecycleState.RUNNING, LifecycleState.COMPENSATING}:
            return None
        # A terminal stop receipt may precede publication of the status view.
        # Ask the runtime owner to refresh it, using its existing bounded port;
        # neither a historical receipt nor a cached row proves current liveness.
        # Restore is the only consumer allowed a native read; the port mints a
        # one-shot capability and the runtime owner validates it.
        self._harnesses.observe_runtime_facts()
        running = any(row.get("runtime") == spec.harness and row.get("name") == spec.name
                      and row.get("running") is True for row in self._harnesses.status())
        if running and receipt.state is not LifecycleState.COMPLETED:
            self._log("warn", "daemon", "harness.restore.legacy_inconsistent",
                      actor=spec.name, operationId=operation_id)
            return None
        return running

    def _wake_dormant_agent(self, actor: str, *, reason: str) -> bool:
        from mobe.core.domain.cells.interface import attached_earlier

        agent = self.agents.get(actor)
        projection = self.agents.projection(actor)
        if (
            agent is None
            or attached_earlier(agent)
            or projection is None
            or projection.restore_disposition is None
        ):
            return False
        disposition = projection.restore_disposition
        spec = next(
            (
                item
                for item in self.desired_state.load().harnesses
                if item.name == agent.actor and item.status != "stopped"
            ),
            None,
        )
        if spec is None:
            self.agents.clear_restore_disposition(
                agent.actor,
                expected_entity_token=agent.entity_token,
                expected_desired_generation=disposition.desired_generation,
                expected_disposition_token=disposition.disposition_token,
            )
            return True
        if waits_for_model(self, spec):
            return True
        if disposition.desired_generation != desired_generation(spec):
            cleared_stale = self.agents.clear_restore_disposition(
                agent.actor,
                expected_entity_token=agent.entity_token,
                expected_desired_generation=disposition.desired_generation,
                expected_disposition_token=disposition.disposition_token,
            )
            if cleared_stale:
                self._publish_restore_eligibility(
                    spec=spec,
                    entity_token=agent.entity_token,
                    suppressed=False,
                )
        try:
            if self._lifecycle_manager is not None:
                suffix = (f"{agent.actor}:{agent.entity_token}:"
                          f"{disposition.disposition_token}:{desired_generation(spec)}")
                legacy_running = self._legacy_restore_wake_running(
                    f"restore-wake:{suffix}", spec)
                if legacy_running is None:
                    return False
                if not legacy_running:
                    self._run_lifecycle_operation(
                        LifecycleOperation.resume(
                            f"resume-wake:{suffix}",
                            replace(self._lifecycle_spec(spec), expected_entity_token=agent.entity_token),
                        )
                    )
            elif self._harnesses is not None:
                self._harnesses.start(spec)
        except Exception as error:  # noqa: BLE001 - durable intent remains
            self._log(
                "warn",
                "daemon",
                "harness.restore.wake_failed",
                actor=agent.uri,
                reason=reason,
                errorType=type(error).__name__,
            )
            return False
        self.agents.clear_restore_disposition(
            agent.actor,
            expected_entity_token=agent.entity_token,
            expected_desired_generation=disposition.desired_generation,
            expected_disposition_token=disposition.disposition_token,
        )
        current = self.agents.projection(agent.actor)
        if current is not None and current.restore_disposition is None:
            self._publish_restore_eligibility(
                spec=spec,
                entity_token=agent.entity_token,
                suppressed=False,
            )
        self._log(
            "info", "daemon", "harness.restore.woken",
            actor=agent.uri, reason=reason,
        )
        return True

    def _restore_wake_scan(self, _observed_at_ms: int) -> None:
        policy = self._restore_policy.projection()
        with self._restore_wake_lock:
            requested = tuple(self._restore_wake_requests.items())[
                : self._restore_wake_batch
            ]
        requested_actors = {actor for actor, _reason in requested}
        for actor, reason in requested:
            projection = self.agents.projection(actor)
            settled = (
                projection is None
                or projection.restore_disposition is None
                or self._wake_dormant_agent(actor, reason=reason)
            )
            if settled:
                with self._restore_wake_lock:
                    if self._restore_wake_requests.get(actor) == reason:
                        self._restore_wake_requests.pop(actor, None)
        agents = self.agents.list()
        if not agents:
            return
        start = self._restore_wake_cursor % len(agents)
        ordered = (*agents[start:], *agents[:start])
        selected = ordered[: self._restore_wake_batch]
        self._restore_wake_cursor = (start + len(selected)) % len(agents)
        if policy.degraded is not None:
            if self._restore_policy_degraded_version != policy.version:
                self._restore_policy_degraded_version = policy.version
                self._log(
                    "warn",
                    "daemon",
                    "restore-policy-degraded",
                    detail=policy.degraded,
                )
            for agent in selected:
                projection = self.agents.projection(agent.actor)
                if (
                    projection is not None
                    and projection.restore_disposition is not None
                ):
                    self._wake_dormant_agent(agent.actor, reason="policy-degraded")
            return
        for agent in selected:
            if agent.actor in requested_actors:
                continue
            projection = self.agents.projection(agent.actor)
            if projection is None or projection.restore_disposition is None:
                continue
            pac = self._pac_restore_fact(agent.actor)
            if pac is not None and bool(getattr(pac, "terminal", False)):
                cleared = self.agents.clear_restore_disposition(
                    agent.actor,
                    expected_entity_token=agent.entity_token,
                    expected_desired_generation=(
                        projection.restore_disposition.desired_generation
                    ),
                    expected_disposition_token=(
                        projection.restore_disposition.disposition_token
                    ),
                )
                if cleared:
                    self._publish_agent_restore_allow(agent)
                continue
            pending = self._pending_restore_work(agent) or bool(
                pac is not None and getattr(pac, "pending_work", False)
            )
            reason = (
                "blocked"
                if projection.block is not None
                else "pending-work"
                if pending
                else "per-agent-always"
                if policy.policy.policy_for(agent.actor) == "always"
                else None
            )
            if reason is not None:
                self._wake_dormant_agent(agent.actor, reason=reason)

    def _retire_failed_member_routes(self) -> None:
        """Retire only leases acquired at this boot for definitively failed launches.

        This runs once, when the restore round ends.  A launch that fails after
        that keeps its lease until the Agent is started, stopped or deleted.
        """
        seeded = getattr(self, "_seeded_member_routes", None)
        if not seeded:
            return
        self._seeded_member_routes = {}
        try:
            rows = self._harnesses.status()
        except Exception as error:
            self._log("warn", "daemon", "harness.recovery.status_unavailable",
                      errorType=type(error).__name__)
            return
        for row in rows:
            if row.get("state") != "failed" or row.get("running") is not False or row.get("starting"):
                continue
            claim = seeded.get((row.get("runtime"), row.get("name"), row.get("id")))
            if claim is None:
                continue
            actor, token = claim
            try:
                self._routes.drop(actor, owner_lease=f"managed:{actor}", expected_resource_token=token)
            except Exception as error:
                self._log("warn", "daemon", "harness.recovery.route_drop_failed",
                          errorType=type(error).__name__)

    def _register_restore_targets(self) -> None:
        """Hand every Agent that was running to the harness actor, starting none.

        This is all the serving gate waits for: it reads this machine's own
        state and one receipt from the actor.  ``ps`` and ``agent.list`` read
        the actor's projection, so the gate must not open before the targets
        are in it.  Only rows whose last result was "running" qualify; a
        "failed" row is displayed and left for a human, and an Agent whose
        deletion has begun is not started again.

        Restore stays the only restart-time starter of a declared row
        (U0BRACE); an explicit start takes the registration over in the actor.
        A registration that fails leaves the daemon serving without those
        Agents, and the log names it.  One that only did not answer in time may
        still have been accepted, so its targets are decided as usual.
        """

        from mobe.core.app.application.model_binding.cleanup import recover_destroyed
        from mobe.core.app.terminals.members import interrupted_connector, launch_resource_token

        recover_destroyed(self)
        state = self.desired_state.load()
        self._adapters_to_restore = {spec.name: threading.Lock() for spec in state.adapters}
        self._adapters_stopped_early: set[str] = set()
        self._restore_deadline = time.monotonic() + RESTORE_ROUND_SECONDS
        self._restore_targets = ()
        self._restore_workers = ()
        if self._harnesses is None or self.stop_event.is_set():
            return
        targets = tuple(
            spec
            for spec in state.harnesses
            if spec.status == "running"
            and (spec.harness != "external" or not interrupted_connector(self, launch_resource_token(state, spec)))
            and ((spec.pinned_owner or self.owner) != self.owner or self.agents.find_destroy_plan(spec.name) is None)
        )
        self._readiness_expected = frozenset(map(_restore_key, targets))
        if not targets:
            return
        self._restore_settlement_id = f"harness:restore:{uuid.uuid4().hex}"
        self._restore_targets = targets
        try:
            self._harnesses.register_restore(self._restore_settlement_id, targets)
        except Exception as error:  # noqa: BLE001 - the daemon outlives its Agents
            self._log(
                "warn",
                "daemon",
                "harness.recovery.failed",
                declared=len(targets),
                errorType=type(error).__name__,
                error=str(error)[:500],
                detail="the daemon serves without restoring these Agents",
            )
            _mirror_startup_event_to_stderr(
                "harness.recovery.failed", declared=len(targets)
            )
            if not (
                isinstance(error, TimeoutError)
                or getattr(error, "code", None) == ipc_errors.DOMAIN_COMMAND_TIMEOUT
            ):
                self._restore_targets = ()
                self._readiness_expected = frozenset()

    def _start_restore_thread(
        self,
        step: Callable[[Callable[[], Any], DaemonStartupPhase], None],
    ) -> None:
        """Register, open the gate and restore beside the accept loop.

        The gate is cleared here, not inside the thread, so a client that
        connects between socket bind and thread start already reads
        ``phase: "restoring"`` from ping.  The thread is a daemon: a restore
        that cannot be unwound must never hold the interpreter open (the
        exit backstop exists for exactly that class of stuck thread), and
        ``_close`` gives it a bounded join before teardown proceeds.
        """

        self._restore_done.clear()
        thread = threading.Thread(
            target=self._open_gate_then_restore,
            args=(step,),
            name="mobe-daemon-restore",
            daemon=True,
        )
        self._restore_thread = thread
        self._restore_started_at = time.monotonic()
        thread.start()

    def _open_gate_then_restore(
        self, step: Callable[[Callable[[], Any], DaemonStartupPhase], None]
    ) -> None:
        """Serve as soon as the targets are registered, then restore them.

        Nothing before ``_restore_done.set()`` may wait for an Agent, an
        adapter or the terminal host (d-boot-without-agents); the static gate
        ``check_network_reachability.py`` follows this method.  Registration
        is the daemon's own startup, so a failure that escapes it still aborts
        the daemon through ``run()``.
        """

        try:
            step(self._register_restore_targets, DaemonStartupPhase.RESTORE_HARNESSES)
            destroy_plans = tuple(plan for plan, _ in self.agents.list_destroy_plans() if plan.last_error is None)
        except BaseException as error:
            self._restore_error = error
            self._request_stop("restore-failed")
            return
        if self.stop_event.is_set():
            return
        self._restore_done.set()
        self._announce_ready()
        if expired := getattr(self, "_expired_connector_stops", ()):
            from mobe.core.app.application.actors.communications.operator.recovery import verify_expired_stops

            self._restore_worker("connector-stops", lambda: verify_expired_stops(self, expired))
        self._restore_in_background(destroy_plans)

    def _announce_ready(self) -> None:
        if (subscriptions := getattr(self, "_subscriptions", None)) is not None:
            subscriptions.catalog_changed()
            start_agent_directory(self)
        self._log("info", "daemon", "daemon.ready", nodeId=self.node_id)
        from mobe.core.app.application.start_backoff import reset_start_failures

        reset_start_failures(self.state_dir)
        self._start_maintenance_scheduler()

    def _restore_in_background(self, destroy_plans: tuple[Any, ...]) -> None:
        """Every step may be slow or fail; none of them affects serving.

        Three steps need no Agent and run beside the round: organization
        discovery reads the sign-in receipt and the registry, the login check
        reads stored marks and credentials, the held reminder reads the PAC
        store and leaves durable messages.  Each may be slow, so none of them
        holds up the Agents either.

        Two wait for the round.  Cell changes and routines may start or restart
        an Agent the round still decides about (#2524 makes that wait per Agent).
        A Codex left from before the update ends first, so the round finds none (#2473).
        A begun deletion ends the Agent's terminal, which needs a host that
        answers, and it is not tried again before the next daemon start.
        """

        from mobe.core.app.terminals.old_codex import end_all

        round_over = threading.Event()
        self._restore_worker("organizations", lambda: self._discover_organizations(round_over))
        self._restore_worker("reminders", self._restore_logins_and_reminders)
        adapters = self._restore_worker(
            "adapters",
            lambda: self._restore_step(self._restore_adapters, DaemonStartupPhase.RESTORE_ADAPTERS),
        )
        self._restore_step(lambda: end_all(self), DaemonStartupPhase.RESTORE_HARNESSES)
        self._restore_step(self._restore_harnesses, DaemonStartupPhase.RESTORE_HARNESSES)
        self._restore_step(self._settle_harness_restore, DaemonStartupPhase.RESTORE_HARNESSES)
        self._wait_for_workers([adapters])
        round_over.set()
        if self.stop_event.is_set():
            return
        for error in self._cell_reconcile_barrier.open():
            self._log(
                "warn",
                "daemon",
                "cell.reconcile.barrier.callback_failed",
                errorType=type(error).__name__,
                error=str(error)[:300],
            )
        self._resume_agent_destroy_plans(destroy_plans)
        from mobe.core.app.terminals.members import announce_unread

        self._restore_step(lambda: announce_unread(self), DaemonStartupPhase.RESTORE_HARNESSES)

    def _restore_logins_and_reminders(self) -> None:
        self._restore_step(self._restore_provider_auth, DaemonStartupPhase.RESTORE_PROVIDER_AUTH)
        if not self.stop_event.is_set():
            self._start_held_reminder()

    def _discover_organizations(self, round_over: threading.Event) -> None:
        """Run the announced discovery; a first sign-in may announce it only during the round."""

        while not self.stop_event.is_set():
            last_look = round_over.is_set()
            discover = getattr(self, "_organization_discovery_after_restore", None)
            if discover is not None:
                self._organization_discovery_after_restore = None
                discover()
                return
            if last_look:
                return
            round_over.wait(_RESTORE_POLL_SECONDS)

    def _restore_provider_auth(self) -> None:
        """Re-open broken provider-auth episodes after a daemon restart.

        追加 1 ①: the dispatch mark blocks the failures that would re-trigger
        a relogin flow, so restore is the bounded re-trigger point.  The
        coordinator reconciles first — a credential fixed while the daemon
        was down is a recovery, not a new flow.
        """

        if self._provider_auth is not None:
            self._provider_auth.resume_after_restore()

    def _submit_restore_wake(
        self, actor: str | None = None, *, reason: str = "scan"
    ) -> AdmissionResult:
        if actor is not None:
            with self._restore_wake_lock:
                if (
                    actor in self._restore_wake_requests
                    or len(self._restore_wake_requests) < self._restore_wake_capacity
                ):
                    self._restore_wake_requests[actor] = reason
        if self._restore_wake_cadence is None:
            self._restore_wake_cadence = BoundedCadence(
                "restore-wake",
                self._restore_wake_scan,
                actor_host=self._agent_session_domains.actor_hosts.host_for("daemon-runtime"),
            )
        return self._restore_wake_cadence.submit(time.time_ns() // 1_000_000)
