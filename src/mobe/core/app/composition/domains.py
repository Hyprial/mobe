"""AgentSessionDomains: the agent actor domain facade composed at daemon startup.

The SessionActor and its correlated event stream are deleted (S9 layer F,
2026-12-09); the class keeps its name so composition and tests stay stable.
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
from mobe.kernel import PortAdmission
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


def _import_legacy_session_agents(
    registry: AgentRegistry, desired_state: DesiredStateStore
) -> tuple[str, ...]:
    """Materialize local Agent records missing from pre-Agent session state.

    Before the Agent entity existed, ``session.register`` persisted only an
    interactive session.  Big-bang SessionActor recovery correctly requires
    every session to name a real local Agent, so a direct upgrade must bridge
    that one historical shape before either actor starts.  Foreign canonical
    URIs remain foreign and fail closed; existing records are never rewritten.
    """

    imported: list[str] = []
    source_harness = {
        "claude-channel": "claude",
        "pi-extension": "pi",
        "codex-app-server": "codex",
    }
    for session in desired_state.load().interactive_sessions:
        actor = registry.local_actor(session.actor)
        if actor is None or registry.exists(actor):
            continue
        runtime = (session.runtime or "").split("_", 1)[0]
        preferred = (
            runtime
            if runtime in {"claude", "pi", "codex"}
            else source_harness.get(session.source)
        )
        registry.create(
            actor,
            cwd=session.cwd,
            preferred_harness=preferred,
        )
        imported.append(f"interactiveSession:{session.actor}")
    return tuple(imported)


def _is_agent_mutation(event: object) -> bool:
    if isinstance(event, LifecycleMutationCompleted):
        return isinstance(event.payload, AgentMutationCompleted)
    return isinstance(event, AgentMutationCompleted)


def _mutated_actor(event: object) -> str | None:
    payload = event.payload if isinstance(event, LifecycleMutationCompleted) else event
    actor = getattr(getattr(payload, "agent", None), "actor", None)
    return actor if isinstance(actor, str) and actor else None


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
        imported_sessions = _import_legacy_session_agents(registry, desired_state)
        self.imported_legacy = (*registry.imported_legacy, *imported_sessions)
        self._registry = registry
        self._domains_closed = False
        self._close_lock = threading.Lock()
        self.actor_hosts = (
            ActorHostRegistry() if actor_hosts is None else actor_hosts
        )
        self._agent_events = CorrelatedDomainEvents()
        self._mutation_listeners: tuple[Callable[[], None], ...] = ()
        self._listeners_lock = threading.Lock()

        def agent_event(event: AgentEvent) -> None:
            self._agent_events.publish(event)
            if _is_agent_mutation(event):
                self._notify_mutation(_mutated_actor(event))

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

    def on_agent_mutation(
        self, listener: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Call *listener* after each completed agent mutation; returns the unregister.

        The listener runs on the agent actor thread after the projection
        moved and receives the mutated agent's actor, or ``None`` when the
        event names no agent (then it re-reads ``agents.list()``).  It must
        be quick: its cost is paid by every agent command queued behind the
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

    def _notify_mutation(self, actor: str | None) -> None:
        for listener in self._mutation_listeners:
            try:
                listener(actor)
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
            correlation_id, expected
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
