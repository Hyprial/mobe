"""The daemon may leave a native thread running and rebind its two authorities."""

import asyncio
from contextlib import contextmanager
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from websockets.exceptions import ConnectionClosedOK

from mobe.core.domain.cells import new_run_ledger
from mobe.core.edge.adapters.harness.codex import carrier as adapter
from mobe.core.edge.api import invoke_member_report
from mobe.core.runtime.harness import MemberCarrierBinding, MemberCarrierReports
from tests.daemon.harnesses.interactive.member_channel.inbox_support import open_member_inbox

from .support import ACTOR, THREAD_ID, FakeAppServer, RecordingDaemon, carrier_app_server


class SubmissionPort:
    def __init__(self, launch='launch-a'):
        self.launch = launch
        self.rows = {}
        self.lock = Lock()
        self.confirmations = []

    def reserve(self, delivery_id, message_ids, cursor, *, expected_attempt=0):
        assert delivery_id == message_ids[0] and cursor
        with self.lock:
            row = self.rows.get(delivery_id)
            if row is None:
                assert expected_attempt == 0
                assert not any(set(message_ids).intersection(r['messageIds']) for r in self.rows.values())
                row = self.rows[delivery_id] = dict(seq=len(self.rows) + 1, deliveryId=delivery_id,
                    launchId=self.launch, messageIds=list(message_ids), batchCursor=cursor, attempt=0)
            elif (row['state'] != 'retry_authorized' or row['attempt'] != expected_attempt
                  or row['messageIds'] != list(message_ids) or row['batchCursor'] != cursor):
                return {'reserved': False, 'attempt': None}
            row.update(state='unknown', attempt=expected_attempt + 1, turnId=None)
            return {'reserved': True, 'attempt': row['attempt']}

    def confirm(self, delivery_id, attempt, turn_id):
        with self.lock:
            row = self.rows[delivery_id]
            self.confirmations.append((delivery_id, attempt, turn_id))
            if row['state'] != 'unknown' or row['attempt'] != attempt:
                return False
            row.update(state='confirmed', turnId=turn_id)
            return True

    def deliveries(self, *, after=0, limit=100):
        with self.lock:
            return [dict(r) for r in self.rows.values() if r.get('member', 'primary') == 'primary' and r['seq'] > after][:limit]

    def worker_params(self, method, params):
        if method == 'message.pending.batch':
            assert not params or set(params) == {'cursor'}
            with self.lock:
                if not params and self.rows:
                    return {'afterCursor': next(reversed(self.rows.values()))['batchCursor']}
        return params


@pytest.mark.parametrize('ticket', [{'reserved': False, 'attempt': 1}, {'reserved': True, 'attempt': 2}, None])
def test_no_native_request_without_current_inbox_ticket(ticket):
    port = SubmissionPort()
    def reserve(*args, **kwargs):
        if ticket is None:
            raise ConnectionError('reserve response unavailable')
        return ticket
    port.reserve = reserve
    submissions = adapter.MemberSubmissions(port, SimpleNamespace(launch_id='launch-a'))
    delivery = adapter.HarnessDelivery('key', 'key', 'from', ACTOR, 'text', batch_cursor='frozen', message_ids=('key',))
    with pytest.raises(ConnectionError):
        submissions.start(SimpleNamespace(start_turn=lambda *a, **k: pytest.fail('unreserved send')), delivery, lambda: False)
    assert not port.confirmations


def test_incomplete_inbox_history_never_invalidates_a_cached_attempt(tmp_path):
    port = SubmissionPort()
    binding = MemberCarrierBinding(ACTOR, 'primary', 'launch-a', THREAD_ID, 4242, 'birth')
    visited = []

    def page(*, after, limit):
        visited.append(after)
        if after:
            raise ConnectionError('second page unavailable')
        return [dict(seq=i, state='unknown', launchId=port.launch, deliveryId=f'k{i}', batchCursor=f'c{i}',
                     messageIds=[f'k{i}'], attempt=1, turnId=None) for i in range(1, limit + 1)]

    port.deliveries = page
    cache = tmp_path / 'launch' / 'carrier.db'
    store = adapter.CodexCarrierStore(cache)
    try:
        delivery = adapter.HarnessDelivery('key', 'key', 'sender', ACTOR, 'text', batch_cursor='original', message_ids=('key',))
        store.record_fetched(ACTOR, THREAD_ID, delivery, 'request')
        store.record_status_unknown(ACTOR, 'key', 0)
        with pytest.raises(ConnectionError, match='second page'):
            adapter.MemberSubmissions(port, binding).recover(store, ACTOR, THREAD_ID, adapter.CarrierTurnOwnership())
        assert [(r.state, r.delivery.batch_cursor) for r in store.load(ACTOR, THREAD_ID)] == [('STATUS_UNKNOWN', 'original')]
        assert visited == [0, 100]
    finally:
        store.close()


def test_member_requires_bound_submission_port(tmp_path):
    binding = MemberCarrierBinding(ACTOR, 'primary', 'launch-a', THREAD_ID, 4242, 'birth')
    with pytest.raises(ValueError, match='submission port'):
        adapter.create_member_carrier(SimpleNamespace(cwd=tmp_path), binding=binding, report_request=None,
                                      worker_request=None, state_path=tmp_path / 'db', submission_port=None)


@pytest.mark.parametrize('other_member', [False, True], ids=['cache-only-unknown', 'other-member-unknown'])
def test_new_work_never_hidden_by_local_or_neighboring_record(tmp_path, socket_root, other_member):
    native = FakeAppServer(socket_root / 'app.sock', cwd=tmp_path)
    worker = RecordingDaemon()
    port = SubmissionPort()
    cache = tmp_path / 'launch' / 'carrier.db'
    binding = MemberCarrierBinding(ACTOR, 'primary', 'launch-a', THREAD_ID, 4242, 'birth')
    worker.add_pending({'messageId': 'new'})
    if other_member:
        port.rows['other'] = dict(seq=1, member='neighbor', messageIds=['other'], state='unknown', batchCursor='their-cursor')
        worker.add_pending({'messageId': 'other'})
    else:
        store = adapter.CodexCarrierStore(cache)
        try:
            delivery = adapter.HarnessDelivery('new', 'new', 'sender', ACTOR, 'stale text', batch_cursor='bogus', message_ids=('new',))
            store.record_fetched(ACTOR, THREAD_ID, delivery, 'request')
            store.record_status_unknown(ACTOR, 'new', 0)
        finally:
            store.close()

    def scoped(method, params):
        params = port.worker_params(method, params)
        result = worker.request(method, params)
        if method == 'message.pending.list':
            result['messages'] = [r for r in result['messages'] if r['messageId'] != 'other']
        if method == 'message.pending.batch' and (params.get('afterCursor') == 'their-cursor' or params.get('cursor') == 'fresh'):
            rows = [r for r in result['items'] if r['messageId'] == 'new']
            result.update(items=rows, itemCount=len(rows), cursor='fresh', delivery={'text': 'new'})
        return result

    native.start()
    try:
        with open_member_inbox(tmp_path) as inbox:
            reports = MemberCarrierReports(binding, 'epoch', new_run_ledger(), inbox=inbox, drain_member_turns=lambda: None)
            server = carrier_app_server(native.socket_path, cwd=tmp_path, external=True)
            carrier = adapter.create_member_carrier(server, binding=binding, worker_request=scoped,
                report_request=lambda m,p: invoke_member_report(reports, m, p), submission_port=port, state_path=cache, poll_seconds=0.01)
            carrier.start()
            try:
                assert worker.wait_for(lambda: len(port.confirmations) == 1)
                assert native.start_request_ids == ['mobe:1:new']
                assert not any(p.get('cursor') == 'their-cursor' or 'bogus' in p.values() for p in worker.of('message.pending.batch'))
                assert worker.of('message.pending.batch')[0] == ({'afterCursor': 'their-cursor'} if other_member else {})
                assert port.rows['new']['messageIds'] == ['new']
            finally:
                carrier.stop(disconnect=server.disconnect)
    finally:
        native.stop()


@pytest.mark.parametrize('confirmed', [True, False], ids=['confirmed-missing-cache', 'stale-confirmation'])
def test_only_current_confirmed_attempt_can_settle(tmp_path, socket_root, confirmed):
    worker, port = RecordingDaemon(), SubmissionPort()
    worker.add_pending({'messageId': 'key'})
    binding = MemberCarrierBinding(ACTOR, 'primary', 'launch-a', THREAD_ID, 4242, 'birth')
    native = FakeAppServer(socket_root / 'app.sock', cwd=tmp_path)
    native.start()
    try:
        with open_member_inbox(tmp_path) as inbox:
            for epoch in ('first', 'second'):
                reports = MemberCarrierReports(binding, epoch, new_run_ledger(), inbox=inbox, drain_member_turns=lambda: None)
                server = carrier_app_server(native.socket_path, cwd=tmp_path, external=True)
                if not confirmed:
                    def advance(_turn):
                        with port.lock:
                            port.rows['key'].update(attempt=2, launchId='other-launch')
                    native.on_turn_start = advance
                carrier = adapter.create_member_carrier(server, binding=binding, worker_request=worker.request,
                    report_request=lambda m,p: invoke_member_report(reports, m, p), submission_port=port,
                    state_path=tmp_path / epoch / 'empty.db', poll_seconds=0.01)
                carrier.start()
                try:
                    if epoch == 'first':
                        assert worker.wait_for(lambda: port.confirmations == [('key', 1, 'turn-native-1')])
                        if not confirmed:
                            assert worker.wait_for(lambda: any(s.stage == 'STATUS_UNKNOWN' and not s.turn_id
                                                          for s in carrier._carrier_runtime.snapshots()))
                    else:
                        native.end_turn('turn-native-1')
                        lists = len(worker.of('message.pending.list'))
                        assert worker.wait_for(lambda: len(worker.of('message.pending.list')) >= lists + 4)
                        if confirmed:
                            assert worker.wait_for(lambda: worker.of('message.ack') == [{'messageId': 'key'}])
                        else:
                            assert not worker.of('message.ack')
                    assert native.start_request_ids == ['mobe:1:key']
                finally:
                    carrier.stop(disconnect=server.disconnect)
    finally:
        native.stop()


def test_fake_server_broadcast_after_carrier_left(tmp_path):
    native = FakeAppServer(tmp_path / "server.sock")
    received = []

    class Departed:
        async def send(self, payload):
            raise ConnectionClosedOK(None, None)

    class Present:
        async def send(self, payload):
            received.append(payload)

    native.clients.update((Departed(), Present()))
    asyncio.run(native._broadcast("native-event"))
    assert received == ["native-event"]


@pytest.mark.parametrize(("snapshot", "known", "complete"), [
    ({"id": THREAD_ID, "status": {"type": "idle"}}, set(), True),
    ({"id": THREAD_ID, "status": {"type": "idle"}}, {"pending"}, False),
    ({"id": THREAD_ID, "status": {"type": "active"}, "turns": []}, set(), False),
    ({"id": "another-thread", "status": {"type": "idle"}, "turns": []}, set(), False),
    ({"id": THREAD_ID, "status": {"type": "idle"}, "turns": "malformed"}, set(), False),
    ({"id": THREAD_ID, "status": {"type": "idle"}, "turns": [{"id": "bad", "status": []}]}, set(), False),
])
def test_private_refresh_requires_exact_native_evidence(snapshot, known, complete):
    binding = MemberCarrierBinding(ACTOR, "primary", "launch-c", THREAD_ID, 4242, "birth")
    sent = []

    def report(method, params):
        sent.append((method, params))
        return {"ok": True, "daemonEpoch": "daemon", "ready": True, "applied": True}

    channel = adapter.MemberTurnChannel(binding, report, SimpleNamespace(read_thread_snapshot=lambda: snapshot))
    channel.refresh(True, known)
    name, params = sent[-1]
    assert name == "agent.member.turn.refresh"
    assert params["capabilities"]["wholeSessionTurns"] is complete
    assert {r["reportId"] for r in params["openRuns"]} == known


def test_member_rebind_keeps_receipts_and_refreshes_live_native_turns(tmp_path, socket_root):
    native = FakeAppServer(socket_root / "app.sock", cwd=tmp_path)
    native.emit_native_events = True
    binding = MemberCarrierBinding(ACTOR, "primary", "launch-a", THREAD_ID, 4242, "birth")
    worker = RecordingDaemon()
    calls = []
    drains = []
    submissions = SubmissionPort()

    def scoped(method, params):
        calls.append((method, dict(params)))
        assert method in {"message.pending.list", "message.pending.batch", "message.settle_hint", "message.ack"}
        assert not {"actor", "sessionRef", "member"}.intersection(params)
        params = submissions.worker_params(method, params)
        result = worker.request(method, params)
        if method == "message.settle_hint" and params["messageId"] == "kept":
            result.update(hint="keep", pending=True)
        if method == "message.pending.batch":
            cursor = params.get("cursor") or ("c2" if params.get("afterCursor") == "c1" else "c1")
            rows = [r for r in result["items"] if (cursor != "c2" or r["messageId"] == "m2")]
            result.update(cursor=cursor, items=rows, itemCount=len(rows),
                          delivery={"text": " ".join(r["messageId"] for r in rows)})
        return result

    @contextmanager
    def mount(epoch):
        reports = MemberCarrierReports(binding, epoch, new_run_ledger(), inbox=inbox,
                                      drain_member_turns=lambda: drains.append(epoch))
        events = []

        def report(method, params):
            result = invoke_member_report(reports, method, params)
            events.append((method.removeprefix("agent.member."), params))
            return result

        server = carrier_app_server(native.socket_path, cwd=tmp_path, external=True)
        carrier = adapter.create_member_carrier(
            server, binding=binding, report_request=report, worker_request=scoped, submission_port=submissions,
            state_path=tmp_path / "launch" / "carrier.sqlite3", poll_seconds=0.02,
        )
        carrier.start()
        try:
            assert server.pid is None and carrier.running
            yield events, reports
        finally:
            disconnects = []

            def disconnect():
                assert carrier._stop.is_set()
                disconnects.append(True)
                server.disconnect()

            carrier.stop(disconnect=disconnect)
            assert disconnects == [True]
            with pytest.raises(ConnectionError):
                server.subscribe_thread()

    native.start()
    try:
        with open_member_inbox(tmp_path) as inbox:
            with mount("epoch-a") as (events, reports):
                assert worker.wait_for(lambda: reports.open_turns()[1]), events
                native.begin_tui_turn("typed")
                assert worker.wait_for(lambda: "typed" in reports.open_turns()[2]), events
                worker.add_pending({"messageId": "m1", "from": "requester", "intent": "reply"},
                                   {"messageId": "kept", "from": "requester", "intent": "request"})
                assert worker.wait_for(lambda: any(
                    name == "turn.started" and p.get("deliveryId") == "m1" for name, p in events
                )), events
                turn = next(p["reportId"] for name, p in events if p.get("deliveryId") == "m1")
                producer = reports.producer
            assert "turn/interrupt" not in native.methods()
            native.end_turn("typed", "interrupted")
            with mount("epoch-b") as (events, reports):
                assert worker.wait_for(lambda: reports.open_turns()[1:] == (True, {turn})), events
                assert reports.producer != producer
                assert any(name == "turn.refresh" and p["daemonEpoch"] == "epoch-b"
                           and {r["reportId"] for r in p["openRuns"]} == {turn}
                           and p["capabilities"]["wholeSessionTurns"] for name, p in events)
                assert worker.wait_for(lambda: any(name == "turn.ended" and p["reportIds"] == ["typed"]
                                                   and p["status"] == "failed" for name, p in events)), events
                worker.add_pending({"messageId": "m2", "intent": "request", "from": "requester"})
                assert worker.wait_for(lambda: {"afterCursor": "c1"} in worker.of("message.pending.batch")), calls
                assert native.methods().count("turn/start") == 1
                native.end_turn(turn)
                assert worker.wait_for(lambda: any(name == "turn.started" and p.get("deliveryId") == "m2"
                                                   for name, p in events)), events
                second = next(p["reportId"] for name, p in events if p.get("deliveryId") == "m2")
                native.end_turn(second)
                assert worker.wait_for(lambda: len(worker.of("message.ack")) == 2), calls
                lists = len(worker.of("message.pending.list"))
                assert worker.wait_for(lambda: len(worker.of("message.pending.list")) >= lists + 4)
                assert [p.get("deliveryId") for name, p in events
                        if name == "turn.ended" and p["reportIds"] == [turn]] == ["m1"]
                assert not any(name == "turn.started" and p["reportId"] == turn for name, p in events)
            store = adapter.CodexCarrierStore(tmp_path / "launch" / "carrier.sqlite3")
            try:
                assert [r.delivery.message_ids for r in store.load(ACTOR, THREAD_ID) if r.state == "KEPT"] == [("m1", "kept")]
            finally:
                store.close()
            assert drains == ["epoch-b"] * 3
            assert native.methods().count("turn/start") == 2
            assert worker.of("message.ack") == [{"messageId": "m1"}, {"messageId": "m2"}]
            assert [p["input"][0]["text"] for method, p in native.requests if method == "turn/start"] == ["m1 kept", "m2"]
            assert {name for name, _ in calls} == {
                "message.pending.list", "message.pending.batch", "message.settle_hint", "message.ack",
            }
            assert all(not {"actor", "sessionRef", "member"}.intersection(p) for _, p in calls)
    finally:
        native.stop()


def test_lost_turn_start_receipt_does_not_reinject_on_rebind(tmp_path, socket_root):
    native = FakeAppServer(socket_root / "app.sock", cwd=tmp_path)
    native.start()
    worker = RecordingDaemon()
    reached_native = Event()
    denied = Event()
    permit = Event()
    replay_count = 0
    submissions = SubmissionPort('launch-b')

    def scoped(method, params):
        nonlocal replay_count
        if method == "message.pending.batch" and params.get("cursor") and not permit.is_set():
            replay_count += 1
            if replay_count >= 2:
                if replay_count >= 3:
                    denied.set()
                raise ConnectionError("worker custody unavailable")
        return worker.request(method, params)

    binding = MemberCarrierBinding(ACTOR, "primary", "launch-b", THREAD_ID, 4242, "birth")
    worker.add_pending({"messageId": "pending", "from": "requester", "intent": "request"})
    try:
        with open_member_inbox(tmp_path) as inbox:
            for epoch in ("first", "second"):
                reports = MemberCarrierReports(binding, epoch, new_run_ledger(), inbox=inbox,
                                              drain_member_turns=lambda: None)
                server = carrier_app_server(native.socket_path, cwd=tmp_path, external=True)
                start_turn = server.start_turn

                def lost_response(prompt, **kwargs):
                    start_turn(prompt, **kwargs)
                    reached_native.set()
                    raise ConnectionError("turn/start response lost")

                server.start_turn = lost_response
                carrier = adapter.create_member_carrier(
                    server, binding=binding, report_request=lambda m, p: invoke_member_report(reports, m, p),
                    worker_request=scoped, submission_port=submissions,
                    state_path=tmp_path / "launch" / "carrier.sqlite3", poll_seconds=0.02,
                )
                carrier.start()
                try:
                    if epoch == "first":
                        assert denied.wait(5)
                        assert not reached_native.is_set()
                        permit.set()
                    assert reached_native.wait(5)
                    assert worker.wait_for(lambda: any(row.stage == "STATUS_UNKNOWN"
                                           for row in carrier._carrier_runtime.snapshots()), timeout=2), (
                        epoch, submissions.rows, carrier._carrier_runtime.snapshots(), worker.calls[-8:],
                    )
                finally:
                    carrier.stop(disconnect=server.disconnect)
        assert native.methods().count("turn/start") == 1
        assert not worker.of("message.ack")
    finally:
        native.stop()


@pytest.mark.parametrize('before_send', [True, False], ids=['reserved-before-send', 'lost-response'])
@pytest.mark.parametrize('new_cache', [True, False], ids=['missing-cache', 'stale-cache'])
def test_explicit_retry_restores_original_batch_only(tmp_path, socket_root, before_send, new_cache):
    native = FakeAppServer(socket_root / 'app.sock', cwd=tmp_path)
    native.start()
    worker = RecordingDaemon()
    submissions = SubmissionPort()
    binding = MemberCarrierBinding(ACTOR, 'primary', 'launch-a', THREAD_ID, 4242, 'birth')
    worker.add_pending({'messageId': 'original'}, {'messageId': 'sibling'})

    def scoped(method, params):
        params = submissions.worker_params(method, params)
        result = worker.request(method, params)
        if method == 'message.pending.batch':
            cursor = params.get('cursor') or ('younger' if params.get('afterCursor') == 'frozen' else 'frozen')
            rows = [r for r in result['items'] if (r['messageId'] == 'new') == (cursor == 'younger')]
            result.update(cursor=cursor, itemCount=len(rows), items=rows,
                          delivery={'text': ' '.join(r['messageId'] for r in rows)})
        return result

    @contextmanager
    def mount(inbox, epoch, cache, *, fail=False):
        reports = MemberCarrierReports(binding, epoch, new_run_ledger(), inbox=inbox, drain_member_turns=lambda: None)
        server = carrier_app_server(native.socket_path, cwd=tmp_path, external=True)
        start_turn = server.start_turn

        def crash(prompt, **kwargs):
            assert submissions.deliveries()[0]['state'] == 'unknown'
            if not before_send:
                start_turn(prompt, **kwargs)
            raise ConnectionError('lost carrier')

        if fail:
            server.start_turn = crash
        carrier = adapter.create_member_carrier(server, binding=binding, report_request=lambda m, p: invoke_member_report(reports, m, p),
            worker_request=scoped, submission_port=submissions, state_path=cache, poll_seconds=0.01)
        carrier.start()
        try:
            yield carrier
        finally:
            carrier.stop(disconnect=server.disconnect)

    try:
        path = tmp_path / 'old' / 'carrier.db'
        with open_member_inbox(tmp_path) as inbox:
            with mount(inbox, 'epoch-a', path, fail=True) as carrier:
                assert worker.wait_for(lambda: any(s.stage == 'STATUS_UNKNOWN' for s in carrier._carrier_runtime.snapshots())), (
                    submissions.rows, worker.calls[-8:], carrier._carrier_runtime.snapshots(), carrier._pump.last_error,
                )
            assert submissions.deliveries()[0]['state'] == 'unknown'
            assert len(native.start_request_ids) == int(not before_send)
            worker.add_pending({'messageId': 'new'})
            with mount(inbox, 'epoch-b', tmp_path / 'new' / 'empty.db' if new_cache else path):
                assert worker.wait_for(lambda: any(key == 'new' for key, _, _ in submissions.confirmations))
                native.end_turn(submissions.rows['new']['turnId'])
                assert worker.wait_for(lambda: {'messageId': 'new'} in worker.of('message.ack'))
                assert native.start_request_ids == ([] if before_send else ['mobe:1:original']) + ['mobe:1:new']
                with submissions.lock:
                    submissions.rows['original']['state'] = 'retry_authorized'
                assert worker.wait_for(lambda: submissions.rows['original']['state'] == 'confirmed')
                assert submissions.confirmations[-1][:2] == ('original', 2)
                native.end_turn(submissions.rows['original']['turnId'])
                assert worker.wait_for(lambda: {'messageId': 'sibling'} in worker.of('message.ack'))
                assert native.start_request_ids[-1:] == ['mobe:2:original']
                assert len(native.start_request_ids) == 2 + int(not before_send)
                prompts = [p['input'][0]['text'] for method, p in native.requests if method == 'turn/start']
                assert prompts == ([] if before_send else ['original sibling']) + ['new', 'original sibling']
    finally:
        native.stop()
