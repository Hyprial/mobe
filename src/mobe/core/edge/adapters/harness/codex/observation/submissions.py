"""Member submission tickets come only from the bound daemon inbox.

The frozen cursor locates a rendering; the original ordered message IDs identify
its submission. A JSON-RPC id correlates one response, not native deduplication.
"""
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from typing import Protocol


class BoundSubmissionPort(Protocol):
    def submission(self, delivery_id: str, attempt: int) -> AbstractContextManager: ...

    def admission(self, delivery_id: str, attempt: int) -> AbstractContextManager: ...

    def reserve(self, delivery_id: str, message_ids: tuple[str, ...], cursor: str, *,
                expected_attempt: int = 0) -> Mapping[str, object]: ...

    def confirm(self, delivery_id: str, attempt: int, turn_id: str) -> bool: ...

    def deliveries(self, *, after: int = 0, limit: int = 100) -> Sequence[Mapping[str, object]]: ...


class MemberSubmissions:
    def __init__(self, port: BoundSubmissionPort, binding):
        methods = ('submission', 'reserve', 'admission', 'confirm', 'deliveries')
        if not all(callable(getattr(port, name, None)) for name in methods):
            raise ValueError('Codex member requires a bound inbox submission port')
        self.port = port
        self.launch = binding.launch_id

    def recover(self, store, actor, session_ref, ownership):
        cached = store.load(actor, session_ref)
        keys = {entry.delivery.delivery_id for entry in cached}
        by_key = {}
        for row in self._records():
            if row['state'] == 'confirmed' and row['launchId'] == self.launch and row['turnId']:
                ownership.commit_start(row['turnId'])
            if row['deliveryId'] in keys:
                by_key[row['deliveryId']] = row
        for entry in cached:
            key = entry.delivery.delivery_id
            row = by_key.get(key)
            if (row and tuple(row['messageIds']) == entry.delivery.message_ids
                    and row['launchId'] == self.launch):
                if row['state'] == 'confirmed' and entry.turn_id and row['turnId'] == entry.turn_id:
                    continue
                if row['state'] in ('unknown', 'retry_authorized') and entry.state == 'STATUS_UNKNOWN' and not entry.turn_id:
                    continue
            store.delete(actor, key)

    def start(self, server, delivery, stopped):
        if stopped():
            raise ConnectionError('Detached before reservation')
        if getattr(delivery, 'confirmed_turn', None) is not None:
            return delivery.confirmed_turn
        key = delivery.delivery_id
        expected = getattr(delivery, 'expected_attempt', 0)
        with self.port.submission(key, expected + 1):
            return self._submit(server, delivery, stopped, key, expected)

    def _submit(self, server, delivery, stopped, key, expected):
        ticket = self.port.reserve(key, delivery.message_ids or (key,), delivery.batch_cursor, expected_attempt=expected)
        if ticket.get('reserved') is not True:
            raise ConnectionError('Inbox did not grant this native start')
        attempt = ticket.get('attempt')
        if type(attempt) is not int or attempt != expected + 1:
            raise ConnectionError('Invalid inbox submission attempt')
        if stopped():
            raise ConnectionError('Detached after inbox reservation')
        turn = server.start_turn(delivery.model_prompt(), request_id=f'mobe:{attempt}:{key}',
                                 admission=self.port.admission(key, attempt))
        if self.port.confirm(key, attempt, turn) is not True:
            raise ConnectionError('Inbox did not confirm this native start')
        return turn

    def _records(self):
        after = 0
        while True:
            page = self.port.deliveries(after=after, limit=100)
            if not isinstance(page, (list, tuple)) or len(page) > 100:
                raise ValueError('Invalid member submission page')
            for row in page:
                if row['state'] not in ('unknown', 'confirmed', 'retry_authorized'):
                    raise ValueError('Invalid member submission state')
                if row['seq'] <= after:
                    raise ValueError('Member submission page did not advance')
                after = row['seq']
                yield row
            if len(page) < 100:
                return

    def capture(self, carrier, listed, known):
        if not listed:
            return
        unknown = [s for s in carrier._carrier_runtime.snapshots() if s.stage == 'STATUS_UNKNOWN' and not s.turn_id]
        records = [row for row in self._records() if listed.intersection(row['messageIds'])]
        own_keys = {r['deliveryId'] for r in records}
        for state in unknown:
            if listed.intersection(state.delivery.message_ids) and state.delivery.delivery_id not in own_keys:
                carrier._forget_member_projection(state)
        owned = set()
        for row in records:
            members = tuple(row['messageIds'])
            owned.update(members)
            key = row['deliveryId']
            retry = row['state'] == 'retry_authorized'
            confirmed = (row['state'] == 'confirmed' and row['launchId'] == self.launch
                         and row['turnId'] not in carrier._carrier_reported_ended)
            if not ((retry and listed.issuperset(members)) or confirmed) or not row['batchCursor']:
                continue
            state = carrier._carrier_runtime.snapshot(key)
            if state is not None and state.stage == 'STATUS_UNKNOWN' and (retry or not state.turn_id):
                carrier._forget_member_projection(state)
                continue
            if key not in known:
                self._capture(carrier, {'cursor': row['batchCursor']}, members=members, row=row)
        if listed - known - owned:
            self._capture(carrier, {}, exclude=known | owned)

    @staticmethod
    def _capture(carrier, params, *, members=(), row=None, exclude=()):
        batch = carrier.daemon_request('message.pending.batch', params)
        if batch.get('ok') is not True or batch.get('format') != 'inbox-batch-v1':
            return
        items, cursor, text = batch['items'], batch['cursor'], batch['delivery']['text']
        if not isinstance(items, list) or len(items) != batch.get('itemCount') or not isinstance(text, str) or not text:
            return
        ids = tuple(i['messageId'] for i in items)
        if (not ids or not all(isinstance(key, str) and key for key in ids)
                or len(set(ids)) != len(ids) or set(ids).intersection(exclude) or not isinstance(cursor, str) or not cursor):
            return
        if row is not None:
            if row['state'] == 'retry_authorized' and ids != members:
                return
            if not set(ids).issubset(members):
                return
        carrier._stage_member_batch(
            items[0], members or ids, text, row['batchCursor'] if row else cursor,
            row['attempt'] if row else 0, row['turnId'] if row and row['state'] == 'confirmed' else None,
        )
