"""Too many spaces are refused or left out, and the daemon still starts (#1808, O1)."""

from __future__ import annotations

from pathlib import Path
import threading

import pytest

from mobe.core.app.application.messaging import orgfs_binding
from mobe.core.domain.cells.kinds.org.network.ipc import _translate
from mobe.core.edge.adapters.storage.replicated_spaces.composition.binding import spaces_full
from mobe.core.edge.adapters.transport.transport import session_actor
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.kernel import ipc_errors

from .support import Node, seed

ROOM_FOR_THREE = 64 + 5 + 3


def _bound(node: Node) -> set[str]:
    return set(node.runtime._meshes)  # noqa: SLF001 - the bound spaces


def test_creation_is_refused_before_the_transport_is_full_and_the_restart_works(tmp_path: Path) -> None:
    node = Node(tmp_path, declarations=100)
    created: list[str] = []
    try:
        node.bind()
        with pytest.raises(OrgFsError) as refused:
            for index in range(50):
                created.append(node.create(f"space-{index}"))
                assert node.runtime._mesh(created[-1]) is not None  # noqa: SLF001
        assert refused.value.code == ipc_errors.ORGFS_SPACES_FULL
        assert len(created) == 100 - 64 - 5
        assert len(list((tmp_path / "orgfs" / "spaces").iterdir())) == len(created)
        for index in range(64):
            node.transport.subscribe(f"other/{index}", lambda _sample: None)
    finally:
        node.close()
    again = Node(tmp_path, declarations=100)
    try:
        again.bind()
        assert _bound(again) == set(created)
    finally:
        again.close()


def test_startup_leaves_room_for_the_rest_of_the_daemon(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 10)
    node = Node(tmp_path, declarations=ROOM_FOR_THREE)
    try:
        node.bind()
        bound = _bound(node)
        assert len(bound) == 3
        for index in range(64):
            node.transport.subscribe(f"other/{index}", lambda _sample: None)
        assert node.native.announces == [sorted(bound)]
        left = set(spaces) - bound
        logged = [fields["spaceId"] for fields in node.events("orgfs.sync.not-bound")]
        assert sorted(logged) == sorted(left)
        assert {node.runtime.status(space).sync_blocked for space in left} == {"registrations-full"}
        assert {node.runtime.status(space).sync_blocked for space in bound} == {None}
        for space in left:
            node.runtime.facade.write_text(space, "a.md", "still writable")
    finally:
        node.close()


def test_a_maintenance_retry_without_room_is_silent_and_a_later_binding_is_announced(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 10)
    node = Node(tmp_path, declarations=ROOM_FOR_THREE)
    try:
        node.bind()
        node.timers.fire()
        lines, announces = len(node.log), len(node.native.announces)
        for now in (1.0, 2.0, 3.0):
            node.runtime._maintain_spaces(now)  # noqa: SLF001 - one due maintenance tick
        assert (len(node.log), len(node.native.announces)) == (lines, announces)
        node.runtime._registration_room = lambda: (1000, 500)  # noqa: SLF001 - other registrations closed
        node.transport._declaration_capacity = 1024  # noqa: SLF001
        node.runtime._maintain_spaces(4.0)  # noqa: SLF001
        node.timers.fire()
        assert _bound(node) == set(spaces)
        assert node.native.announces[-1] == sorted(spaces)
        assert node.runtime.status(spaces[-1]).sync_blocked is None
    finally:
        node.close()


def test_named_spaces_are_bound_first(tmp_path: Path) -> None:
    spaces = seed(tmp_path, 10)
    first = (spaces[9], spaces[7])
    node = Node(tmp_path, declarations=ROOM_FOR_THREE)
    try:
        node.bind(bind_first=lambda: first)
        assert set(first) <= _bound(node)
    finally:
        node.close()


def test_one_space_that_cannot_be_bound_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spaces = seed(tmp_path, 3)
    subscribe = TransportSessionAuthority.subscribe

    def fail_for_one(transport: TransportSessionAuthority, key: str, callback: object):
        if key.endswith(spaces[1]):
            raise RuntimeError("refused by the transport")
        return subscribe(transport, key, callback)

    monkeypatch.setattr(TransportSessionAuthority, "subscribe", fail_for_one)
    node = Node(tmp_path)
    try:
        node.bind()
        assert _bound(node) == {spaces[0], spaces[2]}
        assert node.runtime.status(spaces[1]).sync_blocked == "bind-failed"
        assert node.native.announces == [sorted((spaces[0], spaces[2]))]
        node.runtime._maintain_spaces(1.0)  # noqa: SLF001
        assert len(node.events("orgfs.sync.not-bound")) == 1
    finally:
        node.close()


def test_the_callback_limit_counts_too(tmp_path: Path) -> None:
    node = Node(tmp_path)
    try:
        node.bind(holder_candidates=lambda: ("node-b",))
        node.runtime._registration_room = lambda: (900, 63)  # noqa: SLF001
        with pytest.raises(OrgFsError) as refused:
            node.create("one more")
        assert refused.value.code == ipc_errors.ORGFS_SPACES_FULL
        with pytest.raises(OrgFsError) as joined:
            node.runtime.join("11111111-1111-4111-8111-111111111111")
        assert joined.value.code == ipc_errors.ORGFS_SPACES_FULL
        assert not (tmp_path / "orgfs" / "spaces").exists() or not list((tmp_path / "orgfs" / "spaces").iterdir())
    finally:
        node.close()


def test_two_creations_with_room_for_one_refuse_the_second(tmp_path: Path) -> None:
    node = Node(tmp_path)
    try:
        node.bind()
        node.runtime._registration_room = lambda: (1000, 65)  # noqa: SLF001
        gate = threading.Barrier(2)
        outcomes: list[str] = []

        def create(name: str) -> None:
            gate.wait(5)
            try:
                node.create(name)
                outcomes.append("created")
            except OrgFsError as error:
                outcomes.append(error.code)

        workers = [threading.Thread(target=create, args=(name,)) for name in ("one", "two")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
        assert sorted(outcomes) == sorted(["created", ipc_errors.ORGFS_SPACES_FULL])
        assert len(node.runtime.facade.spaces()) == 1
    finally:
        node.close()


def test_a_declaration_that_finds_the_transport_full_is_reported_as_full(tmp_path: Path) -> None:
    node = Node(tmp_path, declarations=7)
    try:
        node.bind()
        node.runtime._registration_room = lambda: (1000, 500)  # noqa: SLF001 - a check that saw room
        spaces = [node.create(f"space-{index}") for index in range(4)]
        bound = [space for space in spaces if node.runtime._bound_sync(space) is not None]  # noqa: SLF001
        left = set(spaces) - set(bound)
        assert bound and left
        assert {node.runtime.status(space).sync_blocked for space in left} == {"registrations-full"}
        assert {info.space_id for info in node.runtime.facade.spaces()} == set(spaces)
    finally:
        node.close()


def test_the_limits_are_those_of_the_transport_authority() -> None:
    assert orgfs_binding.TRANSPORT_DECLARATIONS == session_actor.DEFAULT_DECLARATION_CAPACITY
    assert (
        orgfs_binding.TRANSPORT_CALLBACK_REGISTRATIONS
        == session_actor.DEFAULT_CALLBACK_REGISTRATION_CAPACITY
    )


@pytest.mark.parametrize("method", ["org.create", "org.join", "org.repair", "orgfs.create", "orgfs.join"])
def test_every_request_that_makes_a_space_declares_the_refusal(method: str) -> None:
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    refusal = _translate(spaces_full("11111111-1111-4111-8111-111111111111"))
    assert refusal.code == "ORGFS_SPACES_FULL"
    METHOD_REGISTRY._check_declared_error(binding, refusal)  # noqa: SLF001 - what invoke checks
