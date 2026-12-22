"""Two query handlers for the node, one update subscription for each space (#1833, O2a)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

import pytest

from ..binding.support import seed
from .support import BOB, KEYS, Held, Serving, background, wait_until

UPDATE = "/org/fs3/update/"
QUERIES = ("/org/fs3/sync/", "/org/fs/blob/")


def _registrations(serving: Serving) -> int:
    assert serving.node.transport is not None
    return serving.node.transport.projection().registrations


def _served(serving: Serving, space: str) -> bool:
    return type(serving.pull(space, "user:owner")).__name__ == "SyncReply"


def _maintain(serving: Serving) -> None:
    serving.runtime._maintain_spaces(0.0)  # noqa: SLF001 - one tick of the maintenance timer


@pytest.mark.parametrize("count", [1, 100, 300])
def test_each_space_takes_one_registration(tmp_path: Path, count: int) -> None:
    empty = Serving(tmp_path / "empty").bind()
    base = _registrations(empty)
    empty.close()
    spaces = seed((tmp_path / "full").resolve(), count)
    full = Serving(tmp_path / "full").bind()
    try:
        assert set(full.runtime._meshes) == set(spaces)  # noqa: SLF001 - all of them are bound
        assert _registrations(full) - base == count
        assert len(full.wire.handlers) == 2
        assert full.node.transport.projection().callbacks_complete
    finally:
        full.close()


@pytest.mark.parametrize("refused", QUERIES)
def test_no_space_is_bound_or_announced_before_both_queries_are_declared(tmp_path: Path, refused: str) -> None:
    spaces = seed(tmp_path.resolve(), 3)
    serving = Serving(tmp_path)
    serving.wire.refuse = lambda key: refused in key
    serving.bind()
    try:
        assert serving.wire.handlers == []
        assert serving.runtime._meshes == {}  # noqa: SLF001
        assert all(announced == [] for announced in serving.wire.announces)
        assert {info.space_id for info in serving.runtime.facade.spaces()} == set(spaces)
        serving.runtime.facade.write_text(spaces[0], "local.md", "written without a sync")
        assert {serving.runtime.status(space).sync_blocked for space in spaces} == {"bind-failed"}

        logged = len(serving.node.log)
        _maintain(serving)
        assert [event for event, _fields in serving.node.log[logged:]] == []
        assert serving.runtime._meshes == {}  # noqa: SLF001

        serving.wire.refuse = lambda _key: False
        _maintain(serving)
        serving.node.timers.fire()
        assert all(_served(serving, space) for space in spaces)
        assert len(serving.wire.handlers) == 2
        assert serving.wire.announces[-1] == sorted(spaces)
        assert {serving.runtime.status(space).sync_blocked for space in spaces} == {None}
    finally:
        serving.close()


def test_orgfs_retires_its_queries_before_the_session_closes(tmp_path: Path) -> None:
    serving = Serving(tmp_path).bind()
    try:
        space = serving.space("team", BOB)
        held, host = Held(), serving.runtime._meshes[space].host  # noqa: SLF001 - the space that is slow
        host.read_vectors = held.wrap(host.read_vectors)
        with background(lambda: serving.pull(space)) as answers:
            held.wait_entered()
            with background(serving.runtime.close) as closed:
                wait_until(lambda: serving.runtime._node_queries._closing)  # noqa: SLF001
                assert serving.pull(space).code == "unavailable"
                assert not serving.runtime._closed  # noqa: SLF001 - it waits for the request in progress
                held.open.set()
        assert closed == [None]
        assert type(answers[0]).__name__ == "SyncReply"
        assert serving.wire.subscribers == serving.wire.handlers == []
        serving.node.transport.subscribe("still/open", lambda _sample: None)
    finally:
        serving.close()


def _count_updates(serving: Serving, spaces: list[str]) -> dict[str, int]:
    seen = dict.fromkeys(spaces, 0)
    for space in spaces:
        sync = serving.runtime._meshes[space]  # noqa: SLF001 - what each space takes in

        def received(_payload: bytes, space: str = space) -> None:
            seen[space] += 1

        sync._receive_update = received
    return seen


def test_every_update_arrives_once_before_and_after_a_rebuild(tmp_path: Path) -> None:
    spaces = seed(tmp_path.resolve(), 20)
    serving = Serving(tmp_path).bind()
    try:
        seen = _count_updates(serving, spaces)
        for expected in (1, 2, 3):
            for space in spaces:
                assert serving.wire.send(KEYS.orgfs3_update(space), b"{}") == 1
            wait_until(lambda expected=expected: set(seen.values()) == {expected})
            serving.node.transport.reconfigure_connect(("tcp/127.0.0.1:1",))
            assert all(_served(serving, space) for space in spaces)
            assert len(serving.wire.handlers) == 2
        assert set(seen.values()) == {3}
    finally:
        serving.close()


@pytest.mark.parametrize("refused", [*QUERIES, UPDATE])
def test_a_rebuild_that_fails_once_leaves_every_announced_space_served(tmp_path: Path, refused: str) -> None:
    spaces = seed(tmp_path.resolve(), 20)
    serving = Serving(tmp_path).bind()
    failures: list[str] = []

    def once(key: str) -> bool:
        if failures or refused not in key:
            return False
        failures.append(key)
        return True

    try:
        serving.node.timers.fire()
        serving.wire.refuse = once
        with pytest.raises(OSError, match="declaration refused"):
            serving.node.transport.reconfigure_connect(("tcp/127.0.0.1:1",))
        assert len(failures) == 1
        wait_until(lambda: len(serving.wire.subscribers) >= 21 and len(serving.wire.handlers) == 2, 20.0)
        wait_until(lambda: serving.node.transport.projection().callbacks_complete, 20.0)
        assert all(_served(serving, space) for space in serving.wire.announces[-1])
        seen = _count_updates(serving, spaces)
        for space in spaces:
            assert serving.wire.send(KEYS.orgfs3_update(space), b"{}") == 1
        wait_until(lambda: set(seen.values()) == {1})
    finally:
        serving.close()


def _closing_fails_once(serving: Serving) -> list[int]:
    """The first handler the node declares cannot be retired the first time."""

    failures = [1]
    declare = serving.wire.declare_query_handler

    def declaring(key: str, handler: object) -> object:
        row = declare(key, handler)
        retire = row.close

        def close() -> None:
            if failures[0]:
                failures[0] -= 1
                raise RuntimeError("the handler was not retired")
            retire()

        row.close = close  # type: ignore[method-assign]
        return row

    serving.wire.declare_query_handler = declaring  # type: ignore[method-assign]
    return failures


def test_a_handler_that_could_not_be_retired_is_retired_later(tmp_path: Path) -> None:
    serving = Serving(tmp_path)
    serving.wire.refuse = lambda key: QUERIES[1] in key
    failures = _closing_fails_once(serving)
    serving.bind()
    try:
        assert failures == [0], "the rollback did not retire the first handler"
        base = _registrations(serving) - len(serving.wire.handlers)
        serving.wire.refuse = lambda _key: False
        _maintain(serving)
        assert len(serving.wire.handlers) == 2
        assert _registrations(serving) - base == 2
        serving.runtime.close()
        assert serving.wire.handlers == []
        assert _registrations(serving) == base - 2
    finally:
        serving.close()


def test_a_kept_handler_is_retired_once_the_new_pair_serves(tmp_path: Path) -> None:
    serving = Serving(tmp_path)
    serving.node.declarations = 70
    serving.wire.refuse = lambda key: QUERIES[1] in key
    failures = _closing_fails_once(serving)
    failures[0] = 3
    serving.bind()
    try:
        serving.wire.refuse = lambda _key: False
        _maintain(serving)
        _maintain(serving)
        queries = serving.runtime._node_queries  # noqa: SLF001
        assert failures == [0], "rollback, then two maintenances failed to retire it"
        assert queries.ready and queries.missing == 0
        _maintain(serving)
        assert len(serving.wire.handlers) == 2
        assert queries._unretired == []  # noqa: SLF001
        serving.node.create("first")
    finally:
        serving.close()


def test_a_close_while_maintenance_checks_a_ready_pair_logs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    serving = Serving(tmp_path).bind()
    queries = serving.runtime._node_queries  # noqa: SLF001
    lock = queries._state  # noqa: SLF001
    left, resume = threading.Event(), threading.Event()

    class Pausing:
        """The node's state lock; the first time ``open`` leaves it, it waits."""

        def __getattr__(self, name: str) -> Any:
            return getattr(lock, name)

        def __enter__(self) -> Any:
            return lock.__enter__()

        def __exit__(self, *args: Any) -> Any:
            pause = queries._opening and not left.is_set()  # noqa: SLF001
            result = lock.__exit__(*args)
            if pause:
                left.set()
                assert resume.wait(5)
            return result

    monkeypatch.setattr(queries, "_state", Pausing())
    try:
        with background(serving.runtime._start_missing_syncs) as maintained:  # noqa: SLF001
            assert left.wait(5)
            with background(serving.runtime.close) as closed:
                wait_until(lambda: queries._closing)  # noqa: SLF001
                resume.set()
            assert closed == [None], closed
        assert maintained == [None], maintained
        assert serving.node.events("orgfs.queries.not-declared") == []
        assert serving.wire.handlers == []
    finally:
        resume.set()
        serving.close()
