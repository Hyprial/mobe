"""AgentSessionDomains: the agent actor domain facade composed at daemon startup.

The SessionActor and its correlated event stream are deleted (S9 layer F,
2026-12-09); the class keeps its name so composition and tests stay stable.
Layer F3 also deleted the import of Agent records from pre-Agent interactive
sessions: the interactive_sessions table is gone and S9 adds no migration.
"""

from __future__ import annotations

from __future__ import annotations
from __future__ import annotations
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from mobe.kernel import DomainEffectClaim, LifecycleMutationCompleted
from mobe.identity import (
    AgentActor,
    AgentRegistry,
)
from mobe.identity import (
    AgentEvent,
    AgentMutationCompleted,
    AgentLifecycleReceiptCompleted,
    RetireAgentLifecycleReceiptCommand,
    ConfirmAgentLifecycleReceiptCommand,
)
from mobe.kernel import PortAdmission, PortCommandRejected
from mobe.core.runtime.ports import AgentDirectoryNotice, ignore_agent_directory_notice
from mobe.core.runtime.agent.desired_state  import DesiredStateStore
from mobe.core.edge.adapters.harness.agy import prepare_agy_runtime_context
from mobe.core.edge.adapters.harness.claude.runtime import prepare_claude_runtime_context
from mobe.core.edge.adapters.harness.codex.native_env import prepare_codex_runtime_context

from .actors import ActorHostRegistry
from .events import (
    CorrelatedDomainEvents,
    DomainCommandError,
    _AGENT_RECEIPT_NAMESPACE,
    _EventT,
)
from .cell_observation import CellObservationView
from mobe.core.domain.cells.observability.policy import RunPolicies
from .views import (
    AgentDirectoryFacade,
    AgentLivenessProjectionFacade,
)


def _is_agent_mutation(event: object) -> bool:
    if isinstance(event, LifecycleMutationCompleted):
        return isinstance(event.payload, AgentMutationCompleted)
    return isinstance(event, AgentMutationCompleted)


def _directory_actor(event: object) -> tuple[bool, str | None]:
    """Whether an agent event can change an ``agent.list`` row, and which agent (#1543).

    Reported before the event is published: publishing wakes the caller, and a
    write must have reported by the time it returns (an ``agent.reset`` batch closes
    right after its last write)."""

    payload = event.payload if isinstance(event, LifecycleMutationCompleted) else event
    if type(payload).__name__ == "AgentDestroySettled":
        return True, getattr(payload, "actor", None)
    actors = _mutated_actors(event)
    return _mutation_changed(event), actors[0] if len(actors) == 1 else None


def _mutated_actors(event: object) -> tuple[str, ...]:
    """Every agent an event affects; the directory notice and the cell registrar share it."""

    payload = event.payload if isinstance(event, LifecycleMutationCompleted) else event
    affected = getattr(payload, "affected", ())
    actor = getattr(getattr(payload, "agent", None), "actor", None)
    return affected or ((actor,) if isinstance(actor, str) and actor else ())


def _mutation_changed(event: object) -> bool:
    payload = event.payload if isinstance(event, LifecycleMutationCompleted) else event
    return getattr(payload, "changed", False) is True


class AgentSessionDomains:
    """Own the private Agent registry and the Agent actor fan-out."""

    def __init__(
        self,
        *,
        database: Path,
        desired_state: DesiredStateStore,
        owner: str,
        node_id: str,
        mobe_home: Path,
        worker_running: Callable[..., bool | None],
        clock: Callable[[], float],
        agent_runtime_notice_reporter: Callable[[object], None] | None = None,
        actor_hosts: ActorHostRegistry | None = None,
    ) -> None:
        cell_policies = RunPolicies.load(mobe_home)
        registry = AgentRegistry(
            database,
            owner=owner,
            machine=node_id,
            mobe_home=mobe_home,
        )
        self.imported_legacy = tuple(registry.imported_legacy)
        self._registry = registry
        self._domains_closed = False
        self._directory_version: object = None
        self._close_lock = threading.Lock()
        self.actor_hosts = (
            ActorHostRegistry() if actor_hosts is None else actor_hosts
        )
        self._agent_events = CorrelatedDomainEvents()
        self._mutation_listeners: tuple[Callable[[tuple[str, ...], bool], None], ...] = ()
        self._listeners_lock = threading.Lock()
        self.directory_notice: AgentDirectoryNotice = ignore_agent_directory_notice

        def agent_event(event: AgentEvent) -> None:
            if not isinstance(event, PortCommandRejected):
                self._report_directory(event)
            self._agent_events.publish(event)
            if _is_agent_mutation(event):
                self._notify_mutation(_mutated_actors(event), _mutation_changed(event))

        self.agent = AgentActor(
            registry,
            actor_host=self.actor_hosts.host_for("agent-session"),
            event_sink=agent_event,
            desired_state=desired_state,
            worker_running=worker_running,
            clock=clock,
            home_runtime_preparers={
                "claude": prepare_claude_runtime_context,
                "codex": prepare_codex_runtime_context,
                "agy": prepare_agy_runtime_context,
            },
            home_notice_reporter=agent_runtime_notice_reporter,
        )
        self.cells = CellObservationView(self.agent, node_id, policies=cell_policies)
        self.agents = AgentDirectoryFacade(self)
        self.liveness = AgentLivenessProjectionFacade(self)

    def _report_directory(self, event: AgentEvent) -> None:
        """In the agent actor's turn; only a rejection, which changed nothing, is published off it."""

        changes, actor = _directory_actor(event)
        version = getattr(getattr(event, "payload", event), "version", None)
        if changes or version != self._directory_version:
            self._directory_version = version
            self.directory_notice(actor)
        agents = getattr(self, "agent", None)
        for revived in () if agents is None else agents.take_revived():
            self.directory_notice(revived)

    def on_agent_mutation(
        self, listener: Callable[[tuple[str, ...], bool], None]
    ) -> Callable[[], None]:
        """Call *listener* after each completed agent mutation; returns the unregister.

        The listener runs on the agent actor thread after the projection
        moved and receives the actors the event affects and whether it changed
        anything.  Unchanged events are delivered too: each subscriber decides
        what to ignore (#1665).  A changed event that names no agent is a
        defect.  The listener must be quick: its cost is paid by every agent command queued behind the
        mutation (KP-235).  It is fenced: a raising listener never reaches
        the actor.
        """

        with self._listeners_lock:
            self._mutation_listeners = (*self._mutation_listeners, listener)

        def unregister() -> None:
            with self._listeners_lock:
                self._mutation_listeners = tuple(
                    item for item in self._mutation_listeners if item is not listener
                )

        return unregister

    def _notify_mutation(self, actors: tuple[str, ...], changed: bool) -> None:
        for listener in self._mutation_listeners:
            try:
                listener(actors, changed)
            except Exception:  # noqa: BLE001 - a listener never breaks the agent actor
                pass

    def call_agent(
        self,
        command: object,
        expected: type[_EventT],
        *,
        timeout: float = 5.0,
    ) -> _EventT:
        admission = self.agent.submit(command)  # type: ignore[arg-type]
        if admission is not PortAdmission.ACCEPTED:
            raise DomainCommandError(
                f"PORT_{admission.value.upper()}",
                f"agent command admission is {admission.value}",
            )
        return self._agent_events.wait(
            str(getattr(command, "correlation_id")), expected, timeout=timeout
        )

    def call_agent_settled(
        self,
        command: object,
        expected: type[_EventT],
        **given_up: object,
    ) -> _EventT:
        """Submit once and join that exact Agent completion until settlement."""

        correlation_id = str(getattr(command, "correlation_id"))
        self._agent_events.reserve_settlement(correlation_id)
        try:
            admission = self.agent.submit(command)  # type: ignore[arg-type]
        except BaseException:
            self._agent_events.cancel_settlement(correlation_id)
            raise
        if admission is not PortAdmission.ACCEPTED:
            self._agent_events.cancel_settlement(correlation_id)
            raise DomainCommandError(
                f"PORT_{admission.value.upper()}",
                f"agent command admission is {admission.value}",
            )
        return self._agent_events.wait_settled(
            correlation_id, expected, **given_up
        )

    def wait_agent_lifecycle(
        self, correlation_id: str, expected: type[_EventT]
    ) -> _EventT:
        return self._agent_events.wait(correlation_id, expected, timeout=5.0)

    def retire_agent_lifecycle_receipt(
        self, attempt_token: str, resource_token: str
    ) -> bool:
        generation = self.agent.generation
        event = self.call_agent(
            RetireAgentLifecycleReceiptCommand(
                f"{_AGENT_RECEIPT_NAMESPACE}:retire:{uuid.uuid4().hex}",
                attempt_token, resource_token,
            ),
            AgentLifecycleReceiptCompleted,
        )
        self._check_agent_receipt(
            event, generation, attempt_token, resource_token, "retire"
        )
        return event.matched

    def expire_lifecycle_receipts(self) -> int:
        """U0c startup sweep passthrough (see AgentRegistry)."""

        return self._registry.expire_lifecycle_receipts()

    def lifecycle_effect_claims(self) -> list["DomainEffectClaim"]:
        """U0c backfill claims passthrough (see AgentRegistry)."""

        return self._registry.lifecycle_effect_claims()

    def confirm_agent_lifecycle_receipt(
        self, attempt_token: str, resource_token: str
    ) -> None:
        generation = self.agent.generation
        event = self.call_agent(
            ConfirmAgentLifecycleReceiptCommand(
                f"{_AGENT_RECEIPT_NAMESPACE}:confirm:{uuid.uuid4().hex}",
                attempt_token, resource_token,
            ),
            AgentLifecycleReceiptCompleted,
        )
        self._check_agent_receipt(
            event, generation, attempt_token, resource_token, "confirm"
        )

    @staticmethod
    def _check_agent_receipt(
        event: AgentLifecycleReceiptCompleted,
        generation: int,
        attempt_token: str,
        resource_token: str,
        operation: str,
    ) -> None:
        if (
            event.generation != generation
            or event.attempt_token != attempt_token
            or event.resource_token != resource_token
            or event.operation != operation
        ):
            raise DomainCommandError(
                "STALE_AGENT_RECEIPT", "agent receipt completion fence mismatch"
            )

    def close(
        self, timeout: float = 5.0, *, shutdown_hosts: bool = True
    ) -> bool:
        with self._close_lock:
            if self._domains_closed:
                return self.actor_hosts.shutdown(timeout) if shutdown_hosts else True
            self.cells.close()
            agent = self.agent.drain(timeout)
            if not agent.complete:
                return False
            hosts_stopped = (
                self.actor_hosts.shutdown(timeout) if shutdown_hosts else True
            )
            self._agent_events.close()
            self._registry.close()
            self._domains_closed = True
            return hosts_stopped
