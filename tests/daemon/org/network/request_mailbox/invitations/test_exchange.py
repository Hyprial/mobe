"""Only invitations can obtain a device-bound answer through the non-public mailbox."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.request import (
    IssuedCredentialReply,
    MailboxReplyTerminal,
    OrgAddressV2,
    RequestMailboxPorts,
    process_org_mailbox_once,
    read_accept_requests,
)
from mobe.core.domain.cells.kinds.org.network.request.invitations import (
    AccountInvitation,
    register_invitation,
    resolve_proof,
)
from mobe.core.domain.cells.kinds.org.network.request.store import (
    check_24h_quota,
    mailbox_space_lock,
    read_request_record,
)
from mobe.identity import ORG_META_DOC
from tests.daemon.org.network.request_mailbox.test_mailbox_worker_and_idempotency import (
    BOB_PUB, BOB_SUB, BOB_USER, CAROL_PUB, ISSUER, NOW_MS, _FakeMailboxPort, _FakeVerifier,
    _close_org_app, _create_org, _item, _make_org_app, _verified,
)
from tests.support.tailnet_membership import key


class Exchange:
    def __init__(self, home, *, public):
        self.app = _make_org_app(home)
        self.fs = self.app._orgfs_runtime.facade
        self.space, _ = _create_org(self.app, "project", accept=public, bind_cell=False)
        address = OrgAddressV2(self.space, ISSUER, "private-invite", key("pin"))
        self.ticket = AccountInvitation.create(address, NOW_MS + 45_000)
        with mailbox_space_lock(self.app.mobe_home, self.space):
            register_invitation(self.app.mobe_home, self.ticket, tailnet_id=self.space, now_ms=NOW_MS)
        self.mailbox = _FakeMailboxPort()
        self.verifier = _FakeVerifier({})
        self.signed = []
        self.refuse = ""
        self.listed = []
        self.fail = False
        self.ports = RequestMailboxPorts(
            mailbox=self.mailbox, verifier=self.verifier, issuer=self, precheck=self, deployed_issuer=lambda: ISSUER,
        )

        def requests(mailbox_id, **kwargs):
            self.listed.append(mailbox_id)
            return SimpleNamespace(
                items=tuple(i for i in self.mailbox.pending if i.mailbox_id == mailbox_id), next_cursor=None,
            )

        self.mailbox.list_requests = requests

    def post(self, rid, *, mailbox_id="private-invite", valid=True, pub=BOB_PUB, sub=BOB_SUB, ticket=None):
        nonce = (ticket or self.ticket).nonce(sub, BOB_USER, pub) if valid else "c" * 22
        self.verifier.mapping[rid] = _verified(
            rid, mailbox_id=mailbox_id, nonce=nonce, device_public_key=pub, sub=sub,
        )
        self.mailbox.pending.append(replace(
            _item(rid, mailbox_id=mailbox_id, nonce=nonce, uid=sub), device_public_key=pub,
        ))

    def poll(self, *, when=NOW_MS, **kwargs):
        return process_org_mailbox_once(
            home=self.app.mobe_home, fs=self.fs, org="project", space_id=self.space,
            tailnet_id=self.space, ports=self.ports, now_ms=when, **kwargs,
        )

    def precheck_admission(self, **kwargs):
        return self.refuse

    def issue_and_encrypt(self, **params):
        self.signed.append(params)
        if self.fail:
            self.fail = False
            raise TimeoutError
        return IssuedCredentialReply("sealed", NOW_MS + 40_000)


@pytest.fixture
def exchange(tmp_path, request):
    fixture = Exchange(tmp_path, public=getattr(request, "param", False))
    try:
        yield fixture
    finally:
        _close_org_app(fixture.app)


def test_invite_when_public_requests_are_closed_or_expired(exchange):
    exchange.post("no-link", valid=False)
    exchange.post("ordinary", mailbox_id="mbx-1", valid=False)
    exchange.post("legit")
    exchange.post("replay", pub=CAROL_PUB)
    assert not read_accept_requests(exchange.fs, exchange.space)
    counts = exchange.poll()
    assert counts["approved"] == 1 and counts["rejected"] == 3
    assert [a["errorCode"] for a in exchange.mailbox.replies] == [
        "org_requests_closed", "invite_invalid", None, "invite_consumed",
    ]
    assert [s["request_id"] for s in exchange.signed] == ["legit"]
    assert exchange.signed[0]["invitation"].expires_at_ms == NOW_MS + 45_000
    assert exchange.listed == ["mbx-1", "private-invite"]
    assert not read_accept_requests(exchange.fs, exchange.space)
    exchange.poll(when=NOW_MS + 45_000)
    assert exchange.listed == ["mbx-1", "private-invite", "mbx-1"]


@pytest.mark.parametrize("exchange", [True], indirect=True)
def test_simultaneous_public_and_invite_mailboxes_stay_separate(exchange):
    exchange.post("public", mailbox_id="mbx-1", valid=False)
    exchange.post("private")
    assert exchange.poll()["approved"] == 2
    assert set(exchange.listed) == {"mbx-1", "private-invite"}
    assert len({call["operation_id"] for call in exchange.signed}) == 2


def test_rejection_does_not_consume_but_issue_interruption_does_reserve(exchange):
    exchange.refuse = "MEMBER_CONFLICT"
    exchange.post("conflict")
    assert exchange.poll()["rejected"] == 1
    assert not exchange.signed
    exchange.refuse = ""
    exchange.fail = True
    exchange.post("real")
    exchange.post("second", pub=CAROL_PUB)
    assert exchange.poll()["deferred"] == 1
    assert exchange.poll()["approved"] == 1
    assert [s["request_id"] for s in exchange.signed] == ["real", "real"]
    assert len({s["operation_id"] for s in exchange.signed}) == 1
    assert exchange.mailbox.replies[-2]["errorCode"] == "invite_consumed"


@pytest.mark.parametrize(("superseded", "approval_slots"), [(True, 2), (False, 1), (True, 1)])
def test_approval_delivery_and_remaining_quota(exchange, monkeypatch, superseded, approval_slots):
    home = exchange.app.mobe_home
    address = exchange.ticket.address
    next_ticket = AccountInvitation.create(address, exchange.ticket.expires_at_ms)
    with mailbox_space_lock(home, exchange.space):
        register_invitation(home, next_ticket, tailnet_id=exchange.space, now_ms=NOW_MS)

    exchange.ports = replace(exchange.ports, max_approvals_per_24h=approval_slots)
    exchange.post("first")
    send = exchange.mailbox.reply_request
    attempts = []

    def reply(mailbox_id, request_id, **options):
        attempts.append((request_id, options["decision"]))
        if request_id == "first" and len(attempts) == 1:
            assert options["decision"] == "approve"
            exchange.post("second", ticket=next_ticket)
            if superseded:
                raise MailboxReplyTerminal("request_not_pending", status="closed")
        return send(mailbox_id, request_id, **options)

    monkeypatch.setattr(exchange.mailbox, "reply_request", reply)
    exchange.poll()
    assert attempts == [("first", "approve")]
    first = read_request_record(home, exchange.space, address.mailbox_id, "first")
    assert first is not None and first["state"] == "replied"
    assert first.get("terminalCode") == ("request_not_pending" if superseded else None)
    assert first["replyCiphertext"] == "sealed"
    proof = exchange.verifier.mapping["first"]
    assert resolve_proof(
        home, exchange.space, exchange.space, replace(proof, request_id="fresh"), now_ms=NOW_MS, reserve=False,
    ) == "INVITE_CONSUMED"
    assert check_24h_quota(home, exchange.space, now_ms=NOW_MS, limit=1)[0] is False

    counts = exchange.poll(when=NOW_MS + 1)
    can_approve = approval_slots > 1
    assert counts["skipped"] == 1
    assert counts["approved"] == int(can_approve)
    assert counts["rejected"] == int(not can_approve)
    assert attempts == [("first", "approve"), ("second", "approve" if can_approve else "refuse")]
    assert exchange.mailbox.replies[-1]["errorCode"] == (None if can_approve else "rate_limited")
    assert [grant["request_id"] for grant in exchange.signed] == (["first", "second"] if can_approve else ["first"])

    assert exchange.poll(when=NOW_MS + 2)["skipped"] == 2
    assert exchange.listed == ["mbx-1", address.mailbox_id] * 3
    assert len(attempts) == 2


def test_signed_request_without_matching_nonce_is_never_approved(exchange):
    exchange.post("unsigned")
    exchange.verifier.mapping["unsigned"] = replace(exchange.verifier.mapping["unsigned"], nonce=None)
    exchange.post("mismatch")
    exchange.verifier.mapping["mismatch"] = replace(exchange.verifier.mapping["mismatch"], nonce="b" * 22)
    exchange.post("missing")
    exchange.mailbox.pending[-1] = replace(exchange.mailbox.pending[-1], nonce=None)
    assert exchange.poll()["rejected"] == 3
    assert not exchange.signed


def test_two_devices_racing_to_consume_only_one_grant(exchange):
    exchange.post("first")
    exchange.post("second", pub=CAROL_PUB)

    def reserve(item):
        from mobe.core.domain.cells.kinds.org.network.request.invitations import resolve_proof

        with mailbox_space_lock(exchange.app.mobe_home, exchange.space):
            return resolve_proof(
                exchange.app.mobe_home, exchange.space, exchange.space,
                exchange.verifier.mapping[item.request_id], now_ms=NOW_MS, reserve=True,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(reserve, exchange.mailbox.pending)) == {NOW_MS + 45_000, "INVITE_CONSUMED"}
    assert exchange.poll()["approved"] == 1
    assert len(exchange.signed) == 1


@pytest.mark.parametrize(("marker", "allow"), [
    (None, True), ("{}", True), ('{"state":"partial"}', False), ('{"state":"creating"}', False),
    ('{"state":"deleted"}', False), ('{"state":"unexpected"}', False), ("not-json", False),
])
def test_legacy_invitation_uses_the_original_directory_with_acl(exchange, marker, allow):
    if marker is None:
        exchange.fs.remove(exchange.space, ORG_META_DOC, permanent=True)
    else:
        exchange.fs.write_text(exchange.space, ORG_META_DOC, marker)
    exchange.post("legacy")
    assert not read_accept_requests(exchange.fs, exchange.space)
    assert exchange.poll()["approved"] == int(allow)
    assert exchange.listed == (["private-invite"] if allow else [])


def _lose_first_reply(exchange, monkeypatch):
    send, lost = exchange.mailbox.reply_request, []

    def reply(mailbox_id, request_id, **options):
        if not lost:
            lost.append(request_id)
            raise OSError("reply lost")
        return send(mailbox_id, request_id, **options)

    monkeypatch.setattr(exchange.mailbox, "reply_request", reply)


def test_an_expired_invitation_is_refused_and_not_issued_again(exchange, monkeypatch):
    longer = AccountInvitation.create(exchange.ticket.address, NOW_MS + 600_000)
    with mailbox_space_lock(exchange.app.mobe_home, exchange.space):
        register_invitation(exchange.app.mobe_home, longer, tailnet_id=exchange.space, now_ms=NOW_MS)
    _lose_first_reply(exchange, monkeypatch)
    exchange.post("late")
    assert exchange.poll()["deferred"] == 1

    assert exchange.poll(when=NOW_MS + 46_000)["rejected"] == 1

    assert [row["errorCode"] for row in exchange.mailbox.replies] == ["invite_expired"]
    assert len(exchange.signed) == 1


def test_the_same_applicant_keeps_a_reservation_when_a_credential_is_issued_again(exchange, monkeypatch):
    longer = AccountInvitation.create(exchange.ticket.address, NOW_MS + 600_000)
    with mailbox_space_lock(exchange.app.mobe_home, exchange.space):
        register_invitation(exchange.app.mobe_home, longer, tailnet_id=exchange.space, now_ms=NOW_MS)
    grants = iter([40_000, 500_000])
    issue = exchange.issue_and_encrypt

    def issue_until(**params):
        return replace(issue(**params), expires_at_ms=NOW_MS + next(grants))

    monkeypatch.setattr(exchange, "issue_and_encrypt", issue_until)
    _lose_first_reply(exchange, monkeypatch)
    exchange.post("again", ticket=longer)
    assert exchange.poll()["deferred"] == 1

    assert exchange.poll(when=NOW_MS + 46_000)["approved"] == 1

    assert [call["request_id"] for call in exchange.signed] == ["again", "again"]
    assert len({call["operation_id"] for call in exchange.signed}) == 2
    assert [row["decision"] for row in exchange.mailbox.replies] == ["approve"]


@pytest.mark.parametrize(("when", "outcome"), [(10_000, "approved"), (15_001, "rejected")])
def test_an_invitation_about_to_expire_is_refused_without_issuing(exchange, when, outcome):
    exchange.post("near-the-deadline")

    assert exchange.poll(when=NOW_MS + when)[outcome] == 1

    refused = outcome == "rejected"
    assert len(exchange.signed) == int(not refused)
    assert [row["errorCode"] for row in exchange.mailbox.replies] == ["invite_expired" if refused else None]
