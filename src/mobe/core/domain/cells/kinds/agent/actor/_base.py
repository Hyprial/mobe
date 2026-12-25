from __future__ import annotations

from mobe.core.domain.cells.kinds.agent.registry._base import Agent, DestroyPlan
from mobe.core.domain.cells.kinds.agent.state.liveness import AgentBinding
from mobe.core.domain.cells.kinds.agent.actor.ports import AgentBindingProjection
from mobe.core.domain.cells.kinds.agent.actor.ports import AgentBlockProjection
from mobe.core.domain.cells.kinds.agent.registry._base import AgentError
from mobe.core.domain.cells.kinds.agent.registry._base import AgentHomeReservation
from mobe.core.domain.cells.kinds.agent.state.liveness import AgentLiveness
from mobe.core.domain.cells.kinds.agent.actor.ports import AgentProjection
from mobe.core.domain.cells.kinds.agent.registry._core import AgentRegistry
from mobe.core.domain.cells.kinds.agent.runtime.context import AgentRuntimeContext
from mobe.core.domain.cells.kinds.agent.actor.ports import AgentRuntimeLaunchCustodyProjection
from mobe.core.domain.cells.kinds.agent.runtime.context import AgentToolProfile
from mobe.core.runtime.agent.home.provisioner import HomePayloadFile
from mobe.core.runtime.agent.home.provisioner import HomeReceipt
from mobe.core.domain.cells.kinds.agent.migration.actor import MigrationOutcome
from mobe.core.domain.cells.kinds.agent.migration.actor import MigrationRequest
from collections import OrderedDict
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol
from mobe.core.domain.cells.kinds.agent.actor.ports import RestoreDispositionProjection
from dataclasses import dataclass
from mobe.kernel import ipc_errors
from dataclasses import replace
import threading
import time
from uuid import uuid4

"""Actor-owned agent registry mutations and public projections.

SQLite remains the final authority for identity uniqueness.  This actor
adds serialized mutation, correlated events, runtime bindings and restart
recovery without weakening the database constraints or reaching into
Harness/Adapter implementations.
"""
class _DesiredStatePort(Protocol):
    def load(self) -> object: ...

    def config_rebind_fence(self) -> AbstractContextManager[object]: ...

class SenderIdentityError(AgentError):
    code = ipc_errors.SENDER_UNRESOLVED
class AgentUpdateConflict(AgentError):
    code = ipc_errors.AGENT_VERSION_CONFLICT
class AgentHomeAccessError(AgentError):
    code = ipc_errors.AGENT_HOME_ACCESS_FAILED
class AgentHomeAccessPending(AgentHomeAccessError):
    home_io_pending = True
class AgentRuntimeContextStale(AgentError):
    code = ipc_errors.AGENT_RUNTIME_CONTEXT_STALE
class AgentRuntimeLaunchMismatch(AgentError):
    code = ipc_errors.AGENT_RUNTIME_LAUNCH_MISMATCH
class AgentMigrationBusy(AgentError):
    code = ipc_errors.AGENT_MIGRATION_BUSY
class AgentLaunchInProgress(AgentError):
    code = ipc_errors.AGENT_LAUNCH_IN_PROGRESS
_AGENT_COST_TYPES = (
    "LifecycleMutationRequest",
    "CreateAgentCommand",
    "UpdateAgentCommand",
    "SetHarnessArgsCommand",
    "RenameAgentCommand",
    "MarkMainAgentCommand",
    "BindAgentConfigCommand",
    "DestroyAgentCommand",
    "SettleAgentDestroyCommand",
    "CleanupRevokedAgentHomeCommand",
    "BindAgentCommand",
    "ReleaseAgentCommand",
    "RecordAgentActivityCommand",
    "RecordAgentActivityIfBindingCommand",
    "SetRestoreDispositionCommand",
    "ClearRestoreDispositionCommand",
    "BlockAgentCommand",
    "UnblockAgentCommand",
    "AcquireAgentRuntimeLaunchCommand",
    "ReleaseAgentRuntimeLaunchCommand",
    "ReserveAgentDestroyCommand",
    "ReleaseAgentDestroyReservationCommand",
    "RecordAgentSessionRefCommand",
    "RetireAgentSessionRefsCommand",
    "RollbackRetiredAgentSessionRefsCommand",
    "RetireAgentLifecycleReceiptCommand",
    "ConfirmAgentLifecycleReceiptCommand",
    "GrantAgentCapabilityCommand",
    "RevokeAgentCapabilityCommand",
    "GrantAgentSecretCommand",
    "RevokeAgentSecretCommand",
)
AGENT_COST_ORIGIN_SESSION = "session"
AGENT_COST_ORIGIN_OTHER = "other"
_AGENT_COST_KEYS = frozenset(
    f"{name}/{origin}"
    for name in _AGENT_COST_TYPES
    for origin in (AGENT_COST_ORIGIN_SESSION, AGENT_COST_ORIGIN_OTHER)
)
class _Version:
    def __init__(self) -> None:
        self._value = 0
        self._lock = threading.Lock()

    def read(self) -> int:
        with self._lock:
            return self._value

    def bump(self) -> int:
        with self._lock:
            self._value += 1
            return self._value
class _AgentProjectionState:
    """Atomically swapped, keyed read face for the Agent authority."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._version = 0
        self._agents: dict[str, AgentProjection] = {}
        self._destroy_plans: tuple[tuple[DestroyPlan, Agent], ...] = ()
        self._agent_uris: dict[str, str] = {}
        self._bindings: dict[str, AgentBindingProjection] = {}
        self._binding_revisions: dict[str, int] = {}
        self._set_revision = 0

    def agent_set_revision(self) -> int:
        """How many Agent incarnations were added to or removed from this projection."""

        with self._lock:
            return self._set_revision

    def affected(self, command: object) -> tuple[str, ...]:
        """The actor *command* names, by its key; resolve before the write removes it."""

        name = getattr(command, "actor", getattr(command, "name", None))
        return (self.actor_key(name),) if isinstance(name, str) and name else ()

    def replace(
        self,
        *,
        version: int,
        agents: tuple[AgentProjection, ...],
        bindings: tuple[AgentBindingProjection, ...],
        binding_revisions: dict[str, int],
        destroy_plans: tuple[tuple[DestroyPlan, Agent], ...],
    ) -> None:
        keyed_agents = {agent.actor: agent for agent in agents}
        agent_uris = {
            agent.display_name: agent.actor for agent in agents if agent.display_name
        }
        agent_uris.update({agent.uri: agent.actor for agent in agents})
        agent_uris.update(
            {agent.agent_id: agent.actor for agent in agents if agent.agent_id}
        )
        keyed_bindings = {binding.actor: binding for binding in bindings}
        with self._lock:
            self._version = version
            self._set_revision += len(
                {(item.actor, item.entity_token) for item in self._agents.values()}
                ^ {(item.actor, item.entity_token) for item in agents}
            )
            self._agents = keyed_agents
            self._destroy_plans = destroy_plans
            self._agent_uris = agent_uris
            self._bindings = keyed_bindings
            self._binding_revisions = binding_revisions

    def upsert_agent(self, agent: AgentProjection, *, version: int) -> None:
        """Patch one activity projection without rebuilding every Agent."""

        with self._lock:
            previous = self._agents.get(agent.actor)
            if previous is not None:
                for key in (previous.uri, previous.agent_id, previous.display_name):
                    if key and self._agent_uris.get(key) == previous.actor:
                        self._agent_uris.pop(key, None)
            if previous is None or previous.entity_token != agent.entity_token:
                self._set_revision += 1 if previous is None else 2
            self._agents[agent.actor] = agent
            if agent.display_name:
                self._agent_uris[agent.display_name] = agent.actor
            self._agent_uris[agent.uri] = agent.actor
            if agent.agent_id:
                self._agent_uris[agent.agent_id] = agent.actor
            self._version = version

    def read_agent(self, name: str) -> AgentProjection | None:
        with self._lock:
            actor = name if name in self._agents else self._agent_uris.get(name)
            agent = None if actor is None else self._agents.get(actor)
            if agent is None or agent.version == self._version:
                return agent
            return replace(agent, version=self._version)

    def actor_key(self, name: str) -> str:
        """The actor behind a bare name, mapping a live display name (U2)."""

        agent = self.read_agent(name)
        return name if agent is None else agent.actor

    def destroy_plans(self) -> tuple[tuple[DestroyPlan, Agent], ...]:
        with self._lock:
            return self._destroy_plans

    def publish_destroy_plans(self, plans: tuple[tuple[DestroyPlan, Agent], ...], version: int) -> None:
        with self._lock:
            self._version, self._destroy_plans = version, plans

    def read_agents(self) -> tuple[AgentProjection, ...]:
        with self._lock:
            return tuple(
                agent
                if agent.version == self._version
                else replace(agent, version=self._version)
                for agent in self._agents.values()
            )

    def read_binding(self, actor: str) -> AgentBindingProjection | None:
        with self._lock:
            return self._bindings.get(actor)

    def read_binding_key(
        self, actor: str
    ) -> tuple[int, str | None, str | None, str | None]:
        with self._lock:
            binding = self._bindings.get(actor)
            revision = self._binding_revisions.get(actor, 0)
            if binding is None:
                return revision, None, None, None
            return revision, binding.harness, binding.runtime, binding.session_id
@dataclass(frozen=True, slots=True)
class _PendingHomeMutation:
    command: object
    reservation: AgentHomeReservation
@dataclass(frozen=True, slots=True)
class _PrepareWorkspaceCommand:
    correlation_id: str
    actor: str
@dataclass(frozen=True, slots=True)
class _PrepareRuntimeCommand:
    correlation_id: str
    actor: str
    harness: str
    cwd: str | None
    tool_profile: AgentToolProfile | None
    expected_entity_token: str | None = None
    credential_preflight: bool = False
@dataclass(frozen=True, slots=True)
class _MaterialiseLandingHomeCommand:
    correlation_id: str
    actor: str
    expected_entity_token: str
    staged_root: str
    expected_files: tuple[HomePayloadFile, ...]
@dataclass(frozen=True, slots=True)
class _ConfirmLandingHomeCommand:
    correlation_id: str
    actor: str
    expected_entity_token: str
@dataclass(frozen=True, slots=True)
class _VerifyLandingPayloadCommand:
    correlation_id: str
    actor: str
    expected_entity_token: str
    expected_files: tuple[HomePayloadFile, ...]
@dataclass(frozen=True, slots=True)
class _PendingHomeAccess:
    command: _PrepareWorkspaceCommand | _PrepareRuntimeCommand | _MaterialiseLandingHomeCommand | _ConfirmLandingHomeCommand | _VerifyLandingPayloadCommand
    receipt: HomeReceipt
@dataclass(frozen=True, slots=True)
class _LegacyRuntimeResult:
    actor: str
    reason: str
class _HomeCall:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.value: str | AgentRuntimeContext | _LegacyRuntimeResult | None = None
        self.error: BaseException | None = None
@dataclass(slots=True)
class _MigrationWaiter:
    request: MigrationRequest
    ready: threading.Event
    outcome: MigrationOutcome | None = None
    consumers: int = 0
    consumed: bool = False
@dataclass(frozen=True, slots=True)
class _RuntimeContextFence:
    actor: str
    receipt: HomeReceipt
    config_digest: str
    secret_grants: tuple[tuple[str, int], ...]
    consumed: bool = False
@dataclass(frozen=True, slots=True)
class _RuntimeLaunchLease:
    operation_id: str
    actor: str
    receipt: HomeReceipt
    secret_grants: tuple[tuple[str, int], ...]
class _RuntimeLaunchState:
    def __init__(
        self, *, context_capacity: int = 1024, lease_capacity: int = 64,
        destroy_plans: Callable[[], tuple[tuple[DestroyPlan, Agent], ...]] = tuple,
    ) -> None:
        self.condition = threading.Condition()
        self._destroy_plans = destroy_plans
        self.context_capacity = context_capacity
        self.lease_capacity = lease_capacity
        self.contexts: OrderedDict[str, _RuntimeContextFence] = OrderedDict()
        self.leases: dict[str, _RuntimeLaunchLease] = {}
        self.destroying: dict[str, str] = {}
        self.closing = False

    def register_context(
        self,
        context: AgentRuntimeContext,
        receipt: HomeReceipt,
        config_digest: str,
        secret_grants: tuple[tuple[str, int], ...],
    ) -> AgentRuntimeContext:
        if context.home_resource_token != receipt.resource_token:
            raise AgentHomeAccessError("runtime context home receipt changed")
        token = uuid4().hex
        with self.condition:
            if self.closing:
                raise AgentHomeAccessError("Agent runtime launch authority is closing")
            if len(self.contexts) >= self.context_capacity:
                evictable = next(
                    (
                        current_token
                        for current_token, fence in self.contexts.items()
                        if not fence.consumed
                    ),
                    None,
                )
                if evictable is None:
                    raise AgentHomeAccessError(
                        "Agent runtime context offer capacity is full"
                    )
                self.contexts.pop(evictable, None)
            self.contexts[token] = _RuntimeContextFence(
                context.actor, receipt, config_digest, secret_grants
            )
            self.contexts.move_to_end(token)
        return replace(context, launch_token=token, home_receipt=receipt)

    def acquire_candidate(self, token: str) -> _RuntimeContextFence:
        with self.condition:
            if self.closing:
                raise AgentHomeAccessError("Agent runtime launch authority is closing")
            fence = self.contexts.get(token)
            if fence is None:
                raise AgentRuntimeContextStale("runtime context launch token is stale")
            if self.destroy_reserved(fence.receipt.actor):
                raise AgentRuntimeContextStale("agent destroy is already in progress")
            if len(self.leases) >= self.lease_capacity:
                raise AgentHomeAccessError("Agent runtime launch lease capacity is full")
            self.contexts.move_to_end(token)
            return fence

    def commit_lease(
        self,
        context_token: str,
        fence: _RuntimeContextFence,
        operation_id: str,
    ) -> tuple[str, _RuntimeLaunchLease]:
        lease = _RuntimeLaunchLease(
            operation_id, fence.actor, fence.receipt, fence.secret_grants
        )
        with self.condition:
            if self.closing:
                raise AgentHomeAccessError("Agent runtime launch authority is closing")
            if len(self.leases) >= self.lease_capacity:
                raise AgentHomeAccessError("Agent runtime launch lease capacity is full")
            current = self.contexts.get(context_token)
            if current != fence:
                raise AgentRuntimeContextStale(
                    "runtime context launch token is stale"
                )
            self.contexts[context_token] = replace(current, consumed=True)
            self.contexts.move_to_end(context_token)
            token = uuid4().hex
            self.leases[token] = lease
            return token, lease

    def custody(self) -> tuple[AgentRuntimeLaunchCustodyProjection, ...]:
        with self.condition:
            return tuple(
                AgentRuntimeLaunchCustodyProjection(
                    lease.operation_id, lease.actor, token
                )
                for token, lease in self.leases.items()
            )

    def retire_context(
        self, token: str, fence: _RuntimeContextFence
    ) -> None:
        with self.condition:
            if self.contexts.get(token) == fence:
                self.contexts.pop(token, None)

    def release(
        self, token: str, operation_id: str
    ) -> _RuntimeLaunchLease | None:
        with self.condition:
            lease = self.leases.get(token)
            if lease is not None and lease.operation_id != operation_id:
                raise AgentRuntimeLaunchMismatch(
                    "runtime launch operation and lease do not match"
                )
            self.leases.pop(token, None)
            self.condition.notify_all()
            return lease

    def active_for(self, actor: str) -> bool:
        with self.condition:
            return any(lease.receipt.actor == actor for lease in self.leases.values())

    def has_destroy_plan(self, actor: str) -> bool:
        return any(plan.name == actor for plan, _ in self._destroy_plans())

    def destroy_reserved(self, actor: str) -> bool:
        with self.condition:
            return actor in self.destroying or self.has_destroy_plan(actor)

    def owns_destroy(self, actor: str, token: str | None) -> bool:
        with self.condition:
            return token is not None and self.destroying.get(actor) == token

    def reserve_destroy(self, actor: str) -> str:
        with self.condition:
            if self.closing:
                raise AgentHomeAccessError("Agent runtime launch authority is closing")
            if actor in self.destroying:
                raise AgentLaunchInProgress("agent destroy is already reserved")
            if any(lease.receipt.actor == actor for lease in self.leases.values()):
                raise AgentLaunchInProgress(
                    "agent has a native process launch in progress"
                )
            token = uuid4().hex
            self.destroying[actor] = token
            return token

    def release_destroy(self, token: str) -> str | None:
        with self.condition:
            actor = next(
                (actor for actor, current in self.destroying.items() if current == token),
                None,
            )
            if actor is not None:
                self.destroying.pop(actor, None)
                self.condition.notify_all()
            return actor

    def consume_destroy(self, actor: str) -> None:
        with self.condition:
            if not self.has_destroy_plan(actor):
                self.destroying.pop(actor, None)
            stale = [
                token
                for token, fence in self.contexts.items()
                if fence.receipt.actor == actor
            ]
            for token in stale:
                self.contexts.pop(token, None)
            self.condition.notify_all()

    def begin_close(self) -> None:
        with self.condition:
            self.closing = True
            self.contexts.clear()
            self.condition.notify_all()

    def wait_drained(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.condition:
            while True:
                if not self.leases and not self.destroying:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(min(remaining, 0.05))
def _agent_projection(
    agent: Agent, version: int, registry: AgentRegistry
) -> AgentProjection:
    disposition = registry.restore_disposition(agent)
    block = registry.agent_block(agent)
    return AgentProjection(
        version=version,
        uri=agent.uri,
        actor=agent.actor,
        owner=agent.owner,
        machine=agent.machine,
        entity_token=agent.entity_token,
        cwd=agent.cwd,
        config=None if agent.config is None else agent.config.to_json(),
        provider=agent.provider,
        model=agent.model,
        capabilities=tuple(sorted(agent.capabilities.items())),
        harness_args=tuple(
            (harness, tuple(args))
            for harness, args in sorted(agent.harness_args.items())
        ),
        preferred_harness=agent.preferred_harness,
        last_harness=agent.last_harness,
        last_session_id=agent.last_session_id,
        last_active_at_ms=agent.last_active_at_ms,
        created_at_ms=agent.created_at_ms,
        display_name=agent.display_name,
        is_main=agent.is_main,
        restore_disposition=(
            None
            if disposition is None
            else RestoreDispositionProjection(
                disposition.entity_token,
                disposition.desired_generation,
                disposition.disposition_token,
                disposition.status,
                disposition.last_active_at_ms,
                disposition.idle_age_ms,
                disposition.restore_threshold_ms,
                disposition.restore_override,
                disposition.activity_unknown,
                disposition.recorded_at_ms,
            )
        ),
        block=(
            None
            if block is None
            else AgentBlockProjection(
                block.entity_token, block.reason, block.blocked_at_ms
            )
        ),
    )
def _binding_projection(binding: AgentBinding) -> AgentBindingProjection:
    return AgentBindingProjection(
        actor=binding.actor,
        harness=binding.harness,
        runtime=binding.runtime,
        session_id=binding.session_id,
        bound_at_ms=binding.bound_at_ms,
        revision=binding.revision,
        operation_id=binding.operation_id,
    )
def _patch_agent_projection(
    projection: _AgentProjectionState,
    registry: AgentRegistry,
    agent: Agent,
    version: int,
) -> None:
    projection.upsert_agent(
        _agent_projection(agent, version, registry), version=version
    )


_NOT_DONE_TEXT = (
    "The Agent registry could not complete this request, and nothing was changed ({kind}). Try it again; if it keeps "
    "failing, look at the daemon log and the free disk space."
)
_UNKNOWN_TEXT = (
    "The Agent registry failed while handling this request, so its result is not known ({kind}). Look at the Agent's "
    "current state before trying again; if it keeps failing, look at the daemon log and the free disk space."
)


def _refresh_projection(
    projection: _AgentProjectionState,
    registry: AgentRegistry,
    liveness: AgentLiveness,
    version: int,
) -> None:
    projection.replace(
        version=version,
        agents=tuple(
            _agent_projection(agent, version, registry) for agent in registry.list()
        ),
        bindings=tuple(
            _binding_projection(binding) for binding in liveness.bindings()
        ),
        binding_revisions=liveness.binding_revisions(),
        destroy_plans=registry.list_destroy_plans(),
    )
def _publish(sink: object, event: object) -> None:
    publish = getattr(sink, "publish", None)
    if callable(publish):
        publish(event)
        return
    if callable(sink):
        sink(event)
        return
    raise TypeError("event_sink must be callable or expose publish(event)")
