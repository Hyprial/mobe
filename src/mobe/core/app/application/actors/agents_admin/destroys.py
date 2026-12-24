# Decision record (W2B-1, 2026-11-21):
# - Replaced raw os.kill(pid, SIGTERM) in _terminate_interactive_carrier with
#   mobe.kernel.terminate_fenced_process.
# Decision record (S9 layer F, 2026-12-09):
# - The interactive_sessions table is gone, so runtime stop no longer reads a
#   fenced interactive carrier: _terminate_interactive_carrier and the
#   unregister/close-route branch are deleted; only headless connectors stop.
# Decision record (KP-298, t1rd ruling 2026-12-08, fix D):
# - When an interactive member's program ends, the harness runtime writes
#   its desired-state row as stopped and then releases the binding, and
#   only afterwards publishes the projection. A refusal check that ran in
#   between still read the member as running and answered
#   AGENT_ALREADY_RUNNING. Same family as KP-281, reached through
#   _refuse_if_running instead of the agent.start preflight.
# - Only when the live binding is interactive and the harness status shows
#   that member running does the check ask the harness runtime to confirm
#   the member's observation (KP-281's confirm_member_observation), with a
#   deadline of LIFECYCLE_WAIT_MARGIN_SECONDS, and then read the live
#   binding again. Still live, a missed deadline, or any confirmation
#   failure is refused as before. Every other case refuses or passes
#   without a confirmation and without waiting.
# - All four callers share _refuse_if_running and so get the same rule.
#   None of them runs inside a worker-status snapshot, which would answer
#   the re-read from the stale copy.
"""Agent destroy/stop operations with destroy reservations and runtime stop."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any
from collections.abc import Callable
from uuid import uuid4
from mobe.core.edge.adapters.transport.network.routing.session_route_coordinator import (
    SessionRefRetirement,
    SessionRouteKind,
)
from mobe.identity import (
    RUNTIME_HEADLESS,
    RUNTIME_INTERACTIVE,
    Agent,
    AgentAlreadyRunning,
    AgentError,
    AgentHomeError,
    DestroyPlan,
)
from mobe.kernel import (
    LIFECYCLE_WAIT_MARGIN_SECONDS,
    DaemonRequestError,
    HarnessLaunchSpec,
    MethodSpec,
    PortAdmission,
    canonical_agent_uri,
    ipc_errors,
    member_actor_parts,
    parse_agent_uri,
)
from mobe.core.app.lifecycle_manager  import (
    LifecycleOperation,
)
from mobe.error.codes import MODEL_CONFIGURATION_INCOMPLETE

from mobe.core.app.application.actors.agents_admin.registry_ops import (
    _AGENT_OPERATION_NAMESPACE,
)
from mobe.core.app.application.ports import RoutinePortError, RoutinePortTimeout
from mobe.core.app.composition.cells import (
    agent_adapter_bindings,
    agent_adapter_bindings_or_unknown,
)
from mobe.core.edge.api.ipc.params import (
    JsonObject,
)


class _Completed(Exception):
    def __init__(self, record: Any) -> None:
        self.record = record


def _replay(record: Any) -> JsonObject:
    result = record.result
    if result is None:
        raise DaemonRequestError(ipc_errors.OPERATION_IN_PROGRESS, "deletion is in progress")
    if result.get("ok") is False:
        raise DaemonRequestError(result["code"], result["message"], data=result.get("data"))
    return dict(result)


class _DestroyRefusal(DaemonRequestError):
    """A refused deletion whose text is written for the user."""


_STARTING = "The Agent was not deleted: it is still starting. Wait until the start has ended, then delete it again."
_UNCONFIRMED = "The Agent was not deleted: it is not confirmed that its program has stopped. If it still runs, end it, then delete the Agent again. If that is still refused, restart the daemon."
_LEFT = "The Agent was not deleted: its program from before the last daemon restart is still running. End process {}, then delete the Agent again."
_LEFT_UNKNOWN = "The Agent was not deleted: it cannot be confirmed that its program from before the last daemon restart has ended. If you still see that program, close it, then delete the Agent again. If that is still refused, restart the computer."
_TERMINAL = "The Agent was not deleted: the terminal service cannot be checked. Make sure it works, then delete the Agent again."
_UNLISTED = "The Agent was not deleted: process {0} is still running, but the terminal service no longer lists it. End process {0}, then delete the Agent again."
_UNSURE = "The Agent was not deleted: the terminal service no longer lists its program, and it cannot be confirmed that it has stopped. If you still see that program, close it, then delete the Agent again. If that is still refused, restart the computer."


def _destroy_failure(spec: MethodSpec, error: BaseException) -> DaemonRequestError:
    code = AgentError.code if isinstance(error, AgentHomeError) else getattr(error, "code", ipc_errors.DAEMON_ERROR)
    if code not in tuple(declared.code for declared in spec.errors):
        code = ipc_errors.DAEMON_ERROR
    data = getattr(error, "data", None) if code == MODEL_CONFIGURATION_INCOMPLETE else None
    text = str(error) if isinstance(error, _DestroyRefusal) else "Agent deletion did not complete; inspect the Agent before a new preview"
    return DaemonRequestError(code, text, data=data)


class _AgentDestroyMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _destroy_snapshot(self, agent: Agent) -> JsonObject:
        plan, _ = self.agents.find_destroy_plan(agent.agent_id) or (None, None)
        live = self.agents.current(agent.actor) is not None
        receipt = self._agent_registry.home_receipt(agent.actor, require_ready=False, validate_mirror=False) if live else None
        routines = self._destroy_routines(agent) if live else []
        counts, digest = self._model_binding_cleanup_summary(agent)
        return {
            "name": agent.actor,
            "plan": None if plan is None else [plan.agent_id, plan.step, plan.last_error],
            "homeToken": receipt.resource_token if receipt is not None else None,
            "adapterBindings": sorted(self.agent_adapter_bindings(agent)) if live else [],
            "routines": sorted((row["name"], row["registrationId"]) for row in routines
                               if plan is None or row["registrationId"] in plan.registration_ids),
            "modelBindingCleanup": counts,
            "modelBindingDigest": digest,
        }

    def _destroy_preview_workspace(self, actor: str, *, live: bool) -> JsonObject:
        workspace = self._read_workspace_summary_for_destroy(actor) if live else None
        if workspace is not None:
            return workspace.to_json()
        home = Path(self.mobe_home) / "agents" / actor
        try:
            exists = os.lstat(home) is not None
        except OSError as error:
            exists = not isinstance(error, FileNotFoundError)
        return {"path": str(home / "workspace"), "exists": exists,
                "files": 0, "bytes": 0, "unreadableEntries": int(exists)}

    def agent_destroy_preview(self, spec: MethodSpec, name: str, *, caller: str, session: str) -> JsonObject:
        planned = self.agents.find_destroy_plan(name)
        agent = self.agents.require(name) if planned is None else planned[1]
        snapshot = self._destroy_snapshot(agent)
        workspace = self._destroy_preview_workspace(agent.actor, live=self.agents.current(agent.actor) is not None)
        pending = sum(
            len(self._inbox.pending_messages(key))
            for key in self.agent_pending_recipient_addresses(agent)
        )
        summary = (
            "Stop this Agent, remove its home, bindings and routines, and discard its pending messages. "
            "This cannot be undone."
        )
        if planned is not None:
            summary = "Continue this deletion. Remaining work will be checked again."
            summary += " A home folder may still be deleted." if workspace["unreadableEntries"] else ""
            if planned[0].last_error is not None and planned[0].step in ("1", "2", "3", "4", "5"):
                summary += f" The previous attempt stopped at step {planned[0].step}."
        record = self._agent_destroy_previews.issue(
            spec, snapshot, caller=caller, session=session, summary=summary,
            resource_version=agent.entity_token,
        )
        return {"ok": True, "actor": agent.uri, "agent": agent.actor,
                "operationId": record.operation_id, "expiresAt": record.expires_at_ms,
                "summary": summary, "workspace": workspace,
                "adapterBindings": snapshot["adapterBindings"],
                "modelBindingCleanup": snapshot["modelBindingCleanup"],
                "routines": [row[0] for row in snapshot["routines"]],
                "pendingMessages": pending, "irreversible": True}

    def agent_destroy(self, spec: MethodSpec, params: JsonObject, *, caller: str, session: str) -> JsonObject:
        registry = self._agent_destroy_previews
        record = registry.lookup(spec, params, caller=caller, session=session)
        if record.claimed:
            return _replay(record)
        claimed = False

        def confirm(agent: Agent) -> tuple[str, ...]:
            nonlocal claimed
            snapshot = self._destroy_snapshot(agent)
            if json.dumps(snapshot, sort_keys=True) != json.dumps(record.params, sort_keys=True):
                raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent bindings changed; preview again")
            receipt = registry.claim(spec, params, caller=caller, session=session,
                                     resource_version=agent.entity_token, expected_digest=record.params_digest)
            if receipt.completed:
                raise _Completed(receipt)
            claimed = True
            return tuple(row[1] for row in snapshot["routines"])

        try:
            current = self.agents.current(record.params["name"])
            if current is None and record.params.get("plan") is not None:
                current = (self.agents.find_destroy_plan(record.params["name"]) or (None, None))[1]
            if current is None or current.entity_token != record.resource_version:
                raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent incarnation changed; preview again")
            result = self._destroy_agent(record.params["name"], expected_entity_token=record.resource_version,
                                         before_effect=confirm)
            if not claimed or result.get("destroyed") is not True:
                raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent incarnation changed; preview again")
            registry.complete(record.operation_id, result)
            return result
        except _Completed as completed:
            return _replay(completed.record)
        except BaseException as error:
            if not claimed and isinstance(error, Exception):
                latest = registry.lookup(spec, params, caller=caller, session=session)
                if latest.claimed:
                    return _replay(latest)
            failure = _destroy_failure(spec, error)
            if claimed:
                registry.complete(record.operation_id, {"ok": False, "code": failure.code,
                                  "message": str(failure), "data": failure.data})
            if not isinstance(error, Exception):
                raise
            raise failure from error

    def _cleanup_destroyed_agent_home(self, requested: str) -> JsonObject:
        """Resume a previously revoked home internally; never a public name execute."""

        from mobe.core.app.composition import DomainCommandError

        from mobe.identity import (
            AgentMutationCompleted,
            CleanupRevokedAgentHomeCommand,
        )

        generation = self._agent_session_domains.agent.generation
        cleaned = self._agent_session_domains.call_agent(
            CleanupRevokedAgentHomeCommand(
                f"{_AGENT_OPERATION_NAMESPACE}:cleanup-home:{uuid4().hex}", requested
            ),
            AgentMutationCompleted,
        )
        if (
            cleaned.generation != generation
            or cleaned.operation != "cleanup-home"
        ):
            raise DomainCommandError(
                "STALE_AGENT_HOME_CLEANUP",
                "agent home cleanup completion fence mismatch",
            )
        if not cleaned.changed:
            self.agents.require(requested)
            raise AssertionError("require() returned for a missing agent")
        from mobe.core.app.application.model_binding.cleanup import recover_destroyed

        recover_destroyed(self)
        cleaned_actor = self.agents.actor_key(requested)
        actor = self._agent_address(cleaned_actor)
        self._log(
            "warn",
            "agents",
            "agent.destroyed",
            actor=actor,
            stopped=[],
            destroyedMessages=0,
            unboundAdapters=[],
            cleanupResumed=True,
        )
        return {
            "ok": True,
            "destroyed": False,
            "cleanupResumed": True,
            "actor": actor,
            "agent": cleaned_actor,
            "stopped": [],
            "destroyedMessages": 0,
            "unboundAdapters": [],
            "irreversible": True,
        }

    def _reserve_agent_destroy(self, actor: str) -> Any:
        from mobe.identity import (
            AgentDestroyReservationCompleted,
            ReserveAgentDestroyCommand,
        )

        return self._agent_session_domains.call_agent_settled(
            ReserveAgentDestroyCommand(
                f"{_AGENT_OPERATION_NAMESPACE}:destroy:reserve:{uuid4().hex}", actor
            ),
            AgentDestroyReservationCompleted,
        )

    def _release_agent_destroy_reservation(self, token: str) -> Any:
        from mobe.identity import (
            AgentDestroyReservationCompleted,
            ReleaseAgentDestroyReservationCommand,
        )

        return self._agent_session_domains.call_agent_settled(
            ReleaseAgentDestroyReservationCommand(
                f"{_AGENT_OPERATION_NAMESPACE}:destroy:release:{uuid4().hex}", token
            ),
            AgentDestroyReservationCompleted,
        )

    def _refuse_if_running(
        self,
        actor: str,
        *,
        harness: str,
        runtime: str,
        refuse_runtimes: tuple[str, ...] = (RUNTIME_HEADLESS, RUNTIME_INTERACTIVE),
    ) -> None:
        """Reject a start that would attach to an agent already being served.

        Deliberately not a uniqueness check -- that lives at agent creation and
        does not consult liveness. This one is purely about the present: is
        something speaking for this actor right now? A dead connector never
        objects, so a crash self-heals without operator action.

        The same harness objects too, not just a different one: ``mobe agent start``
        does not attach to a running agent, full stop. Re-running it is an
        error that names the remedy rather than a silent no-op.

        An interactive binding whose member the harness status still shows
        running is re-read once its observation is confirmed (KP-298).
        """

        existing = self._agent_liveness.live_binding(actor)
        if existing is None or existing.runtime not in refuse_runtimes:
            return
        if existing.runtime == RUNTIME_INTERACTIVE and self._confirm_running_member(actor):
            existing = self._agent_liveness.live_binding(actor)
            if existing is None or existing.runtime not in refuse_runtimes:
                return
        raise DaemonRequestError(
            AgentAlreadyRunning.code,
            str(
                AgentAlreadyRunning(
                    actor, existing, harness, name=self._agent_name_for(actor)
                )
            ),
            {
                "actor": actor,
                "existing": existing.to_json(),
                "requestedHarness": harness,
                "requestedRuntime": runtime,
            },
        )

    def _confirm_running_member(self, actor: str) -> bool:
        """Confirm the observation of ``actor``'s member when status shows it running."""

        if self._managed_worker_running(actor) is not True:
            return False
        confirm = getattr(self._harnesses, "confirm_member_observation", None)
        if not callable(confirm):
            return False
        spec = next(
            (
                spec for spec in self.desired_state.load().harnesses
                if self._canonical_harness_uri(spec.name, spec) == actor
            ),
            None,
        )
        if spec is None:
            return False
        try:
            confirm(spec.harness, spec.name, spec.member, timeout=LIFECYCLE_WAIT_MARGIN_SECONDS)
        except Exception:
            return False
        return True

    def _destroy_launch_specs(self, agent: Agent) -> tuple[HarnessLaunchSpec, ...]:
        owning = (agent.actor, agent.owner)
        specs = {(spec.harness, spec.member or spec.name): spec
                 for spec in self.desired_state.load().harnesses_to_stop()
                 if (spec.name, spec.pinned_owner or self.owner) == owning}
        if (harness := getattr(self._harnesses, "actor", None)) is not None:
            for row in harness.read_harnesses():
                if row.name != agent.actor:
                    continue
                if (launch := harness.projection.read_launch_spec(row.harness_id)) is None:
                    raise DaemonRequestError(ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, "Agent launch identity is unknown")
                if (launch.name, launch.pinned_owner or self.owner) == owning:
                    specs.setdefault((launch.harness, launch.member or launch.name), launch)
        return tuple(specs.values())

    def _stop_agent_runtime(
        self,
        actor: str,
        *,
        keep: tuple[str, str] | None,
        deleting: bool = False,
    ) -> list[str]:
        """Retire all owned launches on destroy, or just the displaced runtime on takeover."""

        destroying = self.agents.require(actor) if keep is None else None
        specs = self._destroy_launch_specs(destroying) if deleting else self.desired_state.load().harnesses_to_stop()
        harness = getattr(self._harnesses, "actor", None) if deleting else None
        stopped: list[str] = []
        for spec in specs:
            if destroying is not None:
                if (spec.name, spec.pinned_owner or self.owner) != (destroying.actor, destroying.owner):
                    continue
            elif (
                self._canonical_harness_uri(spec.name, spec) != actor
                or keep == (spec.harness, RUNTIME_HEADLESS)
            ):
                continue
            member = spec.member or spec.name
            if deleting and not spec.headless and spec.harness in {"claude", "pi", "codex"}:
                status = harness.read_harness(f"{spec.harness}:{member}") if harness is not None else None
                if status is None or not status.running:
                    from mobe.core.app.terminals.members import member_supervisor
                    from mobe.core.app.terminals.supervisor.pair import observe_pair
                    from mobe.core.runtime.ports import MemberTerminalKey
                    supervisor, key = member_supervisor(self), MemberTerminalKey(destroying.agent_id, member, "tui")
                    pair = observe_pair(supervisor, key)
                    if pair.action == "defer" and not supervisor.core_absent():
                        try:
                            supervisor.ensure_running()
                        except Exception as error:
                            raise _DestroyRefusal(getattr(error, "code", ipc_errors.DAEMON_ERROR), _TERMINAL) from error
                        if (pair := observe_pair(supervisor, key)).action == "defer":
                            raise _DestroyRefusal(ipc_errors.DAEMON_ERROR, _TERMINAL)
                    for role in filter(None, (pair.tui, pair.server)):
                        supervisor.stop_member_terminal(role)
                else:
                    from mobe.core.app.terminals.members import revive_terminal_service
                    revive_terminal_service(self, spec, _DestroyRefusal, _TERMINAL, _UNLISTED, _UNSURE)
            target = self._lifecycle_spec(spec)
            if destroying is not None and (deleting or target.actor != actor):
                target = replace(target, expected_entity_token=destroying.entity_token)
            operation = LifecycleOperation.deactivate(f"{'agent-destroy-runtime' if deleting else 'agent-stop-runtime'}:{uuid4().hex}", target)
            try:
                self._run_lifecycle_operation(operation)
            except DaemonRequestError as error:
                stop_failed = error.code in (ipc_errors.HARNESS_IO_FAILED, ipc_errors.LIFECYCLE_OPERATION_TIMEOUT)
                raise _DestroyRefusal(error.code, _UNCONFIRMED, error.data) if deleting and stop_failed else error
            if deleting and harness is not None and harness.read_harness(f"{spec.harness}:{member}") is not None:
                raise self._launch_refusal(harness, destroying.actor)
            stopped.append(f"{spec.harness}:{spec.name}")
        if harness is not None and harness.has_inflight_start(destroying.actor):
            raise self._launch_refusal(harness, destroying.actor)
        if harness is not None:
            keys = {row.resource_key.removeprefix("harness:") for row in self.desired_state.load().lifecycle_resources
                    if row.domain == "harness" and row.payload.get("name") == destroying.actor}
            if (left := harness.left_running(destroying.actor, keys)) is not None:
                raise _DestroyRefusal(ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, _LEFT.format(left[0]) if left[1] else _LEFT_UNKNOWN)
        return stopped

    @staticmethod
    def _launch_refusal(harness: Any, actor: str) -> DaemonRequestError:
        late = harness is not None and harness.has_unstopped_process(actor)
        return _DestroyRefusal(ipc_errors.LIFECYCLE_OPERATION_UNSETTLED, _UNCONFIRMED if late else _STARTING)

    def _settle_destroy_launches(self, agent: Agent) -> None:
        cells, harness = getattr(self, "_cell_reconcile_effects", None), getattr(self._harnesses, "actor", None)
        if cells is not None and cells.launching_agent(agent.agent_id) or harness is not None and harness.has_inflight_start(agent.actor):
            raise self._launch_refusal(harness, agent.actor)
        journal = self._state_persistence.settled_journal
        for operation_id in journal.pending():
            operation = journal.load(operation_id)
            if any(target is not None and target.agent_name == agent.actor
                   and (target.harness.pinned_owner or self.owner) == agent.owner
                   for target in (operation.source, operation.target)):
                self._run_lifecycle_operation(operation)

    def agent_adapter_bindings(self, agent: Agent) -> tuple[str, ...]:
        return agent_adapter_bindings(self, agent)

    def _destroy_agent(
        self,
        name: str,
        *,
        expected_entity_token: str | None = None,
        require_unpinned: bool = False,
        require_offline: bool = False,
        before_effect: Callable[[Agent], tuple[str, ...] | None] | None = None,
        recovering: bool = False,
    ) -> JsonObject:
        """Confirm and execute under one executor reservation; only the plan is durable."""

        planned = self.agents.find_destroy_plan(name)
        if recovering and planned is None or planned is not None and (require_unpinned or require_offline):
            return {"ok": True, "destroyed": False, "reason": "agent-deleting"}
        agent = self.agents.require(name) if planned is None else planned[1]
        if expected_entity_token is not None and agent.entity_token != expected_entity_token:
            return {"ok": True, "destroyed": False, "reason": "agent-incarnation-mismatch"}
        if agent.is_main:
            raise DaemonRequestError(
                ipc_errors.MAIN_AGENT_UNDELETABLE,
                "the main Agent cannot be deleted; reset it instead",
            )
        actor = agent.uri
        from mobe.core.app.application.model_binding.cleanup import mark_destroy, purge_deleted

        token = self._reserve_agent_destroy(agent.actor).reservation_token
        plan, stopped, removed_routines, unbound, destroyed_messages = None, [], [], [], 0
        try:
            planned = self.agents.find_destroy_plan(agent.actor)
            if (recovering and (planned is None or planned[0].last_error is not None)
                or planned is not None and (require_unpinned or require_offline)):
                return {"ok": True, "destroyed": False, "reason": "agent-deleting"}
            current = self.agents.require(agent.actor) if planned is None else planned[1]
            reason = None
            if current.entity_token != agent.entity_token:
                reason = "agent-incarnation-mismatch"
            elif require_unpinned and (
                bindings := agent_adapter_bindings_or_unknown(self, current)
            ) != ():
                reason = (
                    "adapter-bindings-unknown" if bindings is None else "adapter-bound"
                )
            elif require_offline:
                from mobe.core.domain.pac.actors.coordinator import worker_in_use
                from mobe.core.domain.pac.actors.daemon  import DaemonActorRuntime
                observation = DaemonActorRuntime(self).observe(current.actor)
                if worker_in_use(observation):
                    reason = "worker-in-use"
                elif observation.present:
                    reason = "online"
            if reason is not None:
                return {"ok": True, "destroyed": False, "reason": reason}
            ids = before_effect(current) if before_effect is not None else None
            if planned is None:
                if ids is None:
                    ids = tuple(row["registrationId"] for row in self._destroy_routines(current))
                proposal = DestroyPlan(agent.agent_id, agent.entity_token, agent.actor, ids, "1", None)
                self._call_session_route(
                    SessionRouteKind.RETIRE, actor=actor, session_ref=None,
                    retirement=SessionRefRetirement(lambda refs: self.agents.save_destroy_plan(proposal, refs, reservation_token=token)),
                )
            plan = proposal if planned is None else planned[0]
            last_error = "Automatic continuation interrupted" if recovering else plan.last_error
            live = (record := self.agents.current(agent.actor)) is not None and record.entity_token == plan.entity_token
            attempt = f"plan:{agent.agent_id}"
            self.agents.record_destroy_step(plan, step="1", last_error=last_error)
            plan = replace(plan, step="1", last_error=last_error)
            workspace = self._destroy_preview_workspace(agent.actor, live=live)
            if live:
                mark_destroy(self, current, attempt)
                self._settle_destroy_launches(agent)
                stopped = self._stop_agent_runtime(actor, keep=None, deleting=True)
                self._drop_persona_route(actor)
                self._release_agent_binding(actor)
            for step in ("2", "3", "4", "5"):
                self.agents.record_destroy_step(plan, step=step, last_error=last_error)
                plan = replace(plan, step=step, last_error=last_error)
                if step == "2" and live:
                    removed_routines = self._remove_agent_routines(agent, plan, self._destroy_routines(agent))
                elif step == "3" and live:
                    destroyed_messages = self._destroy_agent_messages(agent)
                elif step == "4":
                    unbound = sorted(self.agent_adapter_bindings(current)) if live else []
                    result = self.agents.settle_destroy(
                        f"agent-destroy:{uuid4().hex}", plan.name,
                        expected_entity_token=plan.entity_token, reservation_token=token,
                    )
                    if result.disposition == "stale-incarnation":
                        raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent incarnation changed")
                    if result.disposition == "leftover":
                        self._log("warn", "agents", "agent.destroy.home_leftover", actor=actor)
                    workspace["deleted"] = result.disposition != "leftover"
                    if not workspace["exists"] and workspace["deleted"]:
                        workspace["absent"] = True
                elif step == "5":
                    purge_deleted(self, agent.agent_id, agent.entity_token, attempt)
                    self.agents.remove_destroy_plan(plan)
        except BaseException as error:
            if plan is not None:
                self._log("error", "agents", "agent.destroy.paused", actor=actor, step=plan.step, detail=str(error.__cause__ or error.__context__ or error))
                if not self.stop_event.is_set():
                    try:
                        self.agents.record_destroy_step(plan, step=plan.step, last_error=f"Deletion stopped at step {plan.step}")
                    except Exception as record_error:
                        self._log("error", "agents", "agent.destroy.record_failed", actor=actor, step=plan.step, detail=str(record_error))
            raise
        finally:
            self._release_agent_destroy_reservation(token)
        self._log(
            "warn",
            "agents",
            "agent.destroyed",
            actor=actor,
            stopped=stopped,
            destroyedMessages=destroyed_messages,
            unboundAdapters=unbound,
            removedRoutines=removed_routines,
        )
        return {
            "ok": True,
            "destroyed": True,
            "actor": actor,
            "agent": agent.actor,
            "stopped": stopped,
            "destroyedMessages": destroyed_messages,
            "unboundAdapters": unbound,
            "removedRoutines": removed_routines,
            "irreversible": True,
            "workspace": workspace,
        }

    def _resume_agent_destroy_plans(self, plans: tuple[DestroyPlan, ...]) -> None:
        for plan in plans:
            if self.stop_event.is_set():
                return
            try:
                self._destroy_agent(plan.name, expected_entity_token=plan.entity_token, recovering=True)
            except Exception as error:
                self._log("warn", "agents", "agent.destroy.resume_failed", actor=plan.name, detail=str(error))

    def _read_workspace_summary_for_destroy(self, name: str) -> Any | None:
        """Inventory a readable workspace; settlement classifies ownership mismatches."""

        try:
            return self._agent_session_domains.agent.read_workspace_summary(name)
        except AgentHomeError as error:
            home = Path(self.mobe_home) / "agents" / name
            if error.category not in {"unsafe-path", "wrong-owner", "unsafe-mode", "receipt-mismatch"} and not self._home_is_absent(error, home):
                raise
            self._log(
                "warn",
                "agents",
                "agent.destroy.workspace_unavailable",
                actor=name,
                phase=error.phase,
                category=error.category,
            )
            return None

    @staticmethod
    def _home_is_absent(error: AgentHomeError, home: Path) -> bool:
        """True only when the fence failure *is* the home being gone."""

        if error.category == "not-provisioned" and error.phase == "read-registry":
            return True
        if error.category != "io":
            # unsafe-path / wrong-owner / unsafe-mode / receipt-mismatch keep
            # refusing: those are live homes this process must not touch.
            return False
        if error.phase not in {
            "validate-home-root",
            "validate-agents-root",
            "validate-agent-root",
        }:
            return False
        # ``safe_directory`` reports every ``lstat`` failure as "io", so the
        # absence has to be confirmed here: only an explicit ENOENT means the
        # home is gone.  EACCES or ENOTDIR still raise -- answering False hands
        # the caller back its classified fence failure, so an unreadable path
        # can never be read as "the home is absent".
        try:
            os.lstat(home)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False


    def _destroy_routines(self, agent: Agent) -> list[dict[str, object]]:
        try:
            rows = self.routines_bound_to_agent(agent)
            if self._routine_service is None or any(not isinstance(row.get("registrationId"), str) or not row["registrationId"] for row in rows):
                raise ValueError("routine service or registration absent")
        except Exception as error:
            self._log("warn", "agents", "agent.destroy.routine_unavailable", actor=agent.uri, detail=str(error))
            raise DaemonRequestError(ipc_errors.ROUTINE_UNAVAILABLE, "Cannot verify bound routines") from error
        return rows

    def _remove_agent_routines(self, agent: Agent, plan: DestroyPlan, routines: list[dict[str, object]]) -> list[str]:
        routines = [row for row in routines if row["registrationId"] in plan.registration_ids]
        if not routines:
            return []
        coordinator = self._routine_coordinator
        if coordinator is None:
            raise DaemonRequestError(ipc_errors.ROUTINE_UNAVAILABLE, "routine coordinator is not running")
        removed: list[str] = []
        for routine in routines:
            name, registration = str(routine["name"]), str(routine["registrationId"])
            operation_id = f"agent-routine-remove:{agent.entity_token}:{registration}:0"
            try:
                result = coordinator.wait(operation_id, timeout=0.0)
            except RoutinePortError as previous:
                if not isinstance(previous, RoutinePortTimeout):
                    operation_id = f"{operation_id}:{uuid4().hex}"
                try:
                    admission = coordinator.begin_remove(operation_id=operation_id, name=name,
                                                         enforce_last=False, expected_registration_id=registration)
                    if admission is not PortAdmission.ACCEPTED:
                        raise DaemonRequestError(ipc_errors.ROUTINE_UNAVAILABLE, "routine removal not admitted") from None
                    result = coordinator.wait(operation_id, timeout=70.0)
                except RoutinePortError as error:
                    if error.code != "ROUTINE_COORDINATOR_CONFLICT" or any(
                        row["registrationId"] == registration for row in self._destroy_routines(agent)
                    ):
                        raise
                    continue
            if result.get("removed") is True:
                removed.append(name)
        return removed

    def agent_pending_recipient_addresses(self, agent: Agent) -> tuple[str, ...]:
        names = (agent.actor, agent.display, agent.agent_id)
        spellings = [agent.uri, *names, *(canonical_agent_uri(agent.owner, agent.machine, name) for name in names)]
        for recipient in self._pending_recipient_stats():
            address = parse_agent_uri(recipient)
            if address is not None and address[:2] != (agent.owner, agent.machine):
                continue
            member = member_actor_parts(recipient if address is None else address[2])
            if member is not None and member[0] in names:
                spellings.append(recipient)
        return tuple(dict.fromkeys(spellings))

    def _destroy_agent_messages(self, agent: Agent) -> int:
        """Discard this agent's undelivered messages through the inbox's own API.

        Both spellings are drained, and that is not belt-and-braces. A send
        addressed to the canonical URI stores the URI verbatim
        (``normalize_agent_recipient`` only strips the two-segment display
        form), but ``_resolve_agent_alias`` leaves an *unresolvable* bare name
        untouched -- so a message sent to ``foo`` while nothing was running
        under that name is stored under ``foo``, not under its URI. Draining
        only one spelling would report success while leaving the other queue
        addressed to an agent that no longer exists.

        Only the reachable half of A6: the delivery line owns message storage
        and is being rewritten in parallel, so this deliberately does not reach
        into its schema. Draining pending messages leaves nothing routable to a
        name that no longer exists; row-level erasure of consumed history needs
        a purge entry point on the inbox service that does not exist yet.

        Rows queued before the id-form flip under its actor-name URI are
        drained too: no agent reads that key any more, and an agent created
        later with the same name must not find them. Named launch addresses
        use that same reusable name, including members no longer configured.
        """

        if self._inbox is None:
            return 0
        discarded = 0
        for spelling in self.agent_pending_recipient_addresses(agent):
            for message in self._inbox.pending_messages(spelling):
                if self._inbox.ack(spelling, message.message_id).acknowledged:
                    discarded += 1
        self._inbox.discard_retries(owner=agent.owner, machine=agent.machine, name=agent.actor,
                                    display=agent.display, agent_id=agent.agent_id)
        return discarded
