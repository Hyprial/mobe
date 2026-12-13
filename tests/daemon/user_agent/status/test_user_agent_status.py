"""Both historical forms of the local user-agent record remain readable."""

from pathlib import Path

import pytest

from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, local_user_agent_address
from mobe.core.domain.cells.kinds.agent import AgentRegistry
from tests.identity.agents.registry.entity.support import OWNER


@pytest.mark.parametrize("token", [None, "former-derived"])
def test_a_marked_record_is_present_whatever_its_id(tmp_path: Path, token: str | None) -> None:
    """A registry-minted id and the id an older build derived from the owner alike."""

    import hashlib

    from mobe.core.domain.cells.kinds.agent import Agent

    registry = AgentRegistry(tmp_path / "agents.sqlite3", owner=OWNER, machine="node-1")
    if token is None:
        registry.create(USER_AGENT_NAME, capabilities={"template": "user"})
    else:
        derived = hashlib.sha256(b"mobe-user-agent-token-v1\0" + OWNER.encode()).digest()
        registry._create_record(Agent.minted(
            actor=USER_AGENT_NAME, owner=OWNER, machine="node-1",
            entity_token=derived[:16].hex(), capabilities={"template": "user"},
        ))

    try:
        assert local_user_agent_address(registry) == registry.get(USER_AGENT_NAME).uri
    finally:
        registry.close()
