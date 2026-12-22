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

import hashlib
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
)
from mobe.kernel import (
    LIFECYCLE_WAIT_MARGIN_SECONDS,
    DaemonRequestError,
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


def _destroy_failure(spec: MethodSpec, error: BaseException) -> DaemonRequestError:
    code = AgentError.code if isinstance(error, AgentHomeError) else getattr(error, "code", ipc_errors.DAEMON_ERROR)
    if code not in tuple(declared.code for declared in spec.errors):
        code = ipc_errors.DAEMON_ERROR
    data = getattr(error, "data", None) if code == MODEL_CONFIGURATION_INCOMPLETE else None
    return DaemonRequestError(code, "Agent deletion did not complete; inspect the Agent before a new preview", data=data)


class _AgentDestroyMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _destroy_snapshot(self, agent: Agent) -> JsonObject:
        receipt = self._agent_registry.home_receipt(agent.actor, require_ready=False, validate_mirror=False)
        routines = self.routines_bound_to_agent(agent)
        counts, digest = self._model_binding_cleanup_summary(agent)
        return {
            "name": agent.actor,
            "homeToken": receipt.resource_token if receipt is not None else None,
            "adapterBindings": sorted(self.agent_adapter_bindings(agent)),
            "routines": sorted((str(row.get("name", "")), str(row.get("registrationId", ""))) for row in routines),
            "modelBindingCleanup": counts,
            "modelBindingDigest": digest,
        }

    def _destroy_preview_workspace(self, actor: str) -> JsonObject:
        workspace = self._read_workspace_summary_for_destroy(actor)
        if workspace is not None:
            return workspace.to_json()
        return {"path": str(Path(self.mobe_home) / "agents" / actor), "exists": False,
                "files": 0, "bytes": 0, "unreadableEntries": 0}

    def agent_destroy_preview(self, spec: MethodSpec, name: str, *, caller: str, session: str) -> JsonObject:
        agent = self.agents.require(name)
        snapshot = self._destroy_snapshot(agent)
        workspace = self._destroy_preview_workspace(agent.actor)
        pending = sum(
            len(self._inbox.pending_messages(key))
            for key in self.agent_pending_recipient_addresses(agent)
        )
        summary = (
            "Stop this Agent, remove its home, bindings and routines, and discard its pending messages. "
            "This cannot be undone."
        )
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

        def confirm(agent: Agent) -> None:
            nonlocal claimed
            snapshot = self._destroy_snapshot(agent)
            if json.dumps(snapshot, sort_keys=True) != json.dumps(record.params, sort_keys=True):
                raise DaemonRequestError(ipc_errors.PREVIEW_STALE, "Agent bindings changed; preview again")
            receipt = registry.claim(spec, params, caller=caller, session=session,
                                     resource_version=agent.entity_token, expected_digest=record.params_digest)
            if receipt.completed:
                raise _Completed(receipt)
            claimed = True

        try:
            current = self.agents.current(record.params["name"])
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

    def _stop_agent_runtime(
        self,
        actor: str,
        *,
        keep: tuple[str, str] | None,
    ) -> list[str]:
        """Retire all owned launches on destroy, or just the displaced runtime on takeover."""

        state = self.desired_state.load()
        destroying = self.agents.require(actor) if keep is None else None
        stopped: list[str] = []
        for spec in state.harnesses_to_stop():
            if destroying is not None:
                if (spec.name, spec.pinned_owner or self.owner) != (destroying.actor, destroying.owner):
                    continue
            elif (
                self._canonical_harness_uri(spec.name, spec) != actor
                or keep == (spec.harness, RUNTIME_HEADLESS)
            ):
                continue
            target = self._lifecycle_spec(spec)
            if destroying is not None and target.actor != actor:
                target = replace(target, expected_entity_token=destroying.entity_token)
            self._run_lifecycle_operation(
                LifecycleOperation.deactivate(f"agent-stop-runtime:{uuid4().hex}", target)
            )
            stopped.append(f"{spec.harness}:{spec.name}")
        return stopped

    def agent_adapter_bindings(self, agent: Agent) -> tuple[str, ...]:
        return agent_adapter_bindings(self, agent)

    def _destroy_agent(
        self,
        name: str,
        *,
        expected_entity_token: str | None = None,
        require_unpinned: bool = False,
        require_offline: bool = False,
        before_effect: Callable[[Agent], None] | None = None,
    ) -> JsonObject:
        """Delete an agent outright: record, connectors, routes and messages.

        Irreversible by decision A6 -- no tombstone, no revival path. The cost
        is recorded rather than hidden: messages already addressed to this
        agent lose a resolvable recipient.

        A GC selection is rechecked after the reservation: a same-name
        successor incarnation answers ``agent-incarnation-mismatch``; an
        incarnation destroyed meanwhile raises ``AGENT_NOT_FOUND``, and the
        failure path releases the reservation (integrator decision D15).
        """

        agent = self.agents.require(name)
        if expected_entity_token is not None and agent.entity_token != expected_entity_token:
            return {"ok": True, "destroyed": False, "reason": "agent-incarnation-mismatch"}
        if agent.is_main:
            raise DaemonRequestError(
                ipc_errors.MAIN_AGENT_UNDELETABLE,
                "the main Agent cannot be deleted; reset it instead",
            )
        actor = agent.uri
        reservation = self._call_session_route(
            SessionRouteKind.RETIRE,
            actor=actor,
            session_ref=None,
            retirement=SessionRefRetirement(
                entity_token=agent.entity_token,
                session_refs=(),
                reason="agent-destroyed",
            ),
        )
        from mobe.core.app.application.model_binding.cleanup import (
            mark_destroy, purge_deleted, rollback_destroy,
        )

        model_marker = None
        try:
            # A GC scan is only an observation. Recheck its exact incarnation and
            # eligibility after reserving the existing launch/destroy boundary,
            # before stopping a runtime or removing any routes/messages/home.
            current = self.agents.require(agent.actor)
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
                self.agents.rollback_retired_session_refs(
                    reservation.reservation_token
                )
                self._release_agent_destroy_reservation(reservation.reservation_token)
                return {"ok": True, "destroyed": False, "reason": reason}
            model_marker = mark_destroy(self, current, reservation.reservation_token)
            if before_effect is not None:
                before_effect(current)
            workspace = self._read_workspace_summary_for_destroy(name)
            stopped = self._stop_agent_runtime(actor, keep=None)
            self._drop_persona_route(actor)
            self._release_agent_binding(actor)
            removed_routines = self._remove_agent_routines(agent)
            destroyed_messages = self._destroy_agent_messages(agent)
            unbound = sorted(self.agent_adapter_bindings(current))
            removed = self.agents.destroy(
                name, expected_entity_token=agent.entity_token
            )
            purge_deleted(self, agent.agent_id, agent.entity_token,
                          reservation.reservation_token)
        except BaseException:
            if model_marker is not None:
                rollback_destroy(self, agent, reservation.reservation_token)
            if self.agents.get(name) is not None:
                try:
                    rolled_back = self.agents.rollback_retired_session_refs(
                        reservation.reservation_token
                    )
                    self._log(
                        "warn",
                        "agents",
                        "agent.session_retirement.rolled_back",
                        actor=actor,
                        changed=rolled_back,
                    )
                except Exception as error:  # noqa: BLE001 - retain original failure
                    self._log(
                        "error",
                        "agents",
                        "agent.session_retirement.rollback_failed",
                        actor=actor,
                        errorType=type(error).__name__,
                        detail=str(error),
                    )
            try:
                self._release_agent_destroy_reservation(
                    reservation.reservation_token
                )
            except Exception as error:  # noqa: BLE001 - retain original failure
                self._log(
                    "error",
                    "agents",
                    "agent.destroy_reservation.release_failed",
                    actor=actor,
                    errorType=type(error).__name__,
                    detail=str(error),
                )
            raise
        if workspace is None:
            workspace_payload: JsonObject = {
                "path": str(Path(self.mobe_home) / "agents" / name),
                "exists": False,
                "files": 0,
                "bytes": 0,
                "unreadableEntries": 0,
                "deleted": True,
                "absent": True,
            }
        else:
            workspace_payload = {
                **workspace.to_json(),
                "deleted": workspace.exists and not Path(workspace.path).exists(),
            }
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
            "destroyed": removed,
            "actor": actor,
            "agent": name,
            "stopped": stopped,
            "destroyedMessages": destroyed_messages,
            "unboundAdapters": unbound,
            "removedRoutines": removed_routines,
            "irreversible": True,
            "workspace": workspace_payload,
        }

    def _read_workspace_summary_for_destroy(self, name: str) -> Any | None:
        """Inventory the workspace when the home still exists.

        Only the two "there is no home to inventory" shapes are tolerated, and
        only for this read: no home was ever provisioned, or the home root is
        gone.  Every other fence failure (symlink, wrong owner, wrong mode,
        receipt mismatch) still refuses, and the deletion, route release and
        message drain below still run under the destroy reservation.
        """

        try:
            return self._agent_session_domains.agent.read_workspace_summary(name)
        except AgentHomeError as error:
            home = Path(self.mobe_home) / "agents" / name
            if not self._home_is_absent(error, home):
                raise
            self._log(
                "warn",
                "agents",
                "agent.destroy.workspace_absent",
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


    def _remove_agent_routines(self, agent: Agent) -> list[str]:
        routines = self.routines_bound_to_agent(agent)
        if not routines:
            return []
        coordinator = self._routine_coordinator
        if coordinator is None:
            raise DaemonRequestError(
                ipc_errors.ROUTINE_UNAVAILABLE,
                "routine coordinator is not running",
            )
        removed: list[str] = []
        for routine in routines:
            name = str(routine["name"])
            operation_id = (
                f"agent-routine-remove:{agent.entity_token}:"
                f"{hashlib.sha256(name.encode()).hexdigest()[:16]}"
            )
            admission = coordinator.begin_remove(
                operation_id=operation_id,
                name=name,
                enforce_last=False,
            )
            if admission is not PortAdmission.ACCEPTED:
                raise DaemonRequestError(
                    ipc_errors.ROUTINE_UNAVAILABLE,
                    f"routine removal admission {admission.value}",
                )
            coordinator.wait(operation_id, timeout=70.0)
            removed.append(name)
        return removed

    def agent_pending_recipient_addresses(self, agent: Agent) -> tuple[str, ...]:
        spellings = [
            agent.uri,
            canonical_agent_uri(agent.owner, agent.machine, agent.actor),
            agent.actor,
        ]
        for recipient in self._pending_recipient_stats():
            address = parse_agent_uri(recipient)
            if address is None or address[:2] != (agent.owner, agent.machine):
                continue
            member = member_actor_parts(address[2])
            if member is not None and member[0] == agent.actor:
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
        return discarded
