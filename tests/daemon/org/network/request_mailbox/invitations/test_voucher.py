"""One-use device admission requires a signed request and the original invitation."""

from dataclasses import replace
import json

import pytest

from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2
from mobe.core.domain.cells.kinds.org.network.request.invitations import (
    AccountInvitation, open_invitation, register_invitation, resolve_proof,
)
from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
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
    for path in tmp_path.rglob("*.json"):
        text = path.read_text()
        assert ticket.link not in text and ticket.secret.hex() not in text
        assert ticket.code not in text and isinstance(json.loads(text), dict)
        assert path.stat().st_mode & 0o077 == 0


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
