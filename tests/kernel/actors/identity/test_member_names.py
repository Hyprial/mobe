"""An agent's name reaches the agent, however many members it has (#2481).

A declared member launches under ``<agent>@<member>``.  Its launch row carries
the agent's name, so the short-name lookup used to count the member as a second
agent and refuse the name with ``AMBIGUOUS_TARGET``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.kernel import canonical_agent_uri, member_actor_uri
from tests.support.runtime._owned_applications import owned_applications as owned_applications

from .support import PI_WORKER, _sent_recipient, application

AGENT = "kanban-sim"
OWN = {**PI_WORKER, "member": AGENT}
MEMBER = {**PI_WORKER, "member": "w1"}
MEMBER_ADDRESS = canonical_agent_uri("op", "node-1", member_actor_uri(AGENT, "w1"))


@pytest.mark.parametrize("rows", [(MEMBER,), (OWN, MEMBER), (MEMBER, OWN)], ids=["member", "own-first", "member-first"])
def test_the_agent_name_reaches_the_agent_beside_its_members(tmp_path: Path, rows: tuple[dict[str, object], ...]) -> None:
    app = application(tmp_path, providers=rows)
    app.handle("agent.create", {"name": AGENT})
    agent = app.agents.require(AGENT).uri

    assert app._canonical_harness_uri(AGENT, app.desired_state.load().harnesses[rows.index(MEMBER)]) == MEMBER_ADDRESS
    assert app._resolve_agent_alias(AGENT) == agent
    assert _sent_recipient(app, AGENT) == agent


def test_a_member_nickname_still_names_that_member(tmp_path: Path) -> None:
    app = application(tmp_path, providers=(OWN, {**MEMBER, "nickname": "helper"}))
    app.handle("agent.create", {"name": AGENT})

    assert app._resolve_agent_alias("helper") == MEMBER_ADDRESS


@pytest.mark.parametrize("member_first", [False, True])
def test_a_nickname_shared_with_the_agents_own_row_means_the_agent(tmp_path: Path, member_first: bool) -> None:
    rows = ({**OWN, "nickname": "helper"}, {**MEMBER, "nickname": "helper"})
    app = application(tmp_path, providers=rows[::-1] if member_first else rows)
    app.handle("agent.create", {"name": AGENT})

    assert app._resolve_agent_alias("helper") == app.agents.require(AGENT).uri


def test_a_nickname_equal_to_another_agent_name_stays_ambiguous(tmp_path: Path) -> None:
    app = application(tmp_path, providers=({**MEMBER, "nickname": "other"},))
    app.handle("agent.create", {"name": AGENT})
    app.handle("agent.create", {"name": "other"})

    with pytest.raises(DaemonRequestError) as refused:
        app._resolve_agent_alias("other")

    assert refused.value.code == "AMBIGUOUS_TARGET"
    assert refused.value.data["candidates"] == sorted({MEMBER_ADDRESS, app.agents.require("other").uri})


def test_a_member_kept_under_another_owner_stays_ambiguous(tmp_path: Path) -> None:
    app = application(tmp_path, providers=({**MEMBER, "pinnedOwner": "someone-else"},))
    app.handle("agent.create", {"name": AGENT})

    with pytest.raises(DaemonRequestError) as refused:
        app._resolve_agent_alias(AGENT)

    assert refused.value.code == "AMBIGUOUS_TARGET"
