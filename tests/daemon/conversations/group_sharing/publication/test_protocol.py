"""Authenticated reply pairing, independent freshness windows and monotonic per-reader revisions."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import channel, exchange
from mobe.core.app.application.messaging.inbox_surface.groups.remote.publication import projection, sync
from tests.daemon.conversations.group_sharing.publication.test_exchange import (
    GUEST, card, change, eligible, golden_daemon as golden_daemon, pair as pair, shared as shared,
)


def snapshot(shared):
    read = shared.receiver.current()[shared.cid][2]
    data = projection.request(read, shared.route, GUEST, dict(read.projected_joins)[GUEST])
    reply = shared.receiver.channel.send(shared.route, shared.cid, "snapshot-v2", data)
    assert isinstance(reply, dict)
    return read, data, reply


def test_malformed_or_mixed_proof_cannot_replace_a_valid_group_view(shared):
    change(shared, True)
    read, data, reply = snapshot(shared)

    def verify(value):
        return projection.verify(read, shared.route, data, value)

    baseline = verify(reply)
    assert set(baseline) == {shared.block}
    assert not any('recapAdmission' in line or 'operationKey' in line for line in reply['lines'])
    record, = reply['publishedBlocks']
    for field in reply:
        assert verify({key: value for key, value in reply.items() if key != field}) is None
    for field in data:
        wrong = {**data, field: 2.0 if field == 'version' else 'different'}
        assert not shared.receiver.channel.send(shared.route, shared.cid, 'snapshot-v2', wrong)
        assert verify({**reply, **wrong}) is None
    for field in record:
        changed = {key: value for key, value in record.items() if key != field}
        assert verify({**reply, 'publishedBlocks': [changed]}) is None
    for override in (
        {'authorityEpoch': 'other'}, {'lines': reply['lines'][:-1]}, {'lines': reply['lines'] * 2},
        {'publishedBlocks': [record, record]}, {'publishedBlocks': [None]}, {'extra': False},
    ):
        assert verify({**reply, **override}) is None
    for override in (
        {'blockId': read.entries[0].entry_id}, {'author': GUEST}, {'publicationRevision': True},
        {'publicationRevision': -1}, {'contentRevision': 'other'}, {'editedAtMs': 1},
        {'published': 1}, {'publishedBy': None}, {'publishedAtMs': False}, {'published': False},
        {'operationKey': 'private'}, {'conversationId': 'other'},
    ):
        assert verify({**reply, 'publishedBlocks': [{**record, **override}]}) is None
    assert card(shared)['published']


def test_older_publication_cannot_win_after_withdrawal_or_edits(shared):
    change(shared, True)
    read, data, reply = snapshot(shared)
    records = projection.verify(read, shared.route, data, reply)
    published = records[shared.block]
    state = published.state
    other = replace(published, state=replace(state, published_by=GUEST))
    edited = replace(published, edited=1, revision='another')
    assert not other.succeeds(published)
    assert not edited.succeeds(published)
    assert published.succeeds(published)
    change(shared, False)
    read, data, reply = snapshot(shared)
    withdrawn = projection.verify(read, shared.route, data, reply)[shared.block]
    assert withdrawn.succeeds(published) and not published.succeeds(withdrawn)
    later = replace(withdrawn, edited=30, revision='edited')
    assert later.succeeds(withdrawn)
    assert not replace(later, revision='other').succeeds(later)
    assert not replace(later, edited=29).succeeds(later)
    assert not replace(published, state=replace(state, updated_at_ms=withdrawn.state.updated_at_ms + 1)).succeeds(later)
    proof = sync.Confirmation(data)
    assert proof.install({shared.block: withdrawn}, 12)
    assert proof.install(records, 14) and proof.confirmed is None
    assert proof.install({shared.block: later}, 15)
    assert proof.install({}, 16) and proof.confirmed is None
    assert not proof.install({shared.block: withdrawn}, 17)
    assert proof.confirmed is None


def test_history_alone_cannot_renew_publication_and_failed_probes_back_off(shared, monkeypatch):
    clock = [200.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(sync, 'time', timer)
    monkeypatch.setattr(exchange, 'time', timer)
    change(shared, True)
    assert card(shared)['published']
    attempts = []
    real = shared.receiver.channel.send
    monkeypatch.setattr(shared.receiver.channel, 'send', lambda *args, **kwargs: attempts.append(clock[0]))
    for offset in (19, 20, 21, 24, 25, 59, 60):
        clock[0] = 200 + offset
        shared.receiver.sync()
        if offset == 59:
            assert card(shared)['published']
            shared.source.sync()
    assert attempts == [220, 225, 259, 260]
    assert not card(shared)['published'] and eligible(shared)[0] is None
    monkeypatch.setattr(shared.receiver.channel, 'send', real)
    clock[0] = 265
    shared.receiver.sync()
    assert card(shared)['published']
    clock[0] = 319
    assert shared.cid not in shared.receiver.current()


def test_result_must_be_for_this_request_and_within_five_seconds(shared, monkeypatch):
    change(shared, True)
    _, data, _ = snapshot(shared)
    client = shared.receiver.channel
    shared.bus.swap = True
    assert not client.send(shared.route, shared.cid, 'snapshot-v2', data)
    shared.bus.swap = False
    original = shared.bus.query
    clock = [0.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0], time_ns=channel.time.time_ns)
    monkeypatch.setattr(channel, 'time', timer)

    def slow(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] += 5
        return result

    monkeypatch.setattr(shared.bus, 'query', slow)
    assert not client.send(shared.route, shared.cid, 'snapshot-v2', data)

    def late(*args, **kwargs):
        assert kwargs['timeout'] == 1.5
        result = original(*args, **kwargs)
        clock[0] += 1.5
        return result

    monkeypatch.setattr(shared.bus, 'query', late)
    assert not client.send(shared.route, shared.cid, 'snapshot-v2', data, timeout=1.5)


def test_reply_limit_covers_envelope_and_rejects_duplicate_json_fields(shared, monkeypatch):
    change(shared, True)
    _, data, response = snapshot(shared)
    origin = shared.source.channel
    client = shared.receiver.channel
    original = origin.receive
    timer = SimpleNamespace(monotonic=channel.time.monotonic, time_ns=lambda: 1800000000000000000)
    monkeypatch.setattr(channel, 'time', timer)
    candidate = deepcopy(response)
    candidate['lines'] = ['字']
    frame = [channel.PROTOCOL, 1800000000000, shared.cid, 'snapshot-v2-result', 'snapshot-v2', '0' * 64, candidate]
    candidate['lines'][0] += 'a' * (700000 - len(channel._body_bytes(frame)))
    assert len(channel._body_bytes(frame)) == channel.MAX_BYTES == 700000
    monkeypatch.setattr(origin, 'receive', lambda *args: candidate)
    assert client.send(shared.route, shared.cid, 'snapshot-v2', data) == candidate
    candidate['lines'][0] += 'x'
    assert not client.send(shared.route, shared.cid, 'snapshot-v2', data)
    monkeypatch.setattr(origin, 'receive', original)
    encode = channel._body_bytes

    def duplicate(value):
        encoded = encode(value)
        if isinstance(value, list) and len(value) == 7:
            return encoded.replace(b'"version":2', b'"version":3,"version":2')
        return encoded

    monkeypatch.setattr(channel, '_body_bytes', duplicate)
    assert not client.send(shared.route, shared.cid, 'snapshot-v2', data)


def test_projection_omits_unproved_recaps_and_honors_the_exact_admission_order(shared):
    change(shared, True)
    read, data, reply = snapshot(shared)
    authority = shared.source.local().read_status(shared.cid)
    route = replace(shared.route, peer=shared.route.local, local=shared.route.peer)
    allowed = {GUEST: data['joinId']}
    for admission in (None, 'a-later-admission'):
        entries = tuple(replace(row, recap_admission=admission) if row.entry_id == shared.block else row
                        for row in authority.entries)
        result = projection.result(shared.boot.app, replace(authority, entries=entries), route, allowed, data)
        assert result['publishedBlocks'] == [] and result['lines'] == reply['lines']
        assert projection.verify(read, shared.route, data, result) == {}
    join = next(row for row in read.entries if row.entry_id == data['joinId'])
    original = next(row for row in read.entries if row.entry_id == shared.block)
    early = replace(original, entry_id='!', created_at_ms=join.created_at_ms)
    late = replace(original, entry_id='~', created_at_ms=join.created_at_ms)
    same_time = replace(read, entries=(*read.entries, early, late))
    rows = projection.project(same_time, allowed)
    assert early not in rows and late in rows
    assert projection.project(read, {GUEST: 'missing'}) == []


def test_a_changed_route_requires_new_proof_but_keeps_the_withdrawal_version(shared):
    change(shared, True)
    read, data, reply = snapshot(shared)
    change(shared, False)
    current = shared.receiver.publications
    route = replace(shared.route, view={**shared.route.view, 'revision': shared.route.view['revision'] + '-new'})
    with shared.receiver.lock:
        current.received(shared.cid, route, read)
    item = current.by_group[shared.cid][GUEST]
    assert item.scope['routePin'] != data['routePin'] and item.confirmed is None
    item.install(projection.verify(read, shared.route, data, reply), 123)
    assert item.confirmed is None


def test_a_heartbeat_during_a_query_requires_a_new_answer(shared, monkeypatch):
    change(shared, True)
    receiver = shared.receiver
    publications = receiver.publications
    item = publications.by_group[shared.cid][GUEST]
    previous = item.confirmed
    item.due = 0
    original = receiver.channel.send

    def interrupt(*args, **kwargs):
        reply = original(*args, **kwargs)
        shared.source.sent.clear()
        shared.source.sync()
        return reply

    with monkeypatch.context() as patch:
        patch.setattr(receiver.channel, 'send', interrupt)
        receiver.sync()
    assert item.confirmed == previous and not item.retrying and not item.querying
    assert receiver.changed.is_set()
    receiver.sync()
    assert item.confirmed > previous and card(shared)['published']


def test_authenticated_group_publication_contract_sample(shared, monkeypatch):
    change(shared, True)
    sample = Path(__file__).resolve().parents[5] / 'contract/daemon-request/group-publication.example.json'
    template = json.loads(sample.read_text(encoding='utf-8'))
    frames = {}
    encode = channel._body_bytes

    def capture(frame):
        if isinstance(frame, list) and frame[0] == channel.PROTOCOL:
            frames[frame[3]] = frame
        return encode(frame)

    monkeypatch.setattr(channel, '_body_bytes', capture)
    read, data, reply = snapshot(shared)
    request = frames['snapshot-v2']
    response = frames['snapshot-v2-result']
    record, = reply['publishedBlocks']
    values = {
        '$group': shared.cid, '$root': read.entries[0].entry_id, '$join': dict(read.projected_joins)[GUEST],
        '$sentAt': request[1], '$answeredAt': response[1], '$scope': data['scope'], '$seat': data['seat'],
        '$pin': shared.route.pin, '$epoch': projection.epoch(read, shared.route), '$groupLines': reply['lines'],
        '$requestDigest': hashlib.sha256(encode(request)).hexdigest(), '$block': shared.block,
        '$author': read.state.created_by, '$contentDigest': record['contentRevision'],
        '$publishedAt': record['publishedAtMs'],
    }

    def expand(value):
        if isinstance(value, list):
            return [expand(element) for element in value]
        if isinstance(value, dict):
            return {key: expand(field) for key, field in value.items()}
        return values.get(value, value)

    assert expand(template) == {'request': request, 'response': response}


def test_pruning_and_expiry_preserve_the_revision_until_a_new_admission(shared, monkeypatch):
    change(shared, True)
    _, _, old = snapshot(shared)
    change(shared, False)
    receiver = shared.receiver
    direct = receiver.channel.direct
    for prune in (True, False):
        if prune:
            with monkeypatch.context() as patch:
                patch.setattr(direct, "_current", lambda route: False)
                receiver.sync()
        else:
            stamp, route, read = receiver.views[shared.cid]
            receiver.views[shared.cid] = stamp - 60, route, read
            receiver.sync()
        assert shared.cid not in receiver.current()
        shared.source.sent.clear()
        shared.source.sync()
        with monkeypatch.context() as patch:
            patch.setattr(receiver.channel, "send", lambda *args, **kwargs: old)
            receiver.sync()
        assert not card(shared)["published"] and eligible(shared)[0] is None
        shared.source.sent.clear()
        shared.source.sync()
        receiver.sync()
        assert eligible(shared) == ("support", {shared.block})
        assert not card(shared)["published"]


def test_slow_publication_probes_yield_to_history_and_rotate_across_groups(shared, monkeypatch):
    clock = [100.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(exchange, "time", timer)
    monkeypatch.setattr(sync, "time", timer)
    receiver = shared.receiver
    events = []
    original = receiver.local
    route = shared.route
    read = receiver.views[shared.cid][2]
    monkeypatch.setattr(sync.store, "blocked", lambda app, cid, join: False)
    receiver.views.clear()
    receiver.publications.by_group.clear()
    receiver.publications.last_probe = None
    for cid in ("alpha", "beta", "gamma"):
        receiver.views[cid] = clock[0], route, read
        receiver.publications.received(cid, route, read)

    def delayed(route, cid, action, body, *, timeout):
        assert action == "snapshot-v2"
        events.append(cid)
        clock[0] += timeout

    def owned():
        events.append("local")
        return original()

    monkeypatch.setattr(receiver.channel, "send", delayed)
    monkeypatch.setattr(receiver, "local", owned)
    for _ in range(3):
        receiver.sync()
    assert events == ["local", "alpha", "local", "beta", "local", "gamma"]


def test_a_burst_of_expired_groups_preserves_all_same_admission_withdrawals(shared):
    change(shared, True)
    read, data, old = snapshot(shared)
    change(shared, False)
    publications = shared.receiver.publications
    item = publications.by_group[shared.cid][GUEST]
    for number in range(257):
        cid = f"group-{number}"
        publications.by_group[cid] = {GUEST: replace(item)}
        publications.suspend(cid)
    publications.received("group-0", shared.route, read)
    resumed = publications.by_group["group-0"][GUEST]
    resumed.install(projection.verify(read, shared.route, data, old), 200)
    assert resumed.confirmed is None
    publications.forget("group-1")
    assert "group-1" not in publications.inactive


def test_a_healthy_reader_stays_current_with_many_timing_out_peers(shared, monkeypatch):
    clock = [100.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(exchange, "time", timer)
    monkeypatch.setattr(sync, "time", timer)
    monkeypatch.setattr(sync.store, "blocked", lambda app, cid, join: False)
    change(shared, True)
    receiver = shared.receiver
    original = receiver.channel.send
    _, route, read = receiver.views[shared.cid]
    slow = {f"slow-{i}" for i in range(13)}
    attempted = set()

    def send(route, cid, action, body, *, timeout):
        if cid == shared.cid:
            return original(route, cid, action, body, timeout=timeout)
        attempted.add(cid)
        clock[0] += timeout
        return None

    monkeypatch.setattr(receiver.channel, "send", send)
    for _ in range(18):
        for cid in slow | {shared.cid}:
            receiver.views[cid] = clock[0], route, read
            receiver.publications.received(cid, route, read)
        receiver.sync()
        assert card(shared)["published"]
        clock[0] += 1
    assert attempted == slow


@pytest.mark.parametrize(('before', 'latency', 'heartbeat'), [
    (13, 0.0, False), (8, 2.0, False), (8, 2.0, True), (13, 2.0, True),
])
def test_renewals_cannot_starve_the_healthy_reader(shared, monkeypatch, before, latency, heartbeat):
    clock = [100.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(exchange, 'time', timer)
    monkeypatch.setattr(sync, 'time', timer)
    monkeypatch.setattr(sync.store, 'blocked', lambda app, cid, join: False)
    change(shared, True)
    receiver = shared.receiver
    publications = receiver.publications
    _, route, read = receiver.views[shared.cid]
    healthy = publications.by_group[shared.cid][GUEST]
    slow = {f'slow-{index}' for index in range(13)}
    for index, cid in enumerate(sorted(slow)):
        publications.by_group[cid] = {GUEST: replace(healthy, confirmed=99.0 if index < before else 100.5)}
    requested = set()
    renewals = []
    original = receiver.channel.send

    def delayed(route, cid, action, body, *, timeout=5.0):
        if cid == shared.cid:
            if heartbeat and not renewals:
                refreshed = replace(read)
                receiver.views[cid] = clock[0], route, refreshed
                publications.received(cid, route, refreshed)
            renewals.append(clock[0])
            clock[0] += min(latency, timeout)
            if timeout < latency:
                return False
            return original(route, cid, action, body, timeout=timeout)
        requested.add(cid)
        clock[0] += timeout
        return False

    monkeypatch.setattr(receiver.channel, 'send', delayed)
    clock[0] = 121.0
    while clock[0] < 185:
        for cid in slow | {shared.cid}:
            receiver.views[cid] = clock[0], route, read
            publications.received(cid, route, read)
        receiver.changed.clear()
        receiver.sync()
        assert card(shared)['published'], (clock[0], renewals, healthy.confirmed, healthy.retrying)
        if not latency or not receiver.changed.is_set():
            clock[0] += 5
    assert requested == slow
    assert healthy.confirmed > 150
