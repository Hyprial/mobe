# Decisions (slice #1667, design group-share-incremental §2.1):
# - ``spaces()`` changes in three calls that commit no document: a join that is
#   confirmed, a purge, and an opened space (``test_local_notices.py``).  Each
#   must report "all" once the listing has changed, because a reader that heard
#   the earlier notices looked at a listing without the space.
# - The notices of a join before its confirmation are taken first, so only the
#   confirmation can satisfy the assertion.
# - A join over kept local data holds the metadata it receives in memory and
#   records no change for it.  The peer is closed before the confirmation, so
#   the one notice after it can only come from the confirmation itself.
"""A space that appears in the listing, or leaves it, reports all."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.composition.cells import CellSpaces
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.runtime import OrgFsRuntime
from tests.daemon.orgfs.coordinator.support import EMPTY, OWNER, Cluster, Node
from tests.daemon.orgfs.create_retry.test_kept_join import joined as joined, lose_meta
from tests.daemon.orgfs.space_reads.support import SpaceLockProbe

from .support import Feed, create, group


def _homes(fs: Any) -> list[str]:
    return [ref.space_id for ref in CellSpaces(fs).home_spaces(OWNER)]


def test_a_confirmed_join_reports_all_after_the_home_is_listed() -> None:
    source, joiner = Node(OWNER, "node-a"), Node(OWNER, "node-b")
    try:
        home = CellSpaces(source.fs).private_space(OWNER).space_id
        source.fs.mkdir(home, "conversations")
        create(source.fs, home, group("g1"), a="1")
        joiner.fs.begin_join(home)
        Cluster(home, [source, joiner]).settle()
        feed, listed = Feed(joiner.fs, probe=SpaceLockProbe(joiner.fs, home)), []
        seen = feed.watch.sink

        def sink(space_id: str, paths: frozenset[str] | None) -> None:
            listed.append([info.space_id for info in joiner.fs.spaces()])
            seen(space_id, paths)

        feed.watch.sink = sink

        def refuse() -> None:
            raise RuntimeError("refused on purpose")

        with pytest.raises(RuntimeError):
            joiner.fs.complete_join(home, confirm=refuse)
        assert feed.take() == [] and _homes(joiner.fs) == []
        joiner.fs.complete_join(home, confirm=lambda: None)
        assert feed.take() == [None] and feed.held == [True]
        assert listed == [[home]] and _homes(joiner.fs) == [home]
    finally:
        source.close()
        joiner.close()


def test_a_join_over_kept_data_reports_nothing_while_hidden_and_all_once_confirmed(joined: Any) -> None:
    source, joiner, space_id = joined
    path = lose_meta(joiner, space_id)
    (path.parent / f".join-kept-{space_id}").write_text("{}")
    joiner.open()
    fs = joiner.fs
    fs.begin_join(space_id, open_kept_store=joiner.runtime._open_kept_join_store)
    meta, vector = source.fs.sync_host(space_id).read_update("meta", EMPTY)
    source.close()
    feed = Feed(fs, probe=SpaceLockProbe(fs, space_id))
    assert joiner.author not in fs._space(space_id).members
    fs.sync_host(space_id).apply_remote("meta", meta, vector, source.node_id)
    assert joiner.author in fs._space(space_id).members
    assert fs._registry(space_id).kept_join_meta is not None
    assert feed.take() == [] and fs.spaces() == ()
    fs.complete_join(space_id)
    assert feed.take() == [None] and feed.held == [True]
    assert [info.space_id for info in fs.spaces()] == [space_id]


@pytest.fixture
def runtime(tmp_path: Path) -> Any:
    made = OrgFsRuntime(
        tmp_path.resolve() / "state", node_id="node-a", author=OWNER,
        space_binding_state=lambda _space_id: {"org": "group-team", "state": "deleted"},
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )
    yield made
    made.close()


def _stored(runtime: Any) -> str:
    space_id = str(runtime.facade.create_space("group-team").space_id)
    runtime.facade.mkdir(space_id, "conversations")
    create(runtime.facade, space_id, group("g1"), a="1")
    return space_id


def test_a_purge_reports_all_once_after_the_space_left_the_listing(runtime: Any) -> None:
    space_id = _stored(runtime)
    feed, listed = Feed(runtime.facade, probe=SpaceLockProbe(runtime.facade, space_id)), []
    seen = feed.watch.sink

    def sink(space: str, paths: frozenset[str] | None) -> None:
        listed.append(runtime.facade.spaces())
        seen(space, paths)

    feed.watch.sink = sink
    assert runtime.purge_space(space_id)["purged"] is True
    assert feed.notices == [(space_id, None)] and listed == [()] and feed.held == [True]
    feed.take()
    assert runtime.purge_space(space_id)["purged"] is False
    assert runtime.facade.detach_space(space_id) and feed.take() == []


def test_a_detach_that_fails_reports_nothing(runtime: Any) -> None:
    space_id = _stored(runtime)
    feed = Feed(runtime.facade)
    with runtime.facade._lock:
        runtime.facade._effect_waiters["held"] = threading.Event()
    assert not runtime.facade.detach_space(space_id, timeout=0.2)
    assert feed.take() == [] and [info.space_id for info in runtime.facade.spaces()] == [space_id]
    with runtime.facade._lock:
        del runtime.facade._effect_waiters["held"]


def test_a_purge_with_a_raising_sink_still_finishes(runtime: Any) -> None:
    space_id = _stored(runtime)

    def refuse(_space_id: str, _paths: frozenset[str] | None) -> None:
        raise RuntimeError("sink failed on purpose")

    runtime.facade.watch_documents("conversations/", refuse)
    feed = Feed(runtime.facade)
    assert runtime.purge_space(space_id)["purged"] is True
    assert feed.take() == [None]
