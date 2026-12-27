from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from .support import (
    ADAPTER, OPERATION, OTHER_DEVICE, OTHER_OWNER, OWNER, ROOT, SOURCE, TARGET, KeyBox, device, endpoint, port, roster,
    row, snapshot,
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


def test_adapter_does_not_import_runtime_port_implementation() -> None:
    directory = ROOT.joinpath("src", *ADAPTER.split("."))
    assert directory.is_dir(), "B3a requires the approved adapter package"
    for filename in ("__init__.py", "devices.py", "channel.py"):
        path = directory / filename
        assert path.is_file(), f"B3a requires {filename} in the adapter package"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                module = node.module or ""
                assert not module.startswith("mobe.core.runtime.ports.device_move")
                if module == "mobe.core.runtime.ports":
                    assert all(alias.name != "device_move" for alias in node.names)
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("mobe.core.runtime.ports.device_move") for alias in node.names)
