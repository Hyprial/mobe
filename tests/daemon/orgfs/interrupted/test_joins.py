"""A join whose query is cut by this node's own session replacement (#2144)."""

from __future__ import annotations

from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders
from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import LIFECYCLE_CLOSING
from mobe.core.edge.adapters.storage.replicated_spaces.sync import SyncStopped, pull
from tests.support.org_keys.service import make_org_network_service

from .support import LIVELINESS, SYNC, wait_until

INTERRUPTED = ("unavailable", "sync-interrupted")


def _shape(error: object) -> tuple[str, object]:
    assert isinstance(error, OrgFsError), error
    return error.code, error.details.get("reason")


def _listed(node: Any) -> set[str]:
    return {info.space_id for info in node.runtime.facade.spaces()}


def test_a_join_whose_query_is_cut_succeeds_with_the_same_holder(holder: Any, asker: Any) -> None:
    space = holder.space("task", "user:bob", text="the task")
    node = asker("node-b")
    joined = node.cut(SYNC, lambda: node.runtime.join(space))
    assert getattr(joined, "space_id", joined) == space
    assert node.wire.holders_asked()[:2] == ["node-b", "node-b"]
    assert _listed(node) == {space}


def test_a_join_whose_query_is_cut_succeeds_with_the_next_holder(
    holder: Any, asker: Any, no_time_to_ask_again: None,
) -> None:
    space = holder.space("task", "user:bob", text="the task")
    node = asker("node-b", "node-c")
    joined = node.cut(SYNC, lambda: node.runtime.join(space))
    assert getattr(joined, "space_id", joined) == space
    assert node.wire.holders_asked()[:2] == ["node-b", "node-c"]


def test_a_join_that_stays_cut_can_be_repeated_and_leaves_nothing(
    holder: Any, asker: Any, no_time_to_ask_again: None,
) -> None:
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    assert _shape(node.cut(SYNC, lambda: node.runtime.join(space))) == INTERRUPTED
    assert _listed(node) == set()
    assert not (node.runtime._spaces_root / space).exists()  # noqa: SLF001 - nothing is left on disk
    assert node.runtime.join(space).space_id == space


def test_a_join_that_is_cut_while_the_node_closes_says_so(
    holder: Any, asker: Any, monkeypatch: pytest.MonkeyPatch, no_time_to_ask_again: None,
) -> None:
    """No time is left for a pause, and the stop is still the reason."""

    space = holder.space("task", "user:bob")
    node = asker("node-b")
    ended: list[type[BaseException]] = []
    sync_from = pull.SyncPullMixin.sync_from

    def recorded(sync: Any, *args: Any, **options: Any) -> int:
        try:
            return sync_from(sync, *args, **options)
        except Exception as error:
            ended.append(type(error))
            raise

    monkeypatch.setattr(pull.SyncPullMixin, "sync_from", recorded)
    stop = node.runtime._closed_event.set  # noqa: SLF001 - what the close of the node does first
    error = node.cut(SYNC, lambda: node.runtime.join(space), before=stop)
    assert ended == [SyncStopped]
    assert _shape(error) == ("unavailable", None)
    assert error.message == LIFECYCLE_CLOSING


def test_a_cut_search_for_holders_is_not_the_answer_that_there_is_none(holder: Any, asker: Any) -> None:
    space = holder.space("task", "user:bob")
    node = asker()
    node.wire.lively = ("node-b",)
    assert _shape(node.cut(LIVELINESS, lambda: node.runtime.join(space))) == INTERRUPTED
    node.wire.lively = ()
    with pytest.raises(OrgFsError) as refused:
        node.runtime.join(space)
    assert refused.value.code == "no-holder-online"


def test_a_search_that_uses_its_whole_time_finds_no_holder(
    holder: Any, asker: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No reconfigure here: the native query goes on until its caller has given up."""

    monkeypatch.setattr(holders, "CANDIDATE_QUERY_SECONDS", 1.0, raising=False)
    space = holder.space("task", "user:bob")
    node = asker()
    given_up = threading.Event()
    asked: list[float] = []

    def silent(_key: str, *, timeout: float) -> list[Any]:
        asked.append(timeout)
        assert given_up.wait(10.0)
        return []

    monkeypatch.setattr(node.wire, "get_liveliness", silent)
    try:
        with pytest.raises(OrgFsError) as refused:
            node.runtime.join(space)
    finally:
        given_up.set()
    assert len(asked) == 1
    assert _shape(refused.value) == ("no-holder-online", None)


@pytest.mark.parametrize(("used", "cut"), [(0.5, True), (0.95, False)])
def test_a_search_that_ends_just_before_its_limit_used_its_time(
    monkeypatch: pytest.MonkeyPatch, used: float, cut: bool,
) -> None:
    """A timer may fire a little early; the times are those of a clock the test sets."""

    monkeypatch.setattr(holders, "CANDIDATE_QUERY_SECONDS", 1.0)
    monkeypatch.setattr(holders, "time", SimpleNamespace(monotonic=iter((0.0, used)).__next__))

    def silent(_key: str, *, timeout: float) -> list[Any]:
        raise TimeoutError

    session: Any = SimpleNamespace(get_liveliness=silent)
    assert holders.transport_holder_candidates(session, "node-a", lambda _node: True) == ((), cut)


def test_a_cut_search_does_not_matter_when_a_holder_is_known(holder: Any, asker: Any) -> None:
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    joined = node.cut(LIVELINESS, lambda: node.runtime.join(space))
    assert getattr(joined, "space_id", joined) == space


def test_a_silent_holder_is_still_no_holder(holder: Any, asker: Any) -> None:
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    node.wire.on_query = lambda _key, _payload: []
    with pytest.raises(OrgFsError) as refused:
        node.runtime.join(space)
    assert refused.value.code == "no-holder-online"


@pytest.mark.parametrize("part", [LIVELINESS, SYNC], ids=["search", "pull"])
def test_the_join_of_an_organization_is_repeated_after_a_cut(
    holder: Any, asker: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_time_to_ask_again: None, part: str,
) -> None:
    space = holder.space("task", "user:bob")
    node = asker()
    node.wire.lively = ("node-b",)
    errors: list[tuple[str, object]] = []
    sleeps: list[float] = []
    join = node.runtime.join

    def recorded(space_id: str, **options: Any) -> Any:
        try:
            return join(space_id, **options)
        except OrgFsError as error:
            errors.append(_shape(error))
            raise

    monkeypatch.setattr(node.runtime, "join", recorded)
    service = make_org_network_service(
        fs=node.runtime, home=tmp_path / "home", node_id="node-a", owner="bob",
        invalid_devices=InvalidDeviceQuarantine(), sleep=sleeps.append, join_timeout_seconds=30.0,
    )
    result = node.cut(part, lambda: service._join_with_retry(space))  # noqa: SLF001 - the org join's retry loop
    assert result is None
    assert errors == [INTERRUPTED]
    assert len(sleeps) == 1
    wait_until(lambda: _listed(node) == {space})
