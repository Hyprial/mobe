"""Account invitation requests resume only their own pending lookup, never the public application."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.invitations import AccountInvitation
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.request_mailbox.test_requester import ADDRESS, KEY, ORG_ID, PIN, Mailbox, rig


def raises(code, action):
    with pytest.raises(DaemonRequestError) as caught:
        action()
    assert caught.value.code == code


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


def test_another_link_cannot_accept_a_prior_requests_answer(login):
    prior = login.ticket.nonce("test-sub", "alice", KEY)
    fresh = AccountInvitation.create(login.ticket.address, login.ticket.expires_at_ms)
    login.box.view.update(status="replied", decision="approved", reply_ciphertext="sealed")
    login.port.open_reply = lambda **k: {
        "payload": f"mobe-account-grant:v4:{prior}:bound", "expiresAtMs": fresh.expires_at_ms,
    }
    raises("INVITE_INVALID", lambda: login.port.accept_invitation(fresh.link))
    assert not login.joins
    assert len(login.box.posts) == 1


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
