"""Consumer-owned application port for agent-domain operations.

Opened in #1357 slice 8 (#1414): the ``agent.*`` handlers and the maintenance
``down`` handler call these members instead of private ``DaemonApplication``
producers.  ``lifecycle_down`` is declared once here although two domains use
it.  ``renamed_agent_status`` replaces taking the private worker snapshot in
the handler.  ``agent_destroy_preview`` and ``agent_destroy`` keep confirmation
state in the application; ``owner`` and ``epoch`` are read by the shared
``confirmation_caller``.  ``AgentDirectory.get`` is read by
``refuse_user_agent_target``, which ignores lookup errors, so a directory
without it would skip that refusal.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from mobe.kernel import MethodSpec


@runtime_checkable
class AgentDirectory(Protocol):
    """Narrow agent directory surface consumed by agent-domain edge handlers."""

    def get(self, actor: str) -> Any: ...

    def current(self, actor: str) -> Any: ...

    def rename(self, actor: str, display_name: str) -> Any: ...

    def set_harness_args(
        self,
        actor: str,
        *,
        harness: str | None,
        args: tuple[str, ...] | None,
        expected_harness_args: object,
        operator: str,
        reason: str | None,
        correlation_id: str,
        confirmed_dangerous: bool = False,
    ) -> Any: ...


@runtime_checkable
class AgentPort(Protocol):
    """Typed application surface consumed by agent-domain edge handlers."""

    @property
    def owner(self) -> str: ...

    @property
    def epoch(self) -> str: ...

    @property
    def agents(self) -> AgentDirectory: ...

    def agent_request(self, method: str, params: dict[str, Any]) -> Any: ...

    def create_agent_with_default(self, params: dict[str, Any]) -> Any: ...

    def agent_migration_request(self, method: str, params: dict[str, Any]) -> Any: ...

    def agent_credential_request(
        self, method: str, params: dict[str, Any], *, trusted_message_origin: str | None
    ) -> Any: ...

    def attach_agent(self, name: str) -> dict[str, Any]: ...

    def detach_agent(self, name: str) -> dict[str, Any]: ...

    def agent_org_listing(self, params: Any, *, listed: bool | None) -> dict[str, Any]: ...

    def agent_cell_get(self, params: Any, *, trusted_message_origin: str | None = None) -> dict[str, Any]: ...

    def agent_cell_update(self, params: Any, *, trusted_message_origin: str | None = None) -> dict[str, Any]: ...

    def agent_destroy_preview(self, spec: MethodSpec, name: str, *, caller: str, session: str) -> dict[str, Any]: ...

    def agent_destroy(
        self, spec: MethodSpec, params: dict[str, Any], *, caller: str, session: str,
    ) -> dict[str, Any]: ...

    def start_agent(self, params: dict[str, Any]) -> Any: ...

    def agent_tui_attach(self, params: dict[str, Any]) -> Any: ...

    def lifecycle_down(self, params: dict[str, Any]) -> Any: ...

    def agent_status_json(self, agent: Any) -> dict[str, Any]: ...

    def renamed_agent_status(self, agent: Any) -> dict[str, Any]: ...


@runtime_checkable
class TeleportPort(Protocol):
    """The agent directory used by the source-side teleport refusal checks."""

    @property
    def agents(self) -> AgentDirectory: ...


__all__ = ["AgentDirectory", "AgentPort", "TeleportPort"]
