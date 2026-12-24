"""Only the user's own active devices receive a content key."""

from __future__ import annotations

import base64
import json
import logging
import traceback

import pytest

from mobe.core.runtime.ports import TailnetError
from mobe.core.runtime.ports.interface import MoveChannelBroken, MoveRefusal, MoveRefused

from .support import ALICE, BOB, BOBS, DESKTOP, LAPTOP, OPERATION, PHONE, KeyBox, connected, device, roster, row


def test_own_device_is_confirmed_with_its_roster_keys() -> None:
    found = device(LAPTOP, KeyBox()).check(DESKTOP)
    assert (found.device_id, found.uid) == (DESKTOP, ALICE)
    assert (found.master_public, found.server_public) == ("master-desktop", "server-desktop")
    assert (found.local_device_id, found.local_master_public) == (LAPTOP, "master-laptop")


@pytest.mark.parametrize(("target", "state", "reason"), [
    (DESKTOP, {"uid": None, "views": ()}, MoveRefusal.NOT_SIGNED_IN),
    (DESKTOP, {"in_organisation": False, "views": ()}, MoveRefusal.NO_ORGANISATION),
    (DESKTOP, {"complete": False, "views": ()}, MoveRefusal.AUTHORITY_UNREACHABLE),
    ("unknown", {"complete": False}, MoveRefusal.AUTHORITY_UNREACHABLE),
    (LAPTOP, {}, MoveRefusal.THIS_DEVICE),
    (BOBS, {}, MoveRefusal.NOT_YOUR_DEVICE),
    ("unknown", {}, MoveRefusal.NOT_YOUR_DEVICE),
    ("old", {"removed": frozenset({"old"})}, MoveRefusal.DEVICE_REMOVED),
])
def test_each_refusal_has_its_reason_and_seals_nothing(target, state, reason) -> None:
    box = KeyBox()
    moves = device(LAPTOP, box, **state)
    for attempt in (lambda: moves.check(target), lambda: moves.offer(OPERATION, target)):
        with pytest.raises(MoveRefused) as caught:
            attempt()
        assert caught.value.reason is reason
        assert ";" in str(caught.value)
    assert box.sealed == []


def test_device_is_found_although_another_organisation_does_not_answer() -> None:
    assert device(LAPTOP, KeyBox(), complete=False).check(DESKTOP).device_id == DESKTOP


def test_a_roster_without_this_device_confirms_nothing() -> None:
    view = roster(rows=(row(DESKTOP), row(BOBS, BOB)))
    with pytest.raises(MoveRefused):
        device(LAPTOP, KeyBox(), view=view).check(DESKTOP)


@pytest.mark.parametrize(("code", "reason"), [
    ("PEER_UPGRADE_REQUIRED", MoveRefusal.UPGRADE_NEEDED), ("BAD_REQUEST", MoveRefusal.AUTHORITY_UNREACHABLE),
])
def test_offer_reports_why_the_sidecar_refused(code, reason) -> None:
    box = KeyBox()
    box.failure = TailnetError("private", code=code)
    with pytest.raises(MoveRefused) as caught:
        device(LAPTOP, box).offer(OPERATION, DESKTOP)
    assert caught.value.reason is reason
    assert caught.value.__context__ is None and "private" not in str(caught.value)


def test_accept_reports_an_old_sidecar() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    box.failure = TailnetError("old", code="PEER_UPGRADE_REQUIRED")
    with pytest.raises(MoveRefused) as caught:
        device(DESKTOP, box).accept(OPERATION, offer)
    assert caught.value.reason is MoveRefusal.UPGRADE_NEEDED


def test_the_key_is_bound_to_the_operation_and_both_devices() -> None:
    box = KeyBox()
    device(LAPTOP, box).offer(OPERATION, DESKTOP)
    device(LAPTOP, box).offer(OPERATION, DESKTOP)
    first, second = box.sealed
    assert first["payload"] != second["payload"]
    binding = first["binding"]
    assert binding["messageId"] == binding["conversationId"] == OPERATION
    assert (binding["senderUid"], binding["recipientUid"]) == (ALICE, ALICE)
    assert (binding["senderDeviceId"], binding["recipientDeviceId"]) == (LAPTOP, DESKTOP)
    assert (first["peerMasterPublic"], first["peerServerPublic"]) == ("master-desktop", "server-desktop")


def test_another_device_cannot_accept_the_offer() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    with pytest.raises(MoveChannelBroken):
        device(PHONE, box).accept(OPERATION, offer)


def test_the_offer_does_not_open_for_another_operation() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    with pytest.raises(MoveChannelBroken):
        device(DESKTOP, box).accept("operation-2", offer)


def test_the_target_checks_the_source_in_its_own_roster() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    view = roster(rows=(row(LAPTOP, BOB), row(DESKTOP)))
    with pytest.raises(MoveRefused) as caught:
        device(DESKTOP, box, view=view).accept(OPERATION, offer)
    assert caught.value.reason is MoveRefusal.NOT_YOUR_DEVICE
    with pytest.raises(MoveChannelBroken):
        device(DESKTOP, box, view=roster(revision="b" * 64)).accept(OPERATION, offer)


@pytest.mark.parametrize("field", [
    "senderUid", "recipientUid", "senderDeviceId", "recipientDeviceId", "messageId", "conversationId", "digest",
])
def test_an_opened_key_with_another_binding_is_refused(field) -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    box.sealed[0]["binding"] = {**box.sealed[0]["binding"], field: "other"}
    with pytest.raises(MoveChannelBroken):
        device(DESKTOP, box).accept(OPERATION, offer)


def test_the_source_is_looked_up_only_in_the_organisation_of_the_offer() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    both = (roster("other"), roster())
    assert device(DESKTOP, box, views=both).accept(OPERATION, offer).peer.space_id == "space"
    with pytest.raises(MoveRefused):
        device(DESKTOP, box, views=both[:1]).accept("operation-2", offer)


def test_malformed_offers_are_refused() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    frame = json.loads(offer)
    changed = [
        {**frame, "v": 2}, {**frame, "owner": "alice"}, {**frame, "revision": ""}, {**frame, "ciphertext": None},
        {key: value for key, value in frame.items() if key != "revision"}, [], "text",
    ]
    for bad in [b"", b"\xff", b"{", b"[" * 10_000, b" " * 20_000 + offer, *(json.dumps(item).encode() for item in changed)]:
        with pytest.raises(MoveChannelBroken):
            device(DESKTOP, box).accept(OPERATION, bad)


def test_key_bytes_appear_in_no_wire_log_repr_or_error(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    box = KeyBox()
    source, target = connected(box=box)
    payload = box.sealed[0]["payload"]
    key = base64.urlsafe_b64decode(payload + "=")
    assert len(key) == 32
    wire = source.seal("file", b"content", last=True)
    block = target.open(wire)
    texts = [repr(item) for item in (source, target, block, source.peer, target.peer, device(LAPTOP, box))]
    with pytest.raises(MoveChannelBroken) as broken:
        target.open(wire)
    offer, _other = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    box.sealed[1]["binding"] = {}
    with pytest.raises(MoveChannelBroken) as refused:
        device(DESKTOP, box).accept(OPERATION, offer)
    texts += ["".join(traceback.format_exception(error.value)) + repr(error.value) for error in (broken, refused)]
    texts.append(caplog.text)
    second = base64.urlsafe_b64decode(box.sealed[1]["payload"] + "=")
    for value in (key, second):
        standard = base64.b64encode(value).decode().rstrip("=")
        urlsafe = base64.urlsafe_b64encode(value).decode().rstrip("=")
        for text in texts:
            assert not any(form in text for form in (value.hex(), standard, urlsafe, repr(value)[2:-1]))
        assert value not in wire + offer and urlsafe.encode() not in wire + offer
    assert "content" not in "".join(texts)
