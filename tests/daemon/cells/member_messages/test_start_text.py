"""The start text names the member, who is next, and a call that is accepted (#2467)."""

from __future__ import annotations

import re

import pytest

from mobe.core.app.composition.cells.member_rows import member_start_text
from mobe.core.domain.cells.structure.parse import StructureConnection

from .support import Cells


def _text(cells: Cells, member: str) -> str | None:
    return member_start_text(cells.app, cells.app.agents.require("team"), member)


def test_the_text_follows_the_connections_and_its_call_works(cells: Cells) -> None:
    hop = StructureConnection("router", frozenset({"code"}), "coder")
    cells.publish("team", "router", "router", "coder", "reviewer", connections=(hop,))
    router, coder = cells.start("team", "router"), cells.start("team", "coder")

    text = _text(cells, "router")

    assert "member 'router' of Agent 'team'" in text and "which is you" in text
    assert "Next member: 'coder'." in text and "reviewer" not in text
    (target,) = re.findall(r'harness_send\(to="([^"]+)"', text)
    assert target == coder
    message = cells.send(router, target)
    assert cells.listed(coder) == [message]


def test_without_connections_every_colleague_is_named(cells: Cells) -> None:
    cells.publish("team", "router", "router", "coder", "reviewer")

    text = _text(cells, "coder")

    assert "go to its entry, 'router'" in text
    assert re.findall(r"Next member: '([^']+)'", text) == ["router", "reviewer"]


def test_the_agents_own_member_takes_part_only_as_the_entry(cells: Cells) -> None:
    own = cells.agent("team")
    cells.publish("team", own, own, "coder")
    assert f'to="{own}"' in _text(cells, "coder")
    assert "Next member: 'coder'" in _text(cells, own)

    cells.publish("team", "coder", own, "coder")
    assert _text(cells, "coder") is None
    assert _text(cells, own) is None


@pytest.mark.parametrize(("entry", "members"), [("router", ("router",)), (None, ("router", "coder"))])
def test_a_member_alone_or_without_a_known_entry_gets_no_text(cells: Cells, entry, members) -> None:
    cells.publish("team", entry, *members)

    assert _text(cells, "router") is None
