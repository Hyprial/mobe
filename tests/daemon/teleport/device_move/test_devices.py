from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from inspect import signature
import json
from threading import Barrier
from typing import get_type_hints

import pytest

from .support import (
    OPERATION, OTHER_DEVICE, OTHER_OWNER, OWNER, SOURCE, TARGET, KeyBox, adapter, device, endpoint, port, roster, row,
    snapshot,
)


def test_both_ends_confirm_the_same_account_and_roster() -> None:
    box = KeyBox()
    source_reads, target_reads = [], []

    def read_source(space_id=None):
        source_reads.append(space_id)
        return snapshot(SOURCE, complete=False)

    def read_target(space_id=None):
        target_reads.append(space_id)
        return snapshot(TARGET, views=(roster(space="other-space"), roster()))

    source = device(box, read_source)
    peer = source.check(TARGET)
    assert (peer.device_id, peer.uid, peer.local_device_id) == (TARGET, OWNER, SOURCE)
    assert (peer.master_public, peer.server_public) == (f"master-{TARGET}", f"server-{TARGET}")
    offer, source_end = source.offer(OPERATION, TARGET)
    target_end = device(box, read_target).accept(OPERATION, offer)
    try:
        assert source_reads == [None, None]
        assert target_reads == [peer.space_id]
        assert target_end.peer.device_id == SOURCE
        assert target_end.peer.local_device_id == TARGET
        assert target_end.peer.space_id == source_end.peer.space_id == peer.space_id
        sealed, = box.sealed
        opened, = box.opened
        assert sealed["peerDeviceId"] == TARGET
        assert opened["peerDeviceId"] == SOURCE
        binding = sealed["binding"]
        assert (binding["senderUid"], binding["recipientUid"]) == (OWNER, OWNER)
        assert (binding["senderDeviceId"], binding["recipientDeviceId"]) == (SOURCE, TARGET)
        assert (binding["messageId"], binding["conversationId"]) == (OPERATION, OPERATION)
        assert (sealed["revision"], sealed["tailnetRevision"]) == (peer.revision, peer.tailnet_revision)
        assert sealed["payload"].encode() not in offer
    finally:
        source_end.close()
        target_end.close()


@pytest.mark.parametrize(("candidate", "state", "reason"), [
    (TARGET, {"uid": None, "views": ()}, "not-signed-in"),
    (TARGET, {"in_organisation": False, "views": ()}, "no-organisation"),
    (SOURCE, {}, "this-device"),
    (TARGET, {"complete": False, "views": ()}, "authority-unreachable"),
    (TARGET, {"removed": frozenset({TARGET}), "views": ()}, "device-removed"),
    (TARGET, {"views": (roster(members=(row(SOURCE), row(TARGET, OTHER_OWNER))),)}, "not-your-device"),
    (TARGET, {"views": (roster(members=(row(TARGET),)),)}, "not-your-device"),
])
def test_check_and_offer_give_the_refusal_without_sealing(candidate, state, reason) -> None:
    box = KeyBox()
    moves = endpoint(SOURCE, box, **state)
    boundary = port()
    for check in (lambda: moves.check(candidate), lambda: moves.offer(OPERATION, candidate)):
        with pytest.raises(boundary.MoveRefused) as refusal:
            check()
        assert refusal.value.reason is boundary.MoveRefusal(reason)
    assert not box.sealed


def test_offer_checks_again_after_revocation() -> None:
    box = KeyBox()
    state = snapshot(SOURCE)
    moves = device(box, lambda _space=None: state)
    assert moves.check(TARGET).device_id == TARGET
    state = snapshot(SOURCE, views=(), removed=frozenset({TARGET}))
    boundary = port()
    with pytest.raises(boundary.MoveRefused) as refusal:
        moves.offer(OPERATION, TARGET)
    assert refusal.value.reason is boundary.MoveRefusal.DEVICE_REMOVED
    assert not box.sealed


def test_accept_checks_the_source_in_its_own_roster_before_opening_a_key() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    state = roster(members=(row(SOURCE, OTHER_OWNER), row(TARGET)))
    boundary = port()
    try:
        with pytest.raises(boundary.MoveRefused) as refusal:
            endpoint(TARGET, box, views=(state,)).accept(OPERATION, offer)
        assert refusal.value.reason is boundary.MoveRefusal.NOT_YOUR_DEVICE
        assert not box.opened
    finally:
        source.close()


@pytest.mark.parametrize(("device_id", "operation_id", "view"), [
    (OTHER_DEVICE, OPERATION, roster()),
    (TARGET, "other-operation", roster()),
    (TARGET, OPERATION, roster(revision="b" * 64)),
    (TARGET, OPERATION, roster(tailnet_revision=5)),
])
def test_offer_is_bound_to_its_device_operation_and_roster(device_id, operation_id, view) -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    try:
        with pytest.raises(port().MoveChannelBroken):
            endpoint(device_id, box, views=(view,)).accept(operation_id, offer)
    finally:
        source.close()


def test_device_missing_from_the_offered_space_is_refused() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    try:
        with pytest.raises(port().MoveRefused):
            endpoint(TARGET, box, views=(roster(space="other-space"),)).accept(OPERATION, offer)
        assert not box.opened
    finally:
        source.close()


@pytest.mark.parametrize("version", [2, True, 1.0])
def test_offer_version_is_validated_before_opening(version) -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    try:
        changed = json.dumps({**json.loads(offer), "v": version}).encode()
        with pytest.raises(port().MoveChannelBroken):
            endpoint(TARGET, box).accept(OPERATION, changed)
        assert not box.opened
    finally:
        source.close()


@pytest.mark.parametrize("offer", [b"", b"{", b"\xff", b"[" * 20_000, b"{}"])
def test_malformed_or_oversized_offer_is_never_opened(offer) -> None:
    box = KeyBox()
    with pytest.raises(port().MoveChannelBroken):
        endpoint(TARGET, box).accept(OPERATION, offer)
    assert not box.opened


def test_old_peer_is_reported_without_the_envelope_error_text() -> None:
    from mobe.core.runtime.ports import TailnetError

    box = KeyBox()
    source = endpoint(SOURCE, box)
    offer, source_end = source.offer(OPERATION, TARGET)
    box.failure = TailnetError("synthetic-private-detail", code="PEER_UPGRADE_REQUIRED")
    boundary = port()
    try:
        for move in (lambda: source.offer(OPERATION, TARGET), lambda: endpoint(TARGET, box).accept(OPERATION, offer)):
            with pytest.raises(boundary.MoveRefused) as refusal:
                move()
            assert refusal.value.reason is boundary.MoveRefusal.UPGRADE_NEEDED
            assert "synthetic-private-detail" not in str(refusal.value)
            assert refusal.value.__context__ is None
    finally:
        source_end.close()


def test_concurrent_accept_creates_one_live_target_channel() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    moves = endpoint(TARGET, box)
    boundary = port()
    start = Barrier(2, timeout=5)

    def accept():
        start.wait()
        try:
            return moves.accept(OPERATION, offer)
        except boundary.MoveChannelBroken:
            return None

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = [executor.submit(accept) for _ in range(2)]
            results = [item.result(timeout=5) for item in pending]
        live = [result for result in results if result is not None]
        try:
            assert len(live) == 1
            assert live[0].open(source.seal("prepare", b"", last=True)).kind == "prepare"
        finally:
            for channel in live:
                channel.close()
    finally:
        source.close()


def assert_port_interface(protocol: type, instance: object) -> None:
    implementation = type(instance)
    for name, expected in vars(protocol).items():
        if name.startswith("_"):
            continue
        assert name in vars(implementation), f"{implementation.__name__} must implement {protocol.__name__}.{name}"
        actual = vars(implementation)[name]
        if isinstance(expected, property):
            assert isinstance(actual, property), name
            expected, actual = expected.fget, actual.fget
        assert signature(actual, eval_str=True) == signature(expected, eval_str=True), name
    for name, annotation in get_type_hints(protocol).items():
        if not name.startswith("_"):
            assert isinstance(getattr(instance, name), annotation), name


def assert_port_values(protocol: type, result: object, **expected: object) -> None:
    annotations = get_type_hints(protocol)
    for name, member in vars(protocol).items():
        if not name.startswith("_") and isinstance(member, property):
            assert member.fget is not None, name
            annotations[name] = get_type_hints(member.fget)["return"]
    assert set(expected) == {name for name in annotations if not name.startswith("_")}
    for name, value in expected.items():
        actual = getattr(result, name)
        assert isinstance(actual, annotations[name]), name
        assert type(actual) is type(value) and actual == value, name


def assert_peer_values(protocol: type, peer: object, *, local: str, remote: str) -> None:
    view = roster()
    assert_port_values(
        protocol, peer, device_id=remote, uid=OWNER, master_public=f"master-{remote}", server_public=f"server-{remote}",
        space_id=view["spaceId"], tailnet_id=view["tailnetId"], revision=view["revision"],
        tailnet_revision=view["tailnetRevision"], local_device_id=local, local_master_public=f"master-{local}",
        local_server_public=f"server-{local}",
    )


def test_adapter_follows_the_public_move_port_and_channel_contracts() -> None:
    boundary = port()
    assert adapter().__all__ == ["DeviceMoves"]
    box = KeyBox()
    moves = endpoint(SOURCE, box)
    assert_port_interface(boundary.DeviceMovePort, moves)
    assert_peer_values(boundary.OwnDevice, moves.check(TARGET), local=SOURCE, remote=TARGET)
    offered = moves.offer(OPERATION, TARGET)
    assert isinstance(offered, tuple)
    offer, source = offered
    with ExitStack() as channels:
        channels.callback(source.close)
        assert isinstance(offer, bytes) and offer
        target = endpoint(TARGET, box).accept(OPERATION, offer)
        channels.callback(target.close)
        for channel in (source, target):
            assert_port_interface(boundary.MoveChannel, channel)
        assert_peer_values(boundary.OwnDevice, source.peer, local=SOURCE, remote=TARGET)
        assert_peer_values(boundary.OwnDevice, target.peer, local=TARGET, remote=SOURCE)
        request = source.seal("prepare", b"synthetic request", last=True)
        assert isinstance(request, bytes) and request
        assert_port_values(boundary.MoveBlock, target.open(request), kind="prepare", data=b"synthetic request", last=True)
        reply = target.seal("ready", b"synthetic reply", last=True)
        assert isinstance(reply, bytes) and reply
        assert_port_values(boundary.MoveBlock, source.open_reply([reply]), kind="ready", data=b"synthetic reply", last=True)
        target.open(source.seal("file", b"synthetic content", last=True))
        assert target.finish() is None
        source.open(target.seal("received", b"synthetic follow-up", last=True))
        assert source.finish() is None
        assert source.close() is None
        assert target.close() is None
