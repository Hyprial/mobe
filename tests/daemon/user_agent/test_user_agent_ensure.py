"""Lookup of retained records across owners, devices, and empty registries."""

from pathlib import Path

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME, is_user_agent, local_user_agent, local_user_agent_address
from tests.support.user_cell.retained import retained_user_agent

OWNER = "owner@example"


def _registry(tmp_path: Path, machine: str, owner: str = OWNER) -> AgentRegistry:
    return AgentRegistry(tmp_path / machine / "agents.sqlite3", owner=owner, machine=machine)


def test_two_homes_of_one_owner_get_different_user_agent_ids(tmp_path: Path) -> None:
    node_a, node_b = _registry(tmp_path, "node-a"), _registry(tmp_path, "node-b")

    retained_user_agent(node_a)
    retained_user_agent(node_b)

    a, b = node_a.get(USER_AGENT_NAME), node_b.get(USER_AGENT_NAME)
    assert a is not None and b is not None
    assert (a.actor, dict(a.capabilities)) == (b.actor, dict(b.capabilities))
    assert is_user_agent(a) and is_user_agent(b)
    assert a.agent_id != b.agent_id
    assert a.entity_token != b.entity_token
    assert (a.machine, b.machine) == ("node-a", "node-b")
    assert a.uri.replace(":node-a:", ":") != b.uri.replace(":node-b:", ":")
    assert local_user_agent_address(node_a) == a.uri
    assert local_user_agent_address(node_b) == b.uri


def test_different_owners_get_different_ids(tmp_path: Path) -> None:
    mine, theirs = _registry(tmp_path, "node-a"), _registry(tmp_path, "node-x", owner="other")
    retained_user_agent(mine)
    retained_user_agent(theirs)

    assert mine.get(USER_AGENT_NAME).agent_id != theirs.get(USER_AGENT_NAME).agent_id


class _NoOwner:
    owner = ""

    def list(self) -> tuple[()]:
        raise AssertionError("nothing is read without an owner")


def test_without_an_owner_nothing_is_created() -> None:
    assert local_user_agent_address(_NoOwner()) is None


def test_the_lookup_is_none_before_the_ensure(tmp_path: Path) -> None:
    registry = _registry(tmp_path, "node-a")
    registry.create("plain")

    assert local_user_agent_address(registry) is None


def test_an_unmarked_agent_holding_the_name_is_never_adopted(tmp_path: Path) -> None:
    registry = _registry(tmp_path, "node-a")
    registry.create(USER_AGENT_NAME)

    assert local_user_agent(registry.list(), OWNER) is None
    assert local_user_agent_address(registry) is None
