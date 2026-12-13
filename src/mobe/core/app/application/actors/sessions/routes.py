"""Persona routes, the per-actor route boundary and the session route coordinator."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from uuid import uuid4

from mobe.core.edge.adapters.transport.network.routing.session_route_coordinator import (
    SessionRefRetirement,
    SessionRouteCoordinator,
    SessionRouteKind,
    SessionRouteOverloaded,
    SessionRouteRequest,
)
from mobe.kernel import ipc_errors

from .route_maintenance import _SessionRouteMaintenanceMixin


class _InteractiveRouteEffectGate:
    """Reference-counted per-actor route boundary."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.users = 0


class _SessionRoutesMixin(_SessionRouteMaintenanceMixin):
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _ensure_session_route_coordinator(self) -> SessionRouteCoordinator:
        coordinator = self._session_route_coordinator
        if coordinator is None:
            coordinator = SessionRouteCoordinator(
                self._apply_session_route_request,
                actor_host=self._actor_hosts.host_for("session-routes"),
            )
            self._session_route_coordinator = coordinator
        return coordinator

    def _restore_persona_routes(self) -> None:
        """(Re)declare daemon-backed presence for every registered agent."""

        for agent in self.agents.list():
            self._declare_persona_route(agent.uri)

    def _declare_persona_route(self, actor_uri: str) -> None:
        """Acquire the durable persona lease on the one physical route."""

        routes = self._routes
        if routes is None:
            return
        routes.ensure(
            self._actor_route_spec(actor_uri),
            owner_lease=f"persona:{actor_uri}",
        )

    def _drop_persona_route(self, actor_uri: str) -> None:
        routes = self._routes
        if routes is None:
            return
        routes.drop(actor_uri, owner_lease=f"persona:{actor_uri}")

    def _call_session_route(
        self,
        kind: SessionRouteKind,
        *,
        actor: str,
        session_ref: str | None,
        retirement: SessionRefRetirement | None = None,
    ) -> object:
        coordinator = self._session_route_coordinator
        if coordinator is None:
            return self._apply_session_route_request(
                SessionRouteRequest(
                    uuid4().hex,
                    0,
                    kind,
                    actor,
                    session_ref,
                    retirement=retirement,
                )
            )
        try:
            return coordinator.call(
                kind, actor=actor, session_ref=session_ref,
                retirement=retirement, timeout=65.0,
            )
        except SessionRouteOverloaded as error:
            raise ipc_errors.DaemonUnavailableError(str(error)) from error

    def _apply_session_route_request(self, request: SessionRouteRequest) -> object:
        if request.kind is not SessionRouteKind.RETIRE:
            raise TypeError(f"unsupported session route operation {request.kind}")
        actor = request.actor
        retirement = request.retirement
        if retirement is None:
            raise TypeError("session retirement requires its destroy fence")
        reservation = self._reserve_agent_destroy(actor)
        try:
            current_agent = self.agents.get(actor)
            if (
                current_agent is None
                or current_agent.entity_token != retirement.entity_token
            ):
                return reservation
            refs = set(retirement.session_refs)
            worker_session_ref = self._worker_session_ref(actor)
            if worker_session_ref is not None:
                refs.add(worker_session_ref)
            self.agents.retire_session_refs(
                actor,
                retirement.entity_token,
                tuple(sorted(refs)),
                reason=retirement.reason,
                destroy_attempt=reservation.reservation_token,
            )
        except BaseException:
            self._release_agent_destroy_reservation(
                reservation.reservation_token
            )
            raise
        return reservation

    @contextlib.contextmanager
    def _interactive_route_effect(self, actor: str) -> Iterator[None]:
        with self._interactive_route_lock:
            gate = self._interactive_route_effect_gates.get(actor)
            if gate is None:
                gate = _InteractiveRouteEffectGate()
                self._interactive_route_effect_gates[actor] = gate
            gate.users += 1
        gate.lock.acquire()
        try:
            yield
        finally:
            gate.lock.release()
            with self._interactive_route_lock:
                gate.users -= 1
                if (
                    gate.users == 0
                    and self._interactive_route_effect_gates.get(actor) is gate
                ):
                    del self._interactive_route_effect_gates[actor]
