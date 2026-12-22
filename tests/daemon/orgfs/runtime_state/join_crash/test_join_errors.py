# Decisions (phase F1, V defect 4, 2026-11-25):
# - A join tries every candidate holder; the error it raises is the most
#   informative one seen, not the last: a node-gate or membership refusal
#   from a holder that answered outranks any other sync error, which
#   outranks an offline holder, which outranks "no holder".  Holders are
#   tried in sorted order, so the offline holder here is tried last and is
#   what the old code reported.
"""Which error a join that failed on several holders reports."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.kernel import ipc_errors

from ..support import Peers


def test_a_node_gate_refusal_outranks_a_later_offline_holder(peers: Peers) -> None:
    owner = peers.add("node-a", "user:owner@example")
    member = peers.add("node-m", "user:member@example")
    offline = peers.add("node-z", "user:other@example")
    del peers.device_owners[owner.node_id]
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, member.author, "rw")
    owner.sync(space_id)
    peers.disconnect(offline)

    with pytest.raises(OrgFsError) as raised:
        member.fs.join(space_id)

    assert raised.value.code == "not-a-member"
    assert raised.value.details.get("reason") == "supplier-not-member"
    assert raised.value.details.get("supplier") == "node-a"
    assert str(raised.value).count("not-a-member") == 1


def test_an_offline_holder_outranks_no_holder(peers: Peers) -> None:
    owner = peers.add("node-a", "user:owner@example")
    member = peers.add("node-m", "user:member@example")
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, member.author, "rw")
    peers.disconnect(owner)

    with pytest.raises(OrgFsError) as raised:
        member.fs.join(space_id)

    assert (raised.value.code, raised.value.details.get("reason")) == ("not-a-member", "supplier-not-online")


@pytest.mark.parametrize("resident", [False, True])
def test_a_join_that_finds_the_transport_full_says_so(
    peers: Peers, monkeypatch: pytest.MonkeyPatch, resident: bool,
) -> None:
    owner = peers.add("node-owner", "user:owner")
    member = peers.add("node-member", "user:member")
    space = owner.fs.create_space("team").space_id
    owner.fs.invite(space, "user:member", "rw")
    runtime = member.runtime
    new_sync = OrgFsRuntime._new_sync  # noqa: SLF001

    def full(self, space_id, gate, *, node_level):
        if self is runtime and node_level is resident:
            raise RuntimeError("transport declaration capacity exhausted")
        return new_sync(self, space_id, gate, node_level=node_level)

    with monkeypatch.context() as patched:
        patched.setattr(OrgFsRuntime, "_new_sync", full)
        with pytest.raises(OrgFsError) as refused:
            member.fs.join(space)
        assert refused.value.code == ipc_errors.ORGFS_SPACES_FULL
        assert runtime._room_reserved == set()  # noqa: SLF001
        listed = [info.space_id for info in runtime.facade.spaces()]
        assert listed == ([space] if resident else [])
        if resident:
            assert runtime.status(space).sync_blocked == "registrations-full"
    member.fs.join(space)
    assert runtime.status(space).sync_blocked is None


@pytest.mark.parametrize("first", ["create", "join"])
def test_a_create_and_a_join_race_for_the_last_place(
    peers: Peers, monkeypatch: pytest.MonkeyPatch, first: str,
) -> None:
    owner = peers.add("node-owner", "user:owner")
    member = peers.add("node-member", "user:member")
    space = owner.fs.create_space("team").space_id
    owner.fs.invite(space, "user:member", "rw")
    runtime = member.runtime
    monkeypatch.setattr(runtime, "_registration_room", lambda: (900, 65 - len(runtime._meshes)))  # noqa: SLF001
    entered, release = threading.Event(), threading.Event()
    target, step = (
        (runtime.facade, "_write_new_space") if first == "create" else (runtime, "_fill_joined_space")
    )
    original = getattr(target, step)

    def paused(*args: Any) -> Any:
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(target, step, paused)
    calls = {"create": lambda: member.fs.create_space("own").space_id, "join": lambda: member.fs.join(space).space_id}
    outcomes: dict[str, str] = {}

    def run(name: str) -> None:
        try:
            outcomes[name] = calls[name]()
        except OrgFsError as error:
            outcomes[name] = error.code

    second = "join" if first == "create" else "create"
    winner, loser = (threading.Thread(target=run, args=(name,)) for name in (first, second))
    winner.start()
    try:
        assert entered.wait(10)
        loser.start()
        loser.join(0.2)
    finally:
        release.set()
        winner.join(10)
        loser.join(10)
    assert outcomes[second] == ipc_errors.ORGFS_SPACES_FULL
    assert [info.space_id for info in runtime.facade.spaces()] == [outcomes[first]]
    assert [path.name for path in runtime._spaces_root.iterdir()] == [outcomes[first]]  # noqa: SLF001
