"""A different account asks the root writer to leave one verified admission."""

from dataclasses import replace
import time

import pytest

from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups.remote import channel, seats
from tests.daemon.conversations.group_sharing.removed_reason.test_removed_reason import (
    ADD, BOT, GUEST, _join, _remove, golden_daemon as golden_daemon, pair as pair, requests,
)


def _root(pair):
    return requests.group_log(pair.boot.app).read_status(pair.cid)


def _request(pair, member=GUEST):
    read = _root(pair)
    root = next(row.entry_id for row in read.entries if row.system and row.system.event == "created")
    join = dict(read.state.join_ids)[member]
    scope, seat = seats.scope(pair.route), seats.binding(pair.route)
    op = requests._entry_id(pair.cid, "leave", member, root, join, scope, seat, read.root_writer)
    return dict(rootId=root, joinId=join, scope=scope, seat=seat, operationId=op)


def _ask(pair, data, action="leave"):
    return pair.receiver.channel.send(pair.route, pair.cid, action, data)


def _response(data, status, entry=None):
    result = {name: data[name] for name in ("rootId", "joinId", "operationId")}
    result["status"] = status
    if entry:
        result.update(entryId=entry.entry_id, createdAtMs=entry.created_at_ms)
    return result


def test_only_root_commits_self_leave_and_answers_without_a_roster(pair):
    _join(pair, agent=True)
    data, original = _request(pair), _root(pair)
    assert _ask(pair, data, "leave-check") == _response(data, "active")
    assert _root(pair) == original
    answer = _ask(pair, data)
    current = _root(pair)
    assert len(current.entries) == len(original.entries) + 1
    last = current.entries[-1]
    assert last.created_at_ms > original.entries[-1].created_at_ms
    assert last.entry_id == data["operationId"]
    assert last.writer == pair.boot.app.node_id
    assert last.system.event == "member-left" and last.system.member_id == last.sender == GUEST
    assert current.state.member(GUEST) is None and current.state.member(BOT)
    assert answer == _response(data, "left", last)
    assert _ask(pair, data) == _ask(pair, data, "leave-check") == answer
    assert _root(pair) == current


@pytest.mark.parametrize("field", ["operationId", "memberId", "joinId", "scope", "seat", "rootId",
                                  "event", "entry", "actor", "agent", "creator", "device", "old-seat"])
def test_only_current_authenticated_member_can_address_their_own_join(pair, field):
    _join(pair, agent=True)
    original = _root(pair)
    if field in ("agent", "creator"):
        data = _request(pair, BOT if field == "agent" else original.state.created_by)
    else:
        data = _request(pair)
        if field == "device":
            pair.route.view["authorityDeviceId"] = "other"
        elif field == "old-seat":
            pair.route.local["addedAt"] = "again"
        else:
            data[field] = "forged"
    assert not _ask(pair, data, "leave-check")
    assert not _ask(pair, data)
    assert _root(pair) == original


@pytest.mark.parametrize("already_left", [True, False])
def test_first_end_wins_and_old_admission_cannot_touch_readmission(pair, already_left):
    _join(pair)
    data = _request(pair)
    if already_left:
        assert _ask(pair, data)
    else:
        _remove(pair, sync=False)
    ended = _root(pair)
    expected = _response(data, "left" if already_left else "removed", ended.entries[-1])
    assert _ask(pair, data) == _ask(pair, data, "leave-check") == expected
    assert _root(pair) == ended
    pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="again")
    new = _root(pair)
    assert _request(pair)["operationId"] != data["operationId"]
    assert _ask(pair, data) == _ask(pair, data, "leave-check") == _response(data, "superseded")
    assert _root(pair) == new
    _remove(pair, key="after", sync=False)
    assert _ask(pair, data) == _response(data, "superseded")


def test_stale_or_empty_reply_cannot_confirm_leave(pair, monkeypatch):
    _join(pair)
    data = _request(pair)
    assert _ask(pair, data, "leave-check")
    pair.bus.swap = True
    assert not _ask(pair, data, "leave-check")
    assert not _ask(pair, data)
    assert _root(pair).state.member(GUEST) is None
    pair.bus.swap = False
    assert _ask(pair, data)["status"] == "left"
    answer = pair.receiver.channel.direct
    monkeypatch.setattr(answer, "_open", lambda *args: {"binding": {}, "payload": ""})
    assert not _ask(pair, data)


def test_unverified_route_at_commit_is_refused(pair, monkeypatch):
    _join(pair)
    original = _root(pair)
    monkeypatch.setattr(seats, "can_manage", lambda app, read: False)
    assert not _ask(pair, _request(pair))
    assert original == _root(pair)


def test_newer_membership_between_validation_and_commit(pair, monkeypatch):
    _join(pair)
    data = _request(pair)
    log = pair.source.local()
    commit = log.append

    def race(*args, **kwargs):
        monkeypatch.setattr(log, "append", commit)
        _remove(pair, sync=False)
        pair.boot.call(ADD, conversationId=pair.cid, member="org/support/" + GUEST, idempotencyKey="again")
        return commit(*args, **kwargs)

    monkeypatch.setattr(log, "append", race)
    assert _ask(pair, data) == _response(data, "superseded")
    assert _root(pair).state.member(GUEST)
    assert all(entry.entry_id != data["operationId"] for entry in _root(pair).entries)


@pytest.mark.parametrize("defect", ["group", "time", "id", "operation", "join", "status", "stamp",
                                    "payload", "digest", "direction", "identity", "fields", "action"])
def test_invalid_result_cannot_complete_pending_request(pair, defect, monkeypatch):
    _join(pair)
    data = _request(pair)
    direct = pair.source.channel.direct
    seal = direct._seal

    def altered(route, purpose, signed, body):
        import json

        proto, _, cid, kind, action, digest, result = json.loads(body)
        stamp = time.time_ns() // 1_000_000
        mid = signed["messageId"]
        if defect == "group":
            cid = "other"
        if defect == "time":
            stamp -= 35_000
        if defect == "id":
            mid = "wrong"
        if defect == "operation":
            result["operationId"] = "wrong"
        if defect == "join":
            result["joinId"] = "wrong"
        if defect == "status":
            result["status"] = "left"
        if defect == "stamp":
            result.update(status="removed", entryId="unknown", createdAtMs=True)
        if defect == "payload":
            kind = "post"
        if defect == "digest":
            digest = "a" * 64
        if defect == "fields":
            result["members"] = []
        if defect == "action":
            action = "leave"
        body = channel._body_bytes([proto, stamp, cid, kind, action, digest, result])
        binding = channel._binding(route, cid, mid, body, incoming=defect == "direction")
        if defect == "identity":
            binding["recipientUid"] = "someone"
        return seal(route, purpose, binding, body)

    monkeypatch.setattr(direct, "_seal", altered)
    assert not _ask(pair, data, "leave-check")
    assert _root(pair).state.member(GUEST)


def test_two_devices_one_exit_even_when_other_device_submits_during_commit(pair, monkeypatch):
    _join(pair)
    data = _request(pair)
    authority = pair.boot.app
    first = peer.routes_for(authority)[0]
    second = replace(first, peer={**first.peer, "deviceId": "another", "serverPublic": "second",
                                  "masterPublic": "second-master"})
    routes = peer.routes_for
    monkeypatch.setattr(peer, "routes_for", lambda app, **kw: [first, second] if app is authority else routes(app, **kw))
    original = _root(pair)
    log = pair.source.local()
    append = log.append
    notifications = []
    monkeypatch.setattr(log, "_on_commit", lambda *args: notifications.append(args))
    other = []

    def interleave(*args, **kwargs):
        monkeypatch.setattr(log, "append", append)
        other.append(pair.source.receive(second, pair.cid, "leave", data))
        return append(*args, **kwargs)

    monkeypatch.setattr(log, "append", interleave)
    first_answer = _ask(pair, data)
    assert first_answer["status"] == "left" and other == [first_answer]
    assert len(_root(pair).entries) == len(original.entries) + 1
    assert len(notifications) == 1


@pytest.mark.parametrize("interleave", ["remove", "lost-seat", "stale", "busy"])
def test_write_conflict_rechecks_current_authority_and_original_admission(pair, monkeypatch, interleave):
    _join(pair)
    data = _request(pair)
    log = pair.source.local()
    commit = log.append
    attempts = []

    def race(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1 or interleave == "busy":
            if interleave == "remove":
                with monkeypatch.context() as temporarily:
                    temporarily.setattr(log, "append", commit)
                    _remove(pair, sync=False)
            if interleave == "lost-seat":
                pair.route.local["addedAt"] = "replacement"
            raise log.RetryMemberWrite
        return commit(*args, **kwargs)

    monkeypatch.setattr(log, "append", race)
    result = _ask(pair, data)
    if interleave == "remove":
        assert result["status"] == "removed" and len(attempts) == 1
    elif interleave == "stale":
        assert result["status"] == "left" and len(attempts) == 2
    else:
        assert not result and _root(pair).state.member(GUEST)
        assert len(attempts) == (2 if interleave == "busy" else 1)
