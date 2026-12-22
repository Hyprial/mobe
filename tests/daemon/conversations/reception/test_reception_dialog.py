"""A point-to-point exchange consumes admission questions without worker deliveries."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.domain.messaging.interface import RecordOutcomeUnknown
from tests.daemon.conversations.group_sharing.test_admission_authority import service as service
from tests.daemon.conversations.reception.test_reception_scope import reception as reception
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.fixture
def dialog(reception):
    r = reception
    s, route = r.s, r.s.route
    member = s.second.reception
    client = uuid4().hex
    agent = r.address

    def probe():
        return member.query_peer(route, agent, "probe", {})["version"]

    def packet(text, previous=None, **changes):
        return {**dict(text=text, id=uuid4().hex, at=authority._now(), client=client,
                       version=probe(), previous=previous), **changes}

    def send(data):
        return member.query_peer(route, agent, "message", data)

    def say(text, previous=None):
        return send(packet(text, previous))

    def rows():
        return [row for entries in r.app._conversation_documents.known_cells().values() for row in entries]

    return SimpleNamespace(**locals())


def test_available_only_while_published_never_lists_root_or_settings(dialog):
    d = dialog
    assert d.probe() is None
    version = d.r.configure()
    available = d.member.query_peer(d.route, d.agent, "probe", {})
    assert set(available) == {"version"} and len(available["version"]) == 64
    assert version not in str(available) and d.s.root not in str(available)
    d.r.live.clear()
    assert d.probe() is None
    assert not d.s.review() and not d.s.delivered


def test_same_dm_followup_and_exact_restatement_no_worker_or_application(dialog):
    d = dialog
    d.r.configure()
    start = d.packet("我想进群")
    prompt = d.send(start)
    assert prompt["phase"] == "prompt" and prompt["reply"]["text"] == "请告诉我群的完整名称"
    assert d.s.root not in str(prompt) and "release" not in str(prompt)
    question = d.packet("release", prompt["ref"])
    answer = d.send(question)
    assert answer["phase"] == "offered" and answer["ref"] != prompt["ref"]
    text = answer["reply"]["text"]
    for value in ("release", d.agent, d.s.root, "support", "@" + d.r.app.owner, "确认加入", "取消", "审批"):
        assert value in text
    assert answer["ref"] not in text and "request" not in answer
    assert answer["expiresAt"] == answer["reply"]["at"] + 300_000
    rows = sorted(d.rows(), key=lambda row: row.created_at_ms)
    assert [row.message_id for row in rows] == [
        start["id"], prompt["reply"]["id"], question["id"], answer["reply"]["id"]]
    assert len({row.cell_id for row in rows}) == len({row.conversation_id for row in rows}) == 1
    assert rows[0].sender == "user:" + d.route.local["uid"] and rows[0].recipient == d.agent
    assert rows[1].sender == d.agent and rows[1].recipient == rows[0].sender
    assert not d.s.review() and not d.s.delivered
    assert all(b"release" not in frame for frame in d.s.bus.frames)
    assert d.r.log.read_status(d.s.root).state.member("user:guest") is None


def test_direct_intent_partial_title_and_cancel(dialog):
    d = dialog
    d.r.configure()
    for title in ("releas", "Release", "release ", "Ｒelease"):
        result = d.say("请拉我进" + title)
        assert result["phase"] == "unavailable"
        assert d.s.root not in str(result) and "release" not in str(result)
    result = d.say("请拉我进release")
    assert result["phase"] == "offered"
    canceled = d.say("取消", result["ref"])
    assert canceled["phase"] == "canceled"
    with pytest.raises(RecordOutcomeUnknown):
        d.say("确认", result["ref"])
    assert not d.s.review() and not d.s.delivered


@pytest.mark.parametrize("text", [
    "确认加入", "release", "我不想进群", "不要拉我进release", "转发：我想进群", ">我想进群",
    "“我想进群”", "例如：请拉我进release", "请拉我进release和beta", "我想进群\n确认", "你好",
])
def test_ordinary_or_ambiguous_text_is_never_a_restricted_command(dialog, text):
    d = dialog
    d.r.configure()
    with pytest.raises(RecordOutcomeUnknown):
        d.say(text)
    assert not d.s.review() and not d.s.delivered


@pytest.mark.parametrize("change", [
    "session", "organization", "seat", "version", "login", "other", "revoke", "time", "replay", "plain",
])
def test_old_prompt_never_authorizes_a_new_target(dialog, change, monkeypatch):
    d = dialog
    version = d.r.configure()
    start = d.packet("我想进群")
    prompt = d.send(start)
    data = d.packet("release", prompt["ref"])
    if change == "session":
        d.r.live[d.agent] = "session-2"
    if change == "organization":
        d.route.view["tailnetId"] = "another"
    if change == "seat":
        d.route.local["addedAt"] = "readmitted"
    if change == "version":
        d.r.configure(version)
    if change == "login":
        data["client"] = uuid4().hex
    if change == "other":
        d.say("请拉我进release")
    if change == "revoke":
        d.r.configure(version, None, None)
    if change == "time":
        monkeypatch.setattr(authority, "_now", lambda: prompt["expiresAt"])
        data["at"] = prompt["expiresAt"]
    if change == "replay":
        data["id"] = start["id"]
    if change == "plain":
        data["from"] = "user:other"
    with pytest.raises(RecordOutcomeUnknown):
        d.send(data)
    assert not d.s.review() and not d.s.delivered


def test_stale_sealed_response_does_not_match_even_on_same_connection(dialog):
    d = dialog
    d.r.configure()
    assert d.probe()
    d.s.bus.swap = True
    with pytest.raises(RecordOutcomeUnknown):
        d.probe()


def test_no_receipt_when_authority_cannot_persist_original(dialog, monkeypatch):
    d = dialog
    d.r.configure()
    with monkeypatch.context() as patch, pytest.raises(RecordOutcomeUnknown):
        patch.setattr(d.r.app, "_conversation_recorder", None)
        d.say("请拉我进release")
    assert not d.s.review() and not d.s.delivered


def test_restrict_title_probes_for_the_same_seat_and_device(dialog):
    d = dialog
    d.r.configure()
    for number in range(12):
        result = d.say("请拉我进release" + str(number))
        assert result["phase"] == "unavailable" and d.s.root not in str(result)
    with pytest.raises(RecordOutcomeUnknown):
        d.say("请拉我进release")
    d.s.boot.advance(60_001)
    assert d.say("请拉我进release")["phase"] == "offered"
    assert not d.s.review() and not d.s.delivered


def test_response_body_never_valid_on_the_other_channel_or_in_another_direction(dialog):
    d = dialog
    d.r.configure()
    result = d.say("请拉我进release")
    assert result["phase"] == "offered"
    group = d.s.first.channel
    key = group.key(d.r.app.node_id)
    for frame in [*d.s.bus.frames, d.s.bus.last]:
        assert not list(group.answer(key, frame))
    wire = d.s.first.reception
    assert not list(wire.answer(wire.key(d.r.app.node_id), d.s.bus.last))
    assert not list(wire.answer(wire.key(d.r.app.node_id), d.s.bus.frames[-1]))
    assert len(d.rows()) == 2 and not d.s.review() and not d.s.delivered


@pytest.mark.parametrize("invalid", ["body", "incomplete", "edit", "interruption"])
def test_only_current_unedited_original_can_continue_a_prompt(dialog, monkeypatch, invalid):
    from dataclasses import replace
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import originals

    d = dialog
    d.r.configure()
    prompt = d.say("我想进群")
    get = originals.read_record_cell

    def modified(*args, **kwargs):
        read = get(*args, **kwargs)
        last = max(read.entries, key=lambda row: row.created_at_ms)
        if invalid == "incomplete":
            return replace(read, pending=True)
        if invalid == "edit":
            return replace(read, overlays=replace(read.overlays, edits={last.message_id: object()}))
        if invalid == "body":
            return replace(read, entries=tuple(replace(row, body=b"changed") for row in read.entries))
        return replace(read, entries=(*read.entries, replace(last, message_id="intervening")))

    monkeypatch.setattr(originals, "read_record_cell", modified)
    with pytest.raises(RecordOutcomeUnknown):
        d.say("release", prompt["ref"])
    assert len(d.rows()) == 2 and not d.s.review() and not d.s.delivered


def test_display_binds_the_owner_written_org_name_and_keeps_the_org_key(dialog):
    d = dialog
    d.r.configure()
    space = d.route.view["spaceId"]
    d.s.boot.fs.update_space_meta(space, {"orgName": "青禾协作"})
    before = d.probe()
    answer = d.say("请拉我进release")
    assert answer["phase"] == "offered"
    text = answer["reply"]["text"]
    assert "\u2068青禾协作\u2069" in text and "\u2068support\u2069" in text
    d.s.boot.fs.update_space_meta(space, {"orgName": "青禾新组织"})
    assert d.probe() != before
    assert not d.s.review() and not d.s.delivered


def test_message_budget_also_charges_confirmations(dialog):
    d = dialog
    d.r.configure()
    from mobe.core.app.application.messaging.inbox_surface.groups.remote.reception import dialog as turns

    peer = d.r.route
    for index in range(12):
        turns._admit(d.r.app, peer, "message" if index % 2 else "confirm", uuid4().hex, 12)
    with pytest.raises(PermissionError):
        turns._admit(d.r.app, peer, "message", uuid4().hex, 12)
