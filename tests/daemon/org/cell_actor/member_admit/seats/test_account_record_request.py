"""The background request that puts a member device's account on record, on both sides."""

import importlib
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.app.application.messaging import direct_users
from mobe.core.domain.cells.kinds.org.network.authorities.sync import nonce
from mobe.core.domain.cells.kinds.org.network.request import MailboxRequestItem, process_org_mailbox_once
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request.requester import MailboxRequester
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.kernel import DaemonRequestError
from tests.daemon.org.request_binding.test_worker_same_account import (
    MAILBOX_ID, NOW_MS, _enable_requests, _Mailbox, _verified, _Verifier,
)
from tests.support.tailnet_membership import key

from ..test_member_admit_callback import ALICE_OWNER, ALICE_UID, _close_app, _make_app
from .test_account_record import BOB, BOB_UID, PEER, Rig

ACCOUNT_RECORDED = "mobe-account:v1:recorded"
ISSUER = "https://login.example.com"
LATER_MS = 4_102_444_800_000


@pytest.fixture
def old(tmp_path):
    app = _make_app(tmp_path, store_dir=tmp_path / "spaces")
    try:
        yield Rig(app)
    finally:
        _close_app(app)


def _serve(old, *, peer=PEER, purpose="account", subject=BOB):
    """Let the authority's real mailbox worker answer one request; return its reply."""
    app = old.app
    _enable_requests(app, "group-old", old.root)
    mark = nonce(purpose, old.root, peer)
    verified = _verified(request_id="req-1", sub=subject, preferred_username="bob", device_public_key=peer)
    object.__setattr__(verified, "nonce", mark)
    mailbox = _Mailbox(MailboxRequestItem(
        mailbox_id=MAILBOX_ID, request_id="req-1", status="pending", request_jwt="synthetic-signed-proof",
        expires_at_ms=NOW_MS + 3_600_000, uid=subject, device_public_key=peer, nonce=mark,
    ))
    admission = OrgRequestAdmission(app, lambda *_: mailbox, _Verifier(verified))
    app._forwarding_supervisor.mailbox_seal = lambda *, binding, payload: {"ciphertext": f"sealed:{payload}"}
    invited = []
    call = app._tailnet_service._rpc.request

    def request(op, params, *, deadline):
        if op == "invite-create":
            invited.append(params)
        return call(op, params, deadline=deadline)

    app._tailnet_service._rpc.request = request
    process_org_mailbox_once(
        home=app.mobe_home, fs=app._orgfs_runtime.facade, org="group-old", space_id=old.root, tailnet_id=old.root,
        ports=admission.authority_ports, now_ms=NOW_MS,
        account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
    )
    assert invited == []
    return mailbox.replies[-1] if mailbox.replies else None


def test_the_authority_records_the_account_and_answers_without_an_invitation(old):
    fs = old.app._orgfs_runtime.facade
    before = [fs.read_space_members(space) for space in (old.root, old.acl)]
    reply = _serve(old)
    assert (reply["decision"], reply["replyCiphertext"]) == ("approve", f"sealed:{ACCOUNT_RECORDED}")
    assert old.roster()["bob-dev"] == BOB_UID
    assert [fs.read_space_members(space) for space in (old.root, old.acl)] == before


def test_the_authority_refuses_a_key_that_is_not_the_devices(old):
    reply = _serve(old, peer=key("another-device"))
    assert (reply["decision"], reply["errorCode"]) == ("refuse", "member_unknown")
    assert "bob-dev" not in old.roster()


def test_an_unknown_state_leaves_the_request_unanswered(old, monkeypatch):
    monkeypatch.setattr(OrgRequestAdmission, "_record_account", lambda *_, **__: "AUTHORITY_UNREACHABLE")
    assert _serve(old) is None


ORG_ID = "12345678-1234-4234-8234-123456789abc"
PIN, DEVICE = "nodekey:" + "ab" * 32, "nodekey:" + "22" * 32
ADDRESS = encode_address_v2(OrgAddressV2(ORG_ID, ISSUER, "mailbox-example", PIN))


class Answers:
    def __init__(self, **view):
        self.posts = []
        self.view = dict(
            status="replied", decision="approved", reply_ciphertext="sealed", retry_after_ms=None,
            expires_at_ms=None, error_code=None,
        ) | view

    def post_request(self, mailbox_id, **fields):
        self.posts.append(fields)
        return SimpleNamespace(mailbox_id=mailbox_id, request_id=f"request-{len(self.posts)}", status="pending")

    def read_request(self, mailbox_id, request_id, **_):
        return SimpleNamespace(mailbox_id=mailbox_id, request_id=request_id, **self.view)


def _requester(home, mailbox, payload, joins):
    return MailboxRequester(
        home=home, mailbox=mailbox, principal=lambda: (ISSUER, BOB, "bob", 1), derive_key=lambda pin, **_: DEVICE,
        open_reply=lambda **_: {"payload": payload, "expiresAtMs": LATER_MS}, join=joins.append,
    )


def test_the_device_marks_the_purpose_and_never_joins(tmp_path):
    mailbox, joins = Answers(), []
    _requester(tmp_path, mailbox, ACCOUNT_RECORDED, joins).record_account(ADDRESS)
    assert [post["nonce"] for post in mailbox.posts] == [nonce("account", ORG_ID, DEVICE)]
    with pytest.raises(DaemonRequestError) as refused:
        _requester(tmp_path, mailbox, "an-ordinary-credential", joins).record_account(ADDRESS)
    assert refused.value.code == "ORG_REQUEST_OWNER_UNSUPPORTED"
    assert joins == []
    assert not list(tmp_path.rglob("outgoing/*.json"))


def test_a_waiting_proof_is_resumed_and_kept_apart_from_an_application(tmp_path):
    mailbox = Answers(status="pending", decision=None, reply_ciphertext=None)
    requester = _requester(tmp_path, mailbox, ACCOUNT_RECORDED, [])
    for ask in (requester.record_account, requester.record_account, requester.request):
        with pytest.raises(DaemonRequestError) as waiting:
            ask(ADDRESS)
        assert waiting.value.code == "REQUEST_PENDING"
    assert len(mailbox.posts) == 2
    assert mailbox.posts[1]["nonce"] != nonce("account", ORG_ID, DEVICE)


class Member:
    """The device side: which organizations need a proof, and when to ask."""

    def __init__(self, monkeypatch, *organizations):
        self.now, self.generation, self.role = 0.0, 1, "member"
        org_account_record = importlib.import_module("mobe.core.app.daemon_wiring.onboarding.org_account_record")
        self.roster = {space: ["MEMBER_UNKNOWN"] for space in organizations}
        self.skipped = set()
        self.answers, self.asked, self.address, self.logged = [], [], "address", []
        rows = {space: SimpleNamespace(name=space, attached=True) for space in organizations}
        monkeypatch.setattr(org_account_record, "local_organizations", lambda _: rows)
        monkeypatch.setattr(org_account_record, "organization_root", lambda *_: "root")
        monkeypatch.setattr(direct_users, "verified_roster", self._roster)
        table = SimpleNamespace(tailnet=lambda _: SimpleNamespace(role=self.role))
        app = SimpleNamespace(
            stop_event=Event(), _log=lambda *line, **_: self.logged.append(line[2]), 
            _require_orgfs_runtime=lambda: SimpleNamespace(facade=None),
            _tailnet_service=SimpleNamespace(bind=lambda scope: scope, status=lambda _: table),
        )
        admission = SimpleNamespace(
            principal=self._principal, record_account=self._record,
            org_registry_claim=lambda: SimpleNamespace(get_join_address=lambda _: self.address),
        )
        self.records = org_account_record.OrgAccountRecords(SimpleNamespace(
            app=app, admission=admission, enabled=True, require_current=lambda _: None,
        ))

    def _principal(self):
        if self.generation is None:
            raise DaemonRequestError("IDENTITY_UNBOUND", "signed out")
        return self.generation

    def _roster(self, _app, _fs, space, *, errors):
        codes = self.roster[space]
        code = codes.pop(0) if len(codes) > 1 else codes[0]
        if code:
            errors.add(code)
            return None
        return {}

    def _record(self, address, *, deadline_seconds, bound_principal):
        self.asked.append(self.now)
        answer = self.answers.pop(0) if self.answers else None
        if answer:
            raise DaemonRequestError(answer[0], "refused", answer[1])
        for space, codes in self.roster.items():
            if codes == ["MEMBER_UNKNOWN"] and space not in self.skipped:
                self.roster[space] = [None]

    def run(self, seconds):
        end = self.now + seconds
        while self.now < end:
            self.records.check(clock=lambda: self.now)
            if self.records._running is not None:
                self.records._running.join(5)
                assert not self.records._running.is_alive()
            self.now += 5


def test_only_a_roster_that_leaves_the_device_out_asks_for_a_proof(old):
    listed = importlib.import_module("mobe.core.app.daemon_wiring.onboarding.org_account_record")._listed
    answers = ["MEMBER_UNKNOWN", "AUTHORITY_UNREACHABLE", {
        "spaceId": old.root, "tailnetId": old.root, "revision": "0" * 64, "tailnetRevision": 1, "members": [],
    }]
    asked = []

    def read(network, space):
        asked.append((network, space))
        answer = answers.pop(0)
        if isinstance(answer, str):
            raise ForwardingSidecarError("no roster", code=answer)
        return answer

    old.app._dm_roster = read
    assert listed(old.app, old.root) is False
    with pytest.raises(DaemonRequestError) as unknown:
        listed(old.app, old.root)
    assert unknown.value.code == "AUTHORITY_UNREACHABLE"
    assert listed(old.app, old.root) is True
    assert asked == [(old.root, old.root)] * 3


@pytest.mark.parametrize("damage", [
    {"spaceId": "another"}, {"tailnetId": "another"}, {"revision": "short"}, {"tailnetRevision": 0}, {"members": None},
    {"members": [{"state": "active", "revision": "1" * 64, "uid": BOB_UID, "deviceId": "bob-dev", "addedAt": "one"}]},
])
def test_a_roster_that_fails_its_check_lists_nobody(old, damage):
    listed = importlib.import_module("mobe.core.app.daemon_wiring.onboarding.org_account_record")._listed
    view = {
        "spaceId": old.root, "tailnetId": old.root, "revision": "0" * 64, "tailnetRevision": 1, "members": [],
    }
    old.app._dm_roster = lambda *_: view | damage
    with pytest.raises(DaemonRequestError) as invalid:
        listed(old.app, old.root)
    assert invalid.value.code == "ROSTER_INVALID"


def test_an_invalid_roster_after_the_answer_is_read_again_before_it_counts(monkeypatch):
    member = Member(monkeypatch, "root")
    member.roster["root"] = ["MEMBER_UNKNOWN", "ROSTER_INVALID", "ROSTER_INVALID", None]
    member.run(5)
    assert member.asked == [0.0]
    assert member.logged == ["org.account_record.waiting"]
    assert member.roster["root"] == ["ROSTER_INVALID", None]
    member.run(100)
    assert member.asked == [0.0]
    assert member.logged == ["org.account_record.waiting"]
    assert member.roster["root"] == [None]


def test_a_device_outside_the_roster_asks_once(monkeypatch):
    member = Member(monkeypatch, "root")
    member.run(4000)
    assert member.asked == [0.0]


def test_a_device_in_the_roster_or_the_authority_itself_never_asks(monkeypatch):
    listed = Member(monkeypatch, "root")
    listed.roster["root"] = [None]
    listed.run(4000)
    authority = Member(monkeypatch, "root")
    authority.role = "authority"
    authority.run(4000)
    assert listed.asked == authority.asked == []


def test_an_unreadable_roster_is_read_again_before_asking(monkeypatch):
    member = Member(monkeypatch, "root")
    member.roster["root"] = ["AUTHORITY_UNREACHABLE", "AUTHORITY_UNREACHABLE", "MEMBER_UNKNOWN"]
    member.run(100)
    assert member.asked == [15.0]


def test_waiting_and_failures_are_tried_again_with_a_growing_delay(monkeypatch):
    member = Member(monkeypatch, "root")
    member.answers = [
        ("REQUEST_PENDING", {"retryAfterMs": 5000}), ("RATE_LIMITED", {"retryAfterMs": 60_000}),
        ("SERVICE_UNAVAILABLE", None),
    ]
    member.run(1000)
    assert member.asked == [0.0, 5.0, 65.0, 85.0]


def test_a_longer_wait_that_the_issuer_asks_for_is_kept(monkeypatch):
    member = Member(monkeypatch, "root")
    member.answers = [("RATE_LIMITED", {"retryAfterMs": 7_200_000})]
    member.run(8000)
    assert member.asked == [0.0, 7200.0]


def test_an_organization_the_authority_skipped_is_not_reported_as_recorded(monkeypatch):
    member = Member(monkeypatch, "child", "root")
    member.skipped = {"child"}
    member.run(4000)
    assert member.asked == [0.0]
    assert member.logged == ["org.account_record.refused"]
    member.skipped, member.generation = set(), 2
    member.run(100)
    assert member.asked == [0.0, 4000.0]
    assert member.logged[-1] == "org.account_record.recorded"


def test_a_slow_answer_holds_up_no_other_mailbox_work(monkeypatch):
    member = Member(monkeypatch, "root")
    started, release = Event(), Event()
    record = member._record

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        record(*args, **kwargs)

    member.records._lifecycle.admission.record_account = slow
    member.records.check(clock=lambda: 0.0)
    try:
        assert started.wait(5)
        for _ in range(3):
            member.records.check(clock=lambda: 5.0)
        assert member.asked == [] and member.records._running.is_alive()
    finally:
        release.set()
        member.records._running.join(5)
    assert member.asked == [0.0]


def test_a_refusal_ends_until_the_next_login(monkeypatch):
    member = Member(monkeypatch, "root")
    member.answers = [("MEMBER_CONFLICT", None)]
    member.run(4000)
    assert member.asked == [0.0]
    member.generation = 2
    member.run(100)
    assert member.asked == [0.0, 4000.0]


def test_one_organization_does_not_hold_up_another(monkeypatch):
    member = Member(monkeypatch, "first", "second")
    member.roster["first"] = ["AUTHORITY_UNREACHABLE"]
    member.run(20)
    assert member.asked == [5.0]


def test_a_missing_address_is_looked_up_again(monkeypatch):
    member = Member(monkeypatch, "root")
    member.address = None
    member.run(5)
    member.address = "address"
    member.run(20)
    assert member.asked == [5.0]


@pytest.mark.parametrize("failure,event", [
    ("signed-out", "check_failed"), ("no-roster", "waiting"), ("no-answer", "waiting"), ("refused", "refused"),
])
def test_a_lasting_failure_is_logged_once(monkeypatch, failure, event):
    member = Member(monkeypatch, "root")
    if failure == "signed-out":
        member.generation = None
    elif failure == "no-roster":
        member.roster["root"] = ["AUTHORITY_UNREACHABLE"]
    else:
        member.answers = [("SERVICE_UNAVAILABLE" if failure == "no-answer" else "MEMBER_REVOKED", None)] * 100
    member.run(40_000)
    assert member.logged == [f"org.account_record.{event}"]
