"""Typed fake base class for edge.api AgentPort tests."""

from __future__ import annotations

from typing import Any

from mobe.core.edge.api.interface import AgentDirectory
from mobe.kernel import MethodSpec


class FakeAgentPort:
    """Typed test double base implementing AgentPort with NotImplementedError defaults."""

    owner: str = "owner"
    epoch: str = "epoch"

    @property
    def agents(self) -> Any:
        raise NotImplementedError("agents")

    def agent_request(self, method: str, params: Any) -> Any:
        raise NotImplementedError("agent_request")

    def create_agent_with_default(self, params: Any) -> Any:
        raise NotImplementedError("create_agent_with_default")

    def agent_migration_request(self, method: str, params: Any) -> Any:
        raise NotImplementedError("agent_migration_request")

    def agent_credential_request(self, method: str, params: Any, *, trusted_message_origin: str | None) -> Any:
        raise NotImplementedError("agent_credential_request")

    def attach_agent(self, name: str) -> Any:
        raise NotImplementedError("attach_agent")

    def detach_agent(self, name: str) -> Any:
        raise NotImplementedError("detach_agent")

    def agent_cell_get(self, params: Any, *, trusted_message_origin: str | None = None) -> Any:
        raise NotImplementedError("agent_cell_get")

    def agent_cell_update(self, params: Any, *, trusted_message_origin: str | None = None) -> Any:
        raise NotImplementedError("agent_cell_update")

    def agent_connector(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("agent_connector")

    def agent_org_listing(self, params: Any, *, listed: bool | None) -> dict[str, Any]:
        raise NotImplementedError("agent_org_listing")

    def agent_destroy_preview(self, spec: MethodSpec, name: str, *, caller: str, session: str) -> dict[str, Any]:
        raise NotImplementedError("agent_destroy_preview")

    def agent_destroy(
        self, spec: MethodSpec, params: dict[str, Any], *, caller: str, session: str,
    ) -> dict[str, Any]:
        raise NotImplementedError("agent_destroy")

    def start_agent(self, params: Any) -> Any:
        raise NotImplementedError("start_agent")

    def agent_tui_attach(self, params: Any) -> Any:
        raise NotImplementedError("agent_tui_attach")

    def lifecycle_down(self, params: Any) -> Any:
        raise NotImplementedError("lifecycle_down")

    def agent_status_json(self, agent: Any) -> Any:
        raise NotImplementedError("agent_status_json")

    def renamed_agent_status(self, agent: Any) -> Any:
        raise NotImplementedError("renamed_agent_status")


class FakeTeleportPort:
    """Teleport test receiver holding the agent directory it is given."""

    def __init__(self, agents: AgentDirectory) -> None:
        self.agents = agents


__all__ = ["FakeAgentPort", "FakeTeleportPort"]
