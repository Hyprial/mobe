"""One-use device admission requires a signed request and the original invitation."""

from dataclasses import replace
import json

import pytest

from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
from mobe.core.domain.cells.kinds.org.network.request.invitations import ledger
from mobe.core.domain.cells.kinds.org.network.request.invitations import (
    MAX_AGE_MS, AccountInvitation, invitation_box, open_invitation, register_invitation, resolve_proof,
)
from mobe.core.domain.cells.kinds.org.network.request.invitations.polling import (
    PollTarget, has_active_invitations,
)
from mobe.core.domain.cells.kinds.org.network.request.store import MailboxStoreError, mailbox_space_lock
from mobe.kernel import inspect_private_file
from tests.daemon.org.network.request_mailbox.test_mailbox_worker_and_idempotency import (
    BOB_PUB, BOB_SUB, BOB_USER, CAROL_PUB, ISSUER, NOW_MS, _verified,
)

ORG = "75ba4665-06d6-46df-904d-51cfcc5d94eb"
PIN = "nodekey:" + "d4" * 32
ADDRESS = OrgAddressV2(ORG, ISSUER, "mbx-invite", PIN)
UNTIL = NOW_MS + 120_000


def invite(tmp_path):
    ticket = AccountInvitation.create(ADDRESS, UNTIL)
    with mailbox_space_lock(tmp_path, ORG):
        register_invitation(tmp_path, ticket, tailnet_id=ORG, now_ms=NOW_MS)
    return ticket


def test_only_canonical_links_and_no_secret_on_disk_or_in_repr(tmp_path):
    ticket = invite(tmp_path)
    for value in [ticket.link, ticket.code, ticket.link.partition("#")[2], f" '{ticket.link}' "]:
        assert open_invitation(value) == ticket
    for value in [ticket.link + "=", ticket.link + "#", "v4.", ticket.code[:-64],
                  "mobe://join#v4.A", ticket.link.replace("#", "?"), ticket.code + " " + ticket.code]:
        with pytest.raises(ValueError):
            open_invitation(value)
    assert ticket.link not in repr(ticket)
    files = list(tmp_path.rglob("*.json"))
    assert files
    for path in files:
        inspect_private_file(path)
        text = path.read_text()
        assert ticket.link not in text and ticket.secret.hex() not in text
        assert ticket.code not in text and isinstance(json.loads(text), dict)


def proof(ticket, request_id="first", **fields):
    args = dict(sub=BOB_SUB, preferred_username=BOB_USER, device_public_key=BOB_PUB)
    args.update(fields)
    signed_nonce = ticket.nonce(args["sub"], args["preferred_username"], args["device_public_key"])
    assert len(signed_nonce) == 22 and "=" not in signed_nonce
    return _verified(request_id, mailbox_id=ADDRESS.mailbox_id, nonce=signed_nonce, **args)


def resolve(tmp_path, signed, *, consume=False, now=NOW_MS, tailnet_id=ORG):
    with mailbox_space_lock(tmp_path, ORG):
        return resolve_proof(tmp_path, ORG, tailnet_id, signed, now_ms=now, reserve=consume)


def test_eligible_request_reserves_once_across_reopen_and_other_devices(tmp_path):
    ticket = invite(tmp_path)
    first = proof(ticket)
    other = proof(ticket, "second", device_public_key=CAROL_PUB)
    assert first.nonce != other.nonce
    assert resolve(tmp_path, first) == UNTIL
    assert resolve(tmp_path, other) == UNTIL
    assert resolve(tmp_path, first, consume=True) == UNTIL
    assert resolve(tmp_path, first, consume=True) == UNTIL
    for attempt in [other, replace(first, request_id="another"), proof(ticket, "first", sub="different")]:
        assert resolve(tmp_path, attempt, consume=True) == "INVITE_CONSUMED"
    new_ticket = invite(tmp_path)
    assert resolve(tmp_path, proof(new_ticket, "third"), consume=True) == UNTIL
    assert resolve(tmp_path, other) == "INVITE_CONSUMED"
    assert resolve(tmp_path, first, now=UNTIL) == "INVITE_EXPIRED"


@pytest.mark.parametrize("retire_mailbox", [False, True])
def test_removal_snapshot_survives_expiry_and_mailbox_rotation(tmp_path, retire_mailbox):
    from mobe.core.domain.cells.kinds.org.network.request.invitations.ledger import close_invitations
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import _settle

    ticket = invite(tmp_path)
    unclaimed = invite(tmp_path)
    signed = proof(ticket)
    assert resolve(tmp_path, signed, consume=True) == UNTIL
    with mailbox_space_lock(tmp_path, ORG):
        close_invitations(tmp_path, ORG, BOB_USER, "removal", now_ms=NOW_MS, leave=False)
    assert resolve(tmp_path, signed) == "INVITE_WITHDRAWN"
    assert resolve(tmp_path, proof(unclaimed)) == "INVITE_WITHDRAWN"
    assert resolve(tmp_path, proof(unclaimed, sub="other-sub", preferred_username="carol")) == UNTIL
    if retire_mailbox:
        _settle(tmp_path, ORG, ADDRESS.mailbox_id, UNTIL)
    address = replace(ADDRESS, mailbox_id="mbx-replacement")
    newer = AccountInvitation.create(address, UNTIL + 60_000)
    with mailbox_space_lock(tmp_path, ORG):
        register_invitation(tmp_path, newer, tailnet_id=ORG, now_ms=UNTIL)
        close_invitations(tmp_path, ORG, BOB_USER, "removal", now_ms=UNTIL, leave=False)
    box = invitation_box(tmp_path, ORG)
    assert box is not None and box.address == address
    assert not box.closed_for
    assert list(box.grants) == [newer.verifier.hex()]


def test_nonce_alone_cannot_authorize_a_different_request(tmp_path):
    ticket = invite(tmp_path)
    signed = proof(ticket)
    for fields in [dict(nonce=None), dict(nonce="not-a-proof"), dict(nonce="非"),
                   dict(device_public_key=CAROL_PUB), dict(sub="not-bob"), dict(preferred_username="alias"),
                   dict(mailbox_id="public"), dict(issuer="https://different.invalid")]:
        assert resolve(tmp_path, replace(signed, **fields), consume=True) == "INVITE_INVALID"
    assert resolve(tmp_path, signed, tailnet_id="wrong-scope") == "INVITE_INVALID"
    assert resolve(tmp_path, proof(replace(ticket, expires_at_ms=UNTIL+1))) == "INVITE_INVALID"
    assert resolve(tmp_path, proof(replace(ticket, address=replace(ADDRESS, authority_server_public=CAROL_PUB)))) == "INVITE_INVALID"
    assert resolve(tmp_path, signed, consume=True) == UNTIL


def full_lifetime_ticket(home):
    ticket = AccountInvitation.create(ADDRESS, NOW_MS + MAX_AGE_MS)
    with mailbox_space_lock(home, ORG):
        register_invitation(home, ticket, tailnet_id=ORG, now_ms=NOW_MS)
    return ticket


def test_clock_correction_keeps_the_issued_deadline_for_polling_and_redemption(tmp_path):
    ticket = full_lifetime_ticket(tmp_path)
    signed = proof(ticket)
    earlier = NOW_MS - 1
    assert has_active_invitations(tmp_path, ORG, earlier)
    assert resolve(tmp_path, signed, consume=True, now=earlier) == ticket.expires_at_ms
    assert resolve(tmp_path, signed, now=ticket.expires_at_ms) == "INVITE_EXPIRED"
    assert not has_active_invitations(tmp_path, ORG, ticket.expires_at_ms)


def test_new_issue_after_clock_correction_keeps_the_cursor_and_previous_claim(tmp_path):
    ticket = full_lifetime_ticket(tmp_path)
    signed = proof(ticket)
    assert resolve(tmp_path, signed, consume=True) == ticket.expires_at_ms
    target = PollTarget(ISSUER, ADDRESS.mailbox_id, None, True)
    target.advance(tmp_path, ORG, ORG, "page-2", NOW_MS)
    earlier = NOW_MS - 30_000
    second = AccountInvitation.create(ADDRESS, earlier + MAX_AGE_MS)
    with mailbox_space_lock(tmp_path, ORG):
        register_invitation(tmp_path, second, tailnet_id=ORG, now_ms=earlier)
    assert invitation_box(tmp_path, ORG).cursor == "page-2"
    assert resolve(tmp_path, proof(ticket, "other"), now=earlier) == "INVITE_CONSUMED"
    assert resolve(tmp_path, signed, now=earlier) == ticket.expires_at_ms
    assert resolve(tmp_path, proof(second, "next"), now=earlier) == second.expires_at_ms


def test_signed_request_at_the_deadline_cannot_reopen_an_expired_invitation(tmp_path):
    ticket = invite(tmp_path)
    late = proof(ticket, iat_ms=UNTIL)
    assert resolve(tmp_path, late, now=UNTIL - 1, consume=True) == "INVITE_EXPIRED"


@pytest.mark.parametrize("ttl", [0, MAX_AGE_MS + 1])
def test_issuance_still_enforces_the_lifetime_limit(tmp_path, ttl):
    with mailbox_space_lock(tmp_path, ORG), pytest.raises(MailboxStoreError):
        register_invitation(tmp_path, AccountInvitation.create(ADDRESS, NOW_MS + ttl),
                            tailnet_id=ORG, now_ms=NOW_MS)
    assert invitation_box(tmp_path, ORG) is None


def test_a_full_ledger_says_when_the_next_invitation_fits(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "_LIMIT", 1)
    invite(tmp_path)
    later = AccountInvitation.create(ADDRESS, UNTIL + 1)
    with mailbox_space_lock(tmp_path, ORG):
        with pytest.raises(ledger.InvitationLedgerFull) as full:
            register_invitation(tmp_path, later, tailnet_id=ORG, now_ms=NOW_MS)
        assert full.value.retry_after_ms == UNTIL - NOW_MS
        register_invitation(tmp_path, later, tailnet_id=ORG, now_ms=NOW_MS + full.value.retry_after_ms)
