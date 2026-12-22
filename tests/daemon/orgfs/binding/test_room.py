"""Room for registrations is counted exactly and always given back (#1808, O1)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError

from mobe.core.edge.adapters.storage.replicated_spaces.composition.binding import spaces_full

from .support import Native, Node, seed, wait_until


@pytest.mark.parametrize(("declarations", "stored"), [(1024, 448), (80, 12), (70, 6), (84, 3)])
def test_sixty_four_more_declarations_succeed_after_binding(tmp_path: Path, declarations: int, stored: int) -> None:
    seed(tmp_path, stored)
    node = Node(tmp_path, declarations=declarations)
    try:
        node.bind()
        assert len(node.runtime._meshes) == min(stored, declarations - 64 - 5, 512 - 64 - 2)  # noqa: SLF001
        for index in range(64):
            node.transport.subscribe(f"other/{index}", lambda _sample: None)
    finally:
        node.close()


def test_one_space_more_is_bound_as_soon_as_it_leaves_sixty_four(tmp_path: Path) -> None:
    seed(tmp_path, 2)
    node = Node(tmp_path)
    try:
        node.bind()
        first, second = sorted(info.space_id for info in node.runtime.facade.spaces())
        assert {first, second} == set(node.runtime._meshes)  # noqa: SLF001
        for room, allowed in (((66, 500), True), ((65, 500), False), ((900, 65), True), ((900, 64), False)):
            node.runtime._registration_room = lambda room=room: room  # noqa: SLF001
            node.runtime._unbound.clear()  # noqa: SLF001
            assert node.runtime._may_bind("another") is allowed, room  # noqa: SLF001
    finally:
        node.close()


def test_the_room_of_another_new_space_is_not_given_away(tmp_path: Path) -> None:
    node = Node(tmp_path)
    try:
        node.bind()
        node.runtime._registration_room = lambda: (900, 65)  # noqa: SLF001
        node.runtime.reserve_space_room("new")
        assert not node.runtime._may_bind("stored")  # noqa: SLF001
        assert node.runtime._may_bind("new")  # noqa: SLF001
    finally:
        node.close()


def test_a_creation_that_cannot_be_written_gives_its_room_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = Node(tmp_path)
    try:
        node.bind()
        node.runtime._registration_room = lambda: (900, 65)  # noqa: SLF001 - room for one
        with monkeypatch.context() as patched:
            def refuse(_space_id: str, _create: bool):
                raise OSError("disk full")

            patched.setattr(node.runtime.facade, "_store_factory", refuse)
            with pytest.raises(OSError):
                node.create("first")
        node.create("second")
    finally:
        node.close()


def test_a_bound_space_gives_its_room_back(tmp_path: Path) -> None:
    node = Node(tmp_path)
    try:
        node.bind()
        space = node.create("first")
        assert node.runtime._mesh(space) is not None  # noqa: SLF001
        wait_until(lambda: not node.runtime._room_reserved)  # noqa: SLF001
        node.runtime._registration_room = lambda: (900, 65)  # noqa: SLF001 - room for one
        node.create("second")
    finally:
        node.close()


def test_a_purged_id_is_refused_before_anything_is_reserved_or_written(tmp_path: Path) -> None:
    space = seed(tmp_path.resolve(), 1)[0]
    node = Node(tmp_path.resolve())
    try:
        node.bind()
        node.runtime.purge_space(space)
        with pytest.raises(OrgFsError) as refused:
            node.runtime.facade.create_space("same", space_id=space)
        assert refused.value.code == "unavailable"
        assert refused.value.details["spaceId"] == space
        assert node.runtime._room_reserved == set()  # noqa: SLF001
        assert not (node.state_dir / "orgfs" / "spaces" / space).exists()
        assert node.runtime.facade.spaces() == ()
    finally:
        node.close()


class _BlobHandlerRefused(Native):
    """The transport refuses the node's block handler until ``refusing`` is cleared."""

    def __init__(self) -> None:
        super().__init__()
        self.refusing = True
        self.refusing_updates = False

    def _handler(self, key: str, *args: object, **kwargs: object) -> object:
        if self.refusing and "blob" in str(key):
            raise RuntimeError("the transport refused the handler")
        return self._declare(key, *args, **kwargs)

    def _subscription(self, key: str, *args: object, **kwargs: object) -> object:
        if self.refusing_updates and "/fs3/update/" in str(key):
            raise RuntimeError("the transport refused the subscription")
        return self._declare(key, *args, **kwargs)

    declare_query_handler = declare_queryable = _handler
    subscribe = _subscription


def _listed_and_bound(node: Node) -> tuple[int, int]:
    return len(node.runtime.facade.spaces()), len(node.runtime._meshes)  # noqa: SLF001


def test_creations_keep_their_room_while_the_node_handlers_are_missing(tmp_path: Path) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=70, native=wire)
    try:
        node.bind()
        assert not node.runtime._node_queries.ready  # noqa: SLF001
        outcomes = []
        for index in range(3):
            try:
                space = node.create(f"space-{index}")
            except OrgFsError as error:
                outcomes.append(error.code)
                continue
            wait_until(lambda space=space: node.runtime._sync_blocked(space) is not None)  # noqa: SLF001
            outcomes.append("created")
        assert outcomes == ["created", spaces_full("x").code, spaces_full("x").code]
        wire.refusing = False
        node.runtime._start_missing_syncs()  # noqa: SLF001 - what maintenance does
        wait_until(lambda: _listed_and_bound(node) == (1, 1))
        assert node.runtime._room_reserved == set()  # noqa: SLF001
        for index in range(64):
            node.transport.subscribe(f"other/{index}", lambda _sample: None)
    finally:
        node.close()
    again = Node(tmp_path.resolve(), declarations=70)
    try:
        again.bind()
        assert _listed_and_bound(again) == (1, 1)
        for index in range(64):
            again.transport.subscribe(f"other/{index}", lambda _sample: None)
    finally:
        again.close()


def test_without_node_handlers_only_the_room_they_leave_is_counted(tmp_path: Path) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=69, native=wire)
    try:
        node.bind()
        with pytest.raises(OrgFsError) as refused:
            node.create("first")
        assert refused.value.code == spaces_full("x").code
        assert _listed_and_bound(node) == (0, 0)
    finally:
        node.close()


def _created_while_the_handlers_are_missing(node: Node, wire: _BlobHandlerRefused, count: int) -> list[str]:
    node.bind()
    created = [node.create(f"space-{index}") for index in range(count)]
    for space in created:
        wait_until(lambda space=space: node.runtime._sync_blocked(space) is not None)  # noqa: SLF001
    wire.refusing = False
    return created


def _create(node: Node, name: str) -> str:
    try:
        return node.create(name)
    except OrgFsError as error:
        return error.code


@pytest.mark.parametrize("cause", ["update-refused", "room-taken"])
def test_a_failed_bind_does_not_give_the_room_of_a_new_space_away(tmp_path: Path, cause: str) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=70, native=wire)
    try:
        (first,) = _created_while_the_handlers_are_missing(node, wire, 1)
        assert _create(node, "refused") == spaces_full("x").code
        if cause == "update-refused":
            wire.refusing_updates = True
            node.runtime._start_missing_syncs()  # noqa: SLF001 - what maintenance does
            wire.refusing_updates = False
        else:
            taken = node.transport.subscribe("outside/one", lambda _sample: None)
            node.runtime._start_missing_syncs()  # noqa: SLF001
            taken.close()
        assert node.runtime._sync_blocked(first) is not None  # noqa: SLF001
        assert _create(node, "second") == spaces_full("x").code
        node.runtime._start_missing_syncs()  # noqa: SLF001
        wait_until(lambda: _listed_and_bound(node) == (1, 1))
        for index in range(64):
            node.transport.subscribe(f"other/{index}", lambda _sample: None)
    finally:
        node.close()


def test_purging_a_new_unbound_space_frees_its_place(tmp_path: Path) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=70, native=wire)
    try:
        (first,) = _created_while_the_handlers_are_missing(node, wire, 1)
        wire.refusing_updates = True
        node.runtime._start_missing_syncs()  # noqa: SLF001
        assert _create(node, "second") == spaces_full("x").code
        assert node.runtime.purge_space(first)["purged"]
        wire.refusing_updates = False
        assert _create(node, "after") != spaces_full("x").code
    finally:
        node.close()


def test_two_reserved_spaces_do_not_wait_for_each_other(tmp_path: Path) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=71, native=wire)
    try:
        first, second = _created_while_the_handlers_are_missing(node, wire, 2)
        taken = node.transport.subscribe("outside/one", lambda _sample: None)
        node.runtime._start_missing_syncs()  # noqa: SLF001
        assert _listed_and_bound(node) == (2, 1)
        assert _create(node, "third") == spaces_full("x").code
        taken.close()
        node.runtime._start_missing_syncs()  # noqa: SLF001
        wait_until(lambda: _listed_and_bound(node) == (2, 2))
        assert {first, second} == set(node.runtime._meshes)  # noqa: SLF001
    finally:
        node.close()


def _paused_bind(node: Node, monkeypatch: pytest.MonkeyPatch, space: str) -> tuple[threading.Event, threading.Event]:
    """The bind of ``space`` stops after its room check, before it subscribes."""

    checked, go = threading.Event(), threading.Event()
    new_sync = node.runtime._new_sync  # noqa: SLF001

    def paused(space_id: str, *args: Any, **kwargs: Any) -> Any:
        if space_id == space and kwargs.get("node_level"):
            checked.set()
            assert go.wait(5)
        return new_sync(space_id, *args, **kwargs)

    monkeypatch.setattr(node.runtime, "_new_sync", paused)
    return checked, go


def _bind_in_background(node: Node, space: str) -> threading.Thread:
    thread = threading.Thread(target=lambda: node.runtime._bound_sync(space))  # noqa: SLF001
    thread.start()
    return thread


def _sixty_four_more_fit(node: Node) -> None:
    rows = [node.transport.subscribe(f"other/{index}", lambda _sample: None) for index in range(64)]
    for row in rows:
        row.close()


@pytest.mark.parametrize("paused", [0, 1])
@pytest.mark.parametrize("limit", ["callbacks", "declarations"])
def test_two_reserved_spaces_that_bind_at_once_take_one_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused: int, limit: str,
) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=1024 if limit == "callbacks" else 71, native=wire)
    try:
        node.bind()
        base = [node.transport.subscribe(f"base/{index}", lambda _sample: None)
                for index in range(444 if limit == "callbacks" else 0)]
        spaces = [node.create("A"), node.create("B")]
        for space in spaces:
            wait_until(lambda space=space: node.runtime._sync_blocked(space) is not None)  # noqa: SLF001
        assert node.runtime._room_reserved == set(spaces)  # noqa: SLF001
        outside = node.transport.subscribe("outside/one", lambda _sample: None)
        wire.refusing = False
        assert node.runtime._open_node_queries()  # noqa: SLF001
        first, second = spaces[paused], spaces[1 - paused]
        checked, go = _paused_bind(node, monkeypatch, first)
        binding = _bind_in_background(node, first)
        assert checked.wait(5)
        node.runtime._bound_sync(second)  # noqa: SLF001
        go.set()
        binding.join(5)
        assert set(node.runtime._meshes) == {first}  # noqa: SLF001
        _sixty_four_more_fit(node)
        outside.close()
        node.runtime._start_missing_syncs()  # noqa: SLF001
        assert set(node.runtime._meshes) == set(spaces)  # noqa: SLF001
        for row in base:
            row.close()
    finally:
        node.close()


def test_two_reserved_spaces_that_bind_at_once_both_bind_when_there_is_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=71, native=wire)
    try:
        node.bind()
        first, second = _created_while_the_handlers_are_missing(node, wire, 2)
        assert node.runtime._open_node_queries()  # noqa: SLF001
        checked, go = _paused_bind(node, monkeypatch, first)
        binding = _bind_in_background(node, first)
        assert checked.wait(5)
        node.runtime._bound_sync(second)  # noqa: SLF001
        go.set()
        binding.join(5)
        assert set(node.runtime._meshes) == {first, second}  # noqa: SLF001
    finally:
        node.close()


def test_a_bind_without_reservation_keeps_its_place_while_it_subscribes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = sorted(seed(tmp_path.resolve(), 2))
    wire = _BlobHandlerRefused()
    node = Node(tmp_path.resolve(), declarations=71, native=wire)
    try:
        node.bind()
        assert node.runtime._meshes == {} and node.runtime._room_reserved == set()  # noqa: SLF001
        outside = node.transport.subscribe("outside/one", lambda _sample: None)
        wire.refusing = False
        assert node.runtime._open_node_queries()  # noqa: SLF001
        checked, go = _paused_bind(node, monkeypatch, first)
        binding = _bind_in_background(node, first)
        assert checked.wait(5)
        assert _create(node, "third") == spaces_full("x").code
        node.runtime._bound_sync(second)  # noqa: SLF001
        go.set()
        binding.join(5)
        assert set(node.runtime._meshes) == {first}  # noqa: SLF001
        _sixty_four_more_fit(node)
        outside.close()
    finally:
        node.close()
