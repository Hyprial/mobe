"""A new invitation of the same managing device at another address (#2699).

With the address notice on, the new invitation continues a join that never finished and
is accepted by a member that recorded the earlier address. Every other difference is
still another device. With it off, nothing changes.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.org_directory.tailnet_invite import validate_tailnet_invite
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.tailnet import (
    TailnetService,
    read_degraded_redemption,
    receipt_path,
    record_degraded_redemption,
)
from mobe.core.edge.services.tailnet.lifecycle.join import confirm_invitation
from mobe.core.edge.services.tailnet.maintenance import tailnet_settings
from mobe.core.edge.services.tailnet.receipts import read_receipt
from mobe.core.runtime.ports import InviteGrant, Op, RedeemInvite, Scope, TailnetError
from mobe.kernel.impl.contracts.channels.forwarding import ADDRESS_NOTICE_ENV

from .support import StoreOnlySidecarDouble, synth_key

ORG = "space-root"
OTHER_FIELDS = {
    "owner": "carol",
    "deviceId": "node-z",
    "masterPublic": synth_key("other-master"),
    "serverPublic": synth_key("other-server"),
    "controlPort": 7449,
}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(ADDRESS_NOTICE_ENV, "1")


@pytest.fixture
def org(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(ADDRESS_NOTICE_ENV, raising=False)
    manager = StoreOnlySidecarDouble(owner="alice", device_id="node-a")
    manager.seed(ORG)
    peer = manager.for_peer(owner="bob", device_id="node-b")
    issuing = TailnetService(home=tmp_path / "alice", rpc=manager.membership_request, keys=manager.key_port())
    home = tmp_path / "bob"
    joining = TailnetService(home=home, rpc=peer.membership_request, keys=peer.key_port())
    target = joining.bind(Scope(local_scope_id=ORG))

    def invite(operation, **changes):
        grant = InviteGrant(space_id=ORG, expires_at_ms=manager.now_ms + 600_000)
        issued = issuing.invite(issuing.bind(Scope(local_scope_id=ORG)), grant, Op(operation_id=operation)).to_dict()["invite"]
        if changes:
            issued = issued | {"addressChanged": True, "authority": issued["authority"] | changes}
            manager.tailnets[ORG]["invites"][issued["inviteId"]]["invite"] = deepcopy(issued)
        return issued

    def join(link, operation):
        return joining.join(target, RedeemInvite(invite=link), Op(operation_id=operation))

    def files():
        return (home / "settings.json").read_bytes(), receipt_path(home, ORG).read_bytes()

    def confirm(link, **changes):
        calls = []

        def request(name, params, *, deadline):
            calls.append((name, params))
            answer = {"tailnetId": ORG, "authority": link["authority"], "deviceId": "node-b", "revision": 2}
            return answer | changes

        try:
            confirm_invitation(home, target, link, "a" * 64, "proof", Op(operation_id="confirm"), SimpleNamespace(request=request))
        except ForwardingSidecarError as error:
            return error.code, len(calls)
        return None, len(calls)

    return SimpleNamespace(
        home=home, peer=peer, invite=invite, join=join, files=files, confirm=confirm,
        pin=lambda: tailnet_settings(home)["authorities"][ORG],
        receipt=lambda: read_receipt(home, ORG),
    )


def unfinished(org):
    first = org.invite("first")
    org.peer.fail_once["invite-redeem"] = "AUTHORITY_UNREACHABLE"
    with pytest.raises(TailnetError) as error:
        org.join(first, "join-first")
    assert error.value.code == "AUTHORITY_UNREACHABLE"
    assert org.receipt()["state"] == "pending"
    record_degraded_redemption(org.home, tailnet_id=ORG, invite_id=first["inviteId"], code="AUTHORITY_UNREACHABLE", error="away")
    return first


def test_a_new_invitation_continues_a_join_that_never_finished(org, on):
    unfinished(org)
    second = org.invite("second", address="addr-new")
    assert org.join(second, "join-second").redeemed is True
    assert org.pin() == second["authority"]
    receipt = org.receipt()
    assert (receipt["state"], receipt["params"]["authority"]) == ("complete", second["authority"])
    assert receipt["redemption"]["invite"] == second
    assert read_degraded_redemption(org.home) is None


def test_a_member_keeps_the_recorded_address(org, on):
    first = org.invite("first")
    org.join(first, "join-first")
    second = org.invite("second", address="addr-new")
    assert org.join(second, "join-second").redeemed is True
    assert org.pin() == first["authority"]
    assert org.receipt()["params"]["authority"] == first["authority"]
    assert org.receipt()["redemption"]["invite"] == second


@pytest.mark.parametrize("finished", [False, True])
@pytest.mark.parametrize("field", OTHER_FIELDS)
def test_another_device_is_refused_as_before(org, on, finished, field):
    org.join(org.invite("first"), "join-first") if finished else unfinished(org)
    before, calls = org.files(), len(org.peer.calls)
    other = org.invite("second", address="addr-new", **{field: OTHER_FIELDS[field]})
    with pytest.raises(TailnetError) as error:
        org.join(other, "join-second")
    assert error.value.code == "AUTHORITY_PIN_MISMATCH"
    assert "invite-redeem" not in [name for name, _ in org.peer.calls[calls:]]
    assert org.confirm(other) == ("INVITE_INVALID", 0)
    assert org.files() == before


@pytest.mark.parametrize("finished", [False, True])
def test_without_the_notice_another_address_is_refused_as_before(org, finished):
    org.join(org.invite("first"), "join-first") if finished else unfinished(org)
    before = org.files()
    second = org.invite("second", address="addr-new")
    with pytest.raises(TailnetError) as error:
        org.join(second, "join-second")
    assert error.value.code == "AUTHORITY_PIN_MISMATCH"
    assert org.confirm(second) == ("INVITE_INVALID", 0)
    assert org.files() == before


def test_a_confirmed_invitation_continues_a_join_that_never_finished(org, on):
    first = unfinished(org)
    second = org.invite("second", address="addr-new")
    assert org.confirm(second, authority=first["authority"]) == (None, 1)
    assert org.pin() == second["authority"]
    receipt = org.receipt()
    assert (receipt["state"], receipt["params"]["authority"]) == ("complete", second["authority"])
    assert "redemption" not in receipt
    assert read_degraded_redemption(org.home) is None


def test_a_confirmed_invitation_leaves_the_records_of_a_member(org, on):
    first = org.invite("first")
    org.join(first, "join-first")
    before = org.files()
    second = org.invite("second", address="addr-new")
    assert org.confirm(second, authority=first["authority"]) == (None, 1)
    assert org.pin() == first["authority"]
    assert org.files()[1] == before[1]


def test_a_confirmation_from_another_device_changes_nothing(org, on):
    unfinished(org)
    before = org.files()
    second = org.invite("second", address="addr-new")
    other = second["authority"] | {"serverPublic": synth_key("other-server")}
    assert org.confirm(second, authority=other) == ("INVALID_STATUS", 1)
    assert org.files() == before


def link(**changes):
    return {
        "version": 3, "tailnetId": ORG, "inviteId": "one", "token": "t" * 43, "expiresAtMs": 1,
        "authority": {"owner": "alice", "deviceId": "node-a", "masterPublic": synth_key("m"), "serverPublic": synth_key("s"),
                      "address": "addr", "controlPort": 7448},
    } | changes


def test_only_a_version_with_the_notice_reads_a_marked_invitation(monkeypatch):
    marked = link(addressChanged=True)
    monkeypatch.delenv(ADDRESS_NOTICE_ENV, raising=False)
    assert validate_tailnet_invite(link(), space_id=ORG) == link()
    with pytest.raises(ValueError, match="fields are invalid"):
        validate_tailnet_invite(marked, space_id=ORG)
    monkeypatch.setenv(ADDRESS_NOTICE_ENV, "1")
    assert validate_tailnet_invite(marked, space_id=ORG) == marked
    assert validate_tailnet_invite(link(), space_id=ORG) == link()


@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_the_mark_has_one_value(on, value):
    with pytest.raises(ValueError, match="fields are invalid"):
        validate_tailnet_invite(link(addressChanged=value), space_id=ORG)
