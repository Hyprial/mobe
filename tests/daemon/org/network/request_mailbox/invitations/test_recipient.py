"""Account invitation requests resume only their own pending lookup, never the public application."""

from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import MAX_AGE_MS, AccountInvitation
from mobe.core.domain.cells.kinds.org.org_directory.invite import InviteLink, encode_invite
from mobe.identity import bootstrap_yaml, decode_invite, default_bootstrap
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.request_mailbox.test_requester import ADDRESS, KEY, ORG_ID, PIN, Mailbox, rig


def raises(code, action):
    with pytest.raises(DaemonRequestError) as caught:
        action()
    assert caught.value.code == code


@pytest.fixture
def real(tmp_path):
    """An invitation request with the real decoder and the real clock: nothing that the mark meets is stubbed."""
    assert requester.decode_invite is decode_invite and requester.time is time
    pasted = AccountInvitation.create(decode_address_v2(ADDRESS), int(time.time() * 1000) + MAX_AGE_MS)
    box, joins = Mailbox(), []
    port = rig(tmp_path, box, open_reply=lambda **kwargs: {}, join=lambda value: joins.append(value) or {"spaceId": ORG_ID})

    def link(seconds=MAX_AGE_MS // 2, pin=PIN):
        expiry = int(time.time() * 1000) + seconds
        workflow = bootstrap_yaml(default_bootstrap())
        return expiry, encode_invite(InviteLink(
            org="group-acme", space_id=ORG_ID, acl_space_id=f"{ORG_ID}-acl", inviter="alice", inviter_device="node-b",
            inviter_address="tcp://192.0.2.1:7447#psk", token="t" * 32, workflow_yaml=workflow,
            workflow_sha256=hashlib.sha256(workflow.encode()).hexdigest(),
            expires_at=datetime.fromtimestamp(expiry / 1000, UTC).isoformat(), tailnet={
                "version": 3, "tailnetId": ORG_ID, "inviteId": "fixture-invite", "token": "t" * 43, "expiresAtMs": expiry,
                "authority": {"owner": "alice", "deviceId": "node-b", "masterPublic": "nodekey:" + "a" * 64,
                              "serverPublic": pin, "address": "tcp://192.0.2.1:7447#psk", "controlPort": 7448},
            },
        ))

    def answer(mark, body, expiry):
        box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
        port.open_reply = lambda **kwargs: {"payload": mark + body, "expiresAtMs": expiry}

    def stored():
        return sorted(json.loads(path.read_text()) for path in (tmp_path / "state" / "org" / "request-mailbox" / "outgoing").glob("*.json"))

    other = AccountInvitation.create(pasted.address, pasted.expires_at_ms + 1).nonce("other-sub", "bob", KEY)
    own = f"mobe-account-grant:v4:{pasted.nonce('test-sub', 'alice', KEY)}:"
    return SimpleNamespace(port=port, box=box, pasted=pasted, joins=joins, link=link, answer=answer, stored=stored,
                           own=own, other=f"mobe-account-grant:v4:{other}:", pending={
                               "requestId": "request-test", "retryAfterMs": 65_000, "earlierRequest": True})


def test_real_link_with_the_invitations_own_mark_joins(real):
    expiry, link = real.link()
    real.answer(real.own, link, expiry)
    assert real.port.accept_invitation(real.pasted.link) == {"spaceId": ORG_ID}
    assert real.joins == [link]


@pytest.mark.parametrize("body", ["valid link", "expired link", "garbage"])
def test_another_invitations_mark_is_awaited_and_its_approval_is_never_used(real, body):
    expiry, link = real.link(seconds=-60_000) if body == "expired link" else real.link()
    real.answer(real.other, "bound" if body == "garbage" else link, expiry)
    saved = []
    opened = real.port.open_reply

    def opening(**kwargs):
        """The reply is read while the request id is still stored, so its removal below is a real change."""
        saved.append(real.stored())
        return opened(**kwargs)

    real.port.open_reply = opening
    with pytest.raises(DaemonRequestError) as caught:
        real.port.accept_invitation(real.pasted.link)
    assert (caught.value.code, caught.value.data) == ("REQUEST_PENDING", real.pending)
    assert len(real.box.reads) == 1 and not real.joins
    assert len(saved) == 1 and saved[0][0]["requestId"] == "request-test" and real.stored() == []


def test_a_missing_or_malformed_mark_stays_invalid(real):
    expiry, link = real.link()
    for mark in ["", "mobe-account-grant:v3:" + "a" * 22 + ":", "mobe-account-grant:v4:short:", f"mobe-account-grant:v4:{'a' * 22}"]:
        real.answer(mark, link, expiry)
        raises("INVITE_INVALID", lambda: real.port.accept_invitation(real.pasted.link))
    assert not real.joins


def test_another_invitations_mark_after_an_account_change_is_the_account_error(real):
    expiry, link = real.link()
    real.answer(real.other, link, expiry)
    opened = real.port.open_reply

    def switched(**kwargs):
        real.port.principal = lambda: (real.pasted.address.issuer, "other-sub", "alice", 1)
        return opened(**kwargs)

    real.port.open_reply = switched
    raises("IDENTITY_CONFLICT", lambda: real.port.accept_invitation(real.pasted.link))
    assert not real.joins


def test_a_second_link_is_posted_again_and_joins_after_the_earlier_request(real):
    expiry, link = real.link()
    real.answer(real.other, link, expiry)
    raises("REQUEST_PENDING", lambda: real.port.accept_invitation(real.pasted.link))
    expiry, link = real.link()
    real.answer(real.own, link, expiry)
    assert real.port.accept_invitation(real.pasted.link) == {"spaceId": ORG_ID}
    assert len(real.box.posts) == 2 and real.joins == [link]
    assert real.stored() == [{"nonce": real.box.posts[0]["nonce"], "requestId": "request-test",
                              "joined": {"spaceId": ORG_ID}, "joinedUntilMs": expiry}]


@pytest.fixture
def login(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=1800000000.0)
    monkeypatch.setattr(requester, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    box = Mailbox()
    ticket = AccountInvitation.create(decode_address_v2(ADDRESS), int(clock.now * 1000) + 60_000)
    expiry = ticket.expires_at_ms
    link = SimpleNamespace(
        space_id=ORG_ID, tailnet={"authority": {"serverPublic": PIN}, "expiresAtMs": expiry},
        expires_at=datetime.fromtimestamp(expiry / 1000, UTC).isoformat(),
    )
    monkeypatch.setattr(requester, "decode_invite", lambda text: link)
    joins = []
    port = rig(
        tmp_path, box, open_reply=lambda **kwargs: {
            "payload": f"mobe-account-grant:v4:{box.posts[-1]['nonce']}:bound", "expiresAtMs": expiry,
        },
        join=lambda value: joins.append(value) or {"spaceId": ORG_ID},
    )
    return SimpleNamespace(port=port, box=box, ticket=ticket, joins=joins, clock=clock, link=link)


def test_invitation_waits_for_one_answer_checks_device_and_does_not_rejoin(login, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.domain.cells.kinds.org.network.request.operations import join_approved_request
    from mobe.core.edge.api.request_catalog.org import ORG_JOIN_SPEC

    port, ticket = login.port, login.ticket
    waits = []
    app = SimpleNamespace()
    settle = port.join
    monkeypatch.setattr(ipc, "_join_and_settle", lambda _app, link: settle(link))

    def unexpected_public_dispatch(*args, **kwargs):
        pytest.fail("an approved mailbox reply went through the public join handler")

    monkeypatch.setattr(ipc, "ipc_org_join", unexpected_public_dispatch)
    port.join = lambda link: join_approved_request(app, link, declared_errors=ORG_JOIN_SPEC.errors)

    def wait(seconds):
        waits.append(seconds)
        login.clock.now += seconds
        login.box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
        return False

    assert port.accept_invitation(ticket.link, wait=wait) == {"spaceId": ORG_ID}
    assert waits == [5.0]
    assert login.joins == ["bound"]
    assert len(login.box.posts) == 1 and len(login.box.reads) == 2
    assert login.box.posts[0]["nonce"] == ticket.nonce("test-sub", "alice", KEY)
    raises("INVITE_CONSUMED", lambda: port.accept_invitation(ticket.code))
    assert login.joins == ["bound"] and len(login.box.posts) == 1


def test_fresh_invitation_is_separate_from_public_and_another_link(login):
    port = login.port
    raises("REQUEST_PENDING", lambda: port.request(ADDRESS))
    for ticket in [login.ticket, AccountInvitation.create(login.ticket.address, login.ticket.expires_at_ms)]:
        for value in [ticket.link, ticket.code]:
            raises("REQUEST_PENDING", lambda: port.accept_invitation(value))
    assert len(login.box.posts) == len({post["nonce"] for post in login.box.posts}) == 3
    assert not login.joins


def test_fail_closed_without_posting_or_using_the_public_path(login):
    port, ticket = login.port, login.ticket
    raises("INVITE_INVALID", lambda: port.accept_invitation(ADDRESS))
    raises("INVALID_ARGUMENT", lambda: port.request(ticket.link))
    wrong = replace(ticket.address, issuer="https://another.example.invalid")
    raises("IDENTITY_CONFLICT", lambda: port.accept_invitation(replace(ticket, address=wrong).link))
    login.clock.now += 60
    raises("INVITE_EXPIRED", lambda: port.accept_invitation(ticket.link))
    assert not login.box.posts and not login.joins


def test_another_links_approval_lets_the_new_link_join_after_the_client_waited(login, monkeypatch):
    prior = login.ticket.nonce("test-sub", "alice", KEY)
    fresh = AccountInvitation.create(login.ticket.address, login.ticket.expires_at_ms + MAX_AGE_MS)
    login.box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
    login.port.open_reply = lambda **k: {
        "payload": f"mobe-account-grant:v4:{prior}:bound", "expiresAtMs": fresh.expires_at_ms,
    }

    def forbidden(_seconds):
        pytest.fail("the daemon slept through the wait of an earlier request")

    with pytest.raises(DaemonRequestError) as caught:
        login.port.accept_invitation(fresh.link, wait=forbidden)
    assert caught.value.data == {"requestId": "request-test", "retryAfterMs": 65_000, "earlierRequest": True}
    assert not login.joins and len(login.box.posts) == 1

    login.clock.now += caught.value.data["retryAfterMs"] / 1000
    monkeypatch.setattr(requester, "decode_invite", lambda text: SimpleNamespace(
        space_id=ORG_ID, tailnet={"authority": {"serverPublic": PIN}, "expiresAtMs": fresh.expires_at_ms},
        expires_at=datetime.fromtimestamp(fresh.expires_at_ms / 1000, UTC).isoformat(),
    ))
    login.port.open_reply = lambda **k: {
        "payload": f"mobe-account-grant:v4:{fresh.nonce('test-sub', 'alice', KEY)}:bound",
        "expiresAtMs": fresh.expires_at_ms,
    }
    assert login.port.accept_invitation(fresh.link, wait=forbidden) == {"spaceId": ORG_ID}
    assert len(login.box.posts) == 2 and login.box.reads == ["request-test", "request-test"]
    own = fresh.nonce("test-sub", "alice", KEY)
    assert prior != own and [post["nonce"] for post in login.box.posts] == [own, own]
    assert login.joins == ["bound"]


def test_a_malformed_grant_mark_stays_invalid(login):
    for payload in ["bound", "mobe-account-grant:v4::bound", "mobe-account-grant:v4:short:bound",
                    "mobe-account-grant:v3:" + "a" * 22 + ":bound", f"mobe-account-grant:v4:{'a' * 22}"]:
        login.box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
        login.port.open_reply = lambda **k: {"payload": payload, "expiresAtMs": login.ticket.expires_at_ms}
        raises("INVITE_INVALID", lambda: login.port.accept_invitation(login.ticket.link))
    assert not login.joins


def test_expiry_cannot_be_extended_by_the_inner_reply(login):
    login.box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
    incoming = replace(login.ticket, expires_at_ms=login.ticket.expires_at_ms - 1000)
    raises("INVITE_INVALID", lambda: login.port.accept_invitation(incoming.code))
    assert not login.joins


def test_login_change_during_pending_does_not_redeem(login):
    def switch(seconds):
        login.clock.now += seconds
        login.port.principal = lambda: (login.ticket.address.issuer, "other", "alice", 2)
        return False

    raises("IDENTITY_CONFLICT", lambda: login.port.accept_invitation(login.ticket.link, wait=switch))
    assert len(login.box.posts) == len(login.box.reads) == 1
    assert not login.joins


@pytest.mark.parametrize(
    "reason", ["INVITE_CONSUMED", "INVITE_INVALID", "INVITE_WITHDRAWN", "MEMBER_CONFLICT", "MEMBER_REVOKED"],
)
def test_signed_invite_rejections_do_not_fall_back(login, reason):
    login.box.view.update(status="refused", decision="rejected", error_code=reason.lower())
    raises(reason, lambda: login.port.accept_invitation(login.ticket.link))
    assert not login.joins and len(login.box.posts) == 1
