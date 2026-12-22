"""The applicant's local proof is bound to one exact, visible, delivered private turn."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.composition.conversations import compose_conversation_recorder
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.kernel import canonical_user_uri
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.daemon.conversations.reception.test_reception_dialog import dialog as dialog
from tests.daemon.conversations.reception.test_reception_scope import reception as reception
from tests.daemon.conversations.reception.test_reception_scope import scoped_directory as scoped_directory
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def applicant(dialog, golden_daemon, monkeypatch):
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import client

    d = dialog
    app = d.s.second.app
    first = d.s.boot.daemon
    monkeypatch.setattr("tests.support.golden.app.pin_determinism", lambda patch: (first.clock, first.uuids))
    daemon = golden_daemon(node=app.node_id, user_agent=True, id_form=True)
    fs = LocalOrgFs(author="user:guest", actor_host=daemon.app._actor_hosts.host_for("orgfs"))
    app._conversation_recorder = compose_conversation_recorder(daemon.app, fs=fs, start=False, clock_ms=daemon.clock.ms)
    app._conversation_placement = daemon.app._conversation_placement
    app.state_dir = daemon.app.state_dir
    app._published_chat_directory = lambda: d.r.directory
    user = canonical_user_uri(d.route.local["uid"])
    caller = SimpleNamespace(sender=user, subject=user, via="operator", on_behalf_of=None)
    session = [user, 11]
    monkeypatch.setattr(client, "operator_binding", lambda a, c: tuple(session))
    d.r.configure()

    def connection(**kw):
        return client.Connection(app, caller, kw.get("org", d.route.org), kw.get("agent", d.agent))

    def say(message, *, op=None, ref=None):
        return connection().talk(message, op or uuid4().hex, ref)

    def displayed(result):
        return connection().displayed(result["document"], result["replyId"])

    return SimpleNamespace(**locals())


def test_two_independent_documents_same_direct_turn_no_worker(applicant):
    a = applicant
    start = a.say("我想进群")
    assert start["phase"] == "prompt"
    proof = a.displayed(start)
    assert proof and proof not in str(start)
    result = a.say("release", ref=proof)
    assert result["phase"] == "offered" and result["document"] == start["document"]
    assert result["conversationId"] == start["conversationId"]
    assert not {"ref", "target", "request", "client", "version"} & result.keys()
    first = a.d.rows()
    second = list(a.app._conversation_documents.known_cells()[result["document"]])
    assert len(first) == len(second) == 4
    assert {r.cell_id for r in first}.isdisjoint({r.cell_id for r in second})
    assert {(r.message_id, r.payload_sha256) for r in first} == {(r.message_id, r.payload_sha256) for r in second}
    assert not a.d.s.delivered and not a.d.s.review()
    assert a.say("取消", ref=a.displayed(result))["phase"] == "canceled"
    assert not a.d.s.delivered and not a.d.s.review()


@pytest.mark.parametrize("case", [
    "owner", "remote", "unpublished", "other-org", "other-agent", "other-device", "same-user", "partial",
])
def test_scope_checked_before_first_message(applicant, case):
    a = applicant
    kw = {}
    if case == "owner":
        a.session[0] = "user:other"
    if case == "remote":
        a.d.route.view["authorityDeviceId"] = "other"
    if case == "unpublished":
        a.d.r.targets.clear()
    if case == "other-org":
        kw["org"] = "elsewhere"
    if case == "other-agent":
        kw["agent"] = a.d.s.boot.address("beta")
    if case == "other-device":
        a.app.node_id = "elsewhere"
    if case == "same-user":
        a.d.route.peer["uid"] = a.d.route.local["uid"]
    if case == "partial":
        a.d.r.directory["orgDirectoryStatus"]["support"] = "partial"
    with pytest.raises(PermissionError):
        a.connection(**kw).talk("我想进群", uuid4().hex, None)
    assert not a.d.s.bus.frames


@pytest.mark.parametrize("case", ["login", "generation", "title", "reply", "document", "renew", "switch",
                                   "interrupt", "expiry", "revoked", "seat", "old-device", "not-rendered"])
def test_no_stale_display_after_change(applicant, case):
    a = applicant
    first = a.say("请拉我进release")
    document, reply = first["document"], first["replyId"]
    if case == "login":
        a.session[0] = "user:other"
    if case == "generation":
        a.session[1] += 1
    if case == "reply":
        reply = first["messageId"]
    if case == "document":
        document = "c." + "z" * 26
    if case == "renew":
        a.displayed(first)
    if case == "switch":
        a.connection().forget(reply)
    if case == "interrupt":
        a.say("我想进群")
    if case == "expiry":
        a.daemon.clock.advance(301_000)
    if case == "revoked":
        a.d.r.configure(a.d.r.scope.current(a.d.r.log.read_status(a.d.s.root))[0], None, None)
    if case == "seat":
        a.d.route.local["addedAt"] = "new-seat"
    if case == "old-device":
        a.app.node_id = "other"
    if case == "title":
        a.d.r.live[a.d.agent] = "other-session"
    with pytest.raises(PermissionError):
        if case == "not-rendered":
            a.say("取消", ref=reply)
        else:
            a.connection().displayed(document, reply)
    assert not a.d.s.review() and not a.d.s.delivered


def test_duplicate_operation_is_local_and_never_wakes_a_worker(applicant):
    a = applicant
    op = uuid4().hex
    response = a.say("我想进群", op=op)
    count = len(a.d.s.bus.frames)
    assert a.say("我想进群", op=op) == response
    with pytest.raises(PermissionError):
        a.say("请拉我进release", op=op)
    assert len(a.d.s.bus.frames) == count
    assert len(a.d.rows()) == 2


def test_unknown_is_not_downgraded_to_ordinary_or_replayed(applicant, monkeypatch):
    a = applicant
    op = uuid4().hex
    query = a.d.s.bus.query

    def drop_answer(key, frame, **kwargs):
        answer = query(key, frame, **kwargs)
        return [] if len(a.d.s.bus.frames) == 2 else answer

    monkeypatch.setattr(a.d.s.bus, "query", drop_answer)
    with pytest.raises(RecordOutcomeUnknown):
        a.say("我想进群", op=op)
    with pytest.raises(RecordOutcomeUnknown):
        a.say("我想进群", op=op)
    assert len(a.d.s.bus.frames) == 2 and len(a.d.rows()) == 2
    assert not a.d.s.review() and not a.d.s.delivered


def test_ordinary_unconfigured_contact_consumes_no_turn(applicant):
    a = applicant
    version, _ = a.d.r.scope.current(a.d.r.log.read_status(a.d.s.root))
    a.d.r.configure(version, None, None)
    assert a.say("我想进群") == {"phase": "ordinary"}
    assert len(a.d.s.bus.frames) == 1
    assert not a.d.s.review() and not a.d.s.delivered


def test_two_views_cannot_both_claim_the_same_rendered_reply(applicant):
    from concurrent.futures import ThreadPoolExecutor

    a = applicant
    result = a.say("请拉我进release")

    def attempt(_):
        try:
            return a.displayed(result)
        except PermissionError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(list(filter(bool, pool.map(attempt, range(2))))) == 1
    assert not a.d.s.review() and not a.d.s.delivered


def test_a_missing_applicant_listing_does_not_hide_a_verified_receptionist(applicant, scoped_directory):
    a = applicant
    s = scoped_directory
    s.install(a.app, a.d.route)
    result = a.say("请拉我进release")
    assert result["phase"] == "offered"
    s.current[0] = None
    with pytest.raises(PermissionError):
        a.displayed(result)
    assert not a.d.s.review() and not a.d.s.delivered
