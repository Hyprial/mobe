"""Members of one cell write to each other; everybody else reaches the entry (#2467).

"Same cell" rests on the identity the session fence proved and on one registry
record.  A member is named alike in two cells here, so a rule that compared
names only would let the wrong one through.
"""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors

from .support import Cells, batch_ids


@pytest.fixture
def team(cells: Cells) -> tuple[str, str]:
    cells.publish("team", "router", "router", "coder")
    return cells.start("team", "router"), cells.start("team", "coder")


def _refused(cells: Cells, sender: str, target: str) -> DaemonRequestError:
    before = cells.app._inbox.outbox_count()
    with pytest.raises(DaemonRequestError) as raised:
        cells.send(sender, target)
    assert cells.app._inbox.outbox_count() == before
    assert cells.rows(target) == []
    return raised.value


def test_a_member_reads_a_colleagues_message_once_and_its_answer_returns(cells: Cells, team) -> None:
    router, coder = team
    message = cells.send(router, coder, "please build")

    (row,) = cells.rows(coder)
    assert row.sender == router
    assert cells.listed(router) == [] and cells.rows(cells.agent("team")) == []
    shown = cells.batch(coder)
    assert batch_ids(shown) == [message]
    assert batch_ids(cells.batch(coder, afterCursor=shown["cursor"])) == []
    assert cells.reply(coder, message, "built")["acknowledged"] is True

    assert cells.listed(coder) == []
    (answer,) = cells.rows(router)
    assert (answer.sender, answer.intent) == (coder, "reply")
    assert batch_ids(cells.batch(router)) == [answer.message_id]


def test_a_sender_outside_the_cell_is_refused_with_the_way_out(cells: Cells, team) -> None:
    _, coder = team
    refused = _refused(cells, cells.agent("asker"), coder)

    assert refused.code == ipc_errors.UNSUPPORTED_TARGET
    assert cells.agent("team") in str(refused) and "entry member" in str(refused)


def test_a_name_in_the_request_does_not_make_a_colleague(cells: Cells, team) -> None:
    router, coder = team
    del cells.refs[router]

    with pytest.raises(DaemonRequestError):
        cells.send(router, coder)
    assert cells.rows(coder) == []


def test_members_with_the_same_name_in_two_cells_do_not_mix(cells: Cells, team) -> None:
    """The other Agent runs another program: in one home a program and member name has one owner (#2819)."""

    router, coder = team
    cells.publish("other", "router", "router", "coder")
    other_router, other_coder = (cells.start("other", member, harness="pi") for member in ("router", "coder"))

    for sender, target in ((router, other_coder), (other_router, coder)):
        assert _refused(cells, sender, target).code == ipc_errors.UNSUPPORTED_TARGET
    message = cells.send(other_router, other_coder)

    assert cells.listed(other_coder) == [message]
    assert cells.listed(coder) == []


def test_the_agents_own_member_beside_another_entry_cannot_write_to_its_cell(cells: Cells) -> None:
    """An answer would go to the Agent's address, where the entry reads it."""

    agent = cells.agent("team")
    cells.publish("team", "router", agent, "router", "coder")
    own, router, coder = cells.start("team"), cells.start("team", "router"), cells.start("team", "coder")

    for target in (router, coder, agent):
        refused = _refused(cells, own, target)
        assert refused.code == ipc_errors.UNSUPPORTED_TARGET
        assert "'router' reads the answers" in str(refused) and "make this member the entry" in str(refused)

    cells.publish("team", agent, agent, "router", "coder")
    message = cells.send(own, coder)
    assert cells.reply(coder, message)["acknowledged"] is True
    (answer,) = cells.rows(agent)
    assert cells.listed(own) == [answer.message_id]


def test_the_member_list_is_read_once_for_one_send(cells: Cells, team, monkeypatch) -> None:
    router, coder = team
    answers = iter((next(iter(cells.snapshots.values())), None))
    monkeypatch.setattr(cells.app._cell_actor_registry, "snapshot", lambda _cell_id: next(answers))

    cells.app._refuse_non_entry_member(coder, session_sender=router)

    assert next(answers) is None


def test_a_member_that_is_not_running_is_refused_with_a_next_step(cells: Cells) -> None:
    cells.publish("team", "router", "router", "coder")
    router = cells.start("team", "router")
    coder = router.replace("@router", "@coder")

    refused = _refused(cells, router, coder)

    assert refused.code == ipc_errors.TARGET_UNRESOLVED
    assert "--name team --member coder" in str(refused) and "was not sent" in str(refused)


@pytest.mark.parametrize("removed", ["coder", "router"])
def test_a_removed_member_no_longer_writes_or_is_written_to(cells: Cells, team, removed) -> None:
    router, coder = team
    cells.publish("team", "lead", *({"lead", "router", "coder"} - {removed}))

    assert _refused(cells, router, coder).code == ipc_errors.UNSUPPORTED_TARGET


def test_an_accepted_message_waits_while_the_entry_changes(cells: Cells, team) -> None:
    router, coder = team
    message = cells.send(router, coder)
    cells.publish("team", "coder", "router", "coder")
    cells.reopen_inbox()

    assert cells.listed(coder) == [message]
    assert cells.reply(coder, message)["acknowledged"] is True
    (answer,) = cells.rows(router)
    assert answer.sender == coder
