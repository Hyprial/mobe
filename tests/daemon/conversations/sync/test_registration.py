import pytest


def test_registration_enables_callbacks_only_after_the_handle_is_returned():
    import pytest

    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import Challenge

    from .support import Documents, Pair

    pair = Pair(right={"shared": {"new": "body"}})
    pair.bob.close()
    declare = pair.network.declare_query_handler
    old = Documents({"shared": {"old": "body"}})
    old_conflicts = []
    reads = []
    early = []
    retained = []
    challenge = Challenge("org", "alice", "bob", "1" * 32, "2" * 32, "catalog")
    packet = pair.seals.for_device("org", "alice").seal("bob", challenge.frame(None))

    def list_old():
        reads.append("old")
        return old.rows

    def time_out(key, handler):
        retained.append((key, handler))
        early.extend(handler(key, packet))
        raise TimeoutError

    old.list_conversations = list_old
    pair.network.declare_query_handler = time_out
    with pytest.raises(TimeoutError):
        pair.channel("bob", old, pair.right_access, old_conflicts)

    key, stale = retained[0]
    declare(key, stale)
    assert list(stale(key, packet)) == []

    def declare_with_early_query(key, handler):
        handle = declare(key, handler)
        early.extend(handler(key, packet))
        return handle

    pair.network.declare_query_handler = declare_with_early_query
    pair.bob = pair.channel("bob", pair.right, pair.right_access, pair.right_conflicts)
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.left.rows == {"shared": {"new": "body"}}
    assert not early and not reads and not old.deltas
    assert not pair.left_conflicts and not pair.right_conflicts and not old_conflicts


def test_missed_conflict_notice_is_rechecked_after_eviction_and_expiry(monkeypatch):
    from types import SimpleNamespace

    from mobe.core.domain.messaging.conversations.sync import PullResult, channel
    from mobe.core.domain.messaging.conversations.sync.wire import Challenge, read_frame

    from .support import Admission, Documents, Pair

    pair = Pair()
    missed_conflicts = []
    missed_channel = pair.channel("bob", Documents(), pair.right_access, missed_conflicts)
    key = next(key for key, handlers in pair.network.handlers.items() if len(handlers) == 2)
    handlers = pair.network.handlers[key]
    missed = handlers[1]
    query = pair.network.query
    now = 0.0
    notices = []
    expired = False
    probes = []
    monkeypatch.setattr(channel, "time", SimpleNamespace(monotonic=lambda: now))

    def intercept(query_key, packet, **kwargs):
        nonlocal expired, now
        challenge, _, _ = read_frame(pair.seals.packets[packet][3])
        if challenge.operation == "conflict_probe":
            probes.append((challenge.nonce, packet))
            if len(probes) == 1:
                handlers.remove(missed)
                try:
                    return query(query_key, packet, **kwargs)
                finally:
                    handlers.insert(0, missed)
        if challenge.operation == "conflict_confirm" and not expired:
            now += 60.0
            assert list(missed(query_key, probes[-1][1])) == []
            assert list(missed(query_key, packet)) == []
            expired = True
            return []
        if challenge.operation == "conflict" and not notices:
            notices.append(packet)
            handlers.remove(missed)
            try:
                return query(query_key, packet, **kwargs)
            finally:
                handlers.insert(1, missed)
        return query(query_key, packet, **kwargs)

    monkeypatch.setattr(pair.network, "query", intercept)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.left_conflicts == pair.right_conflicts == ["bob"]
    assert missed_conflicts == []
    pair.bob.close()

    pair.right_access.active.add("carol")
    carol = pair.seals.for_device("org", "carol")
    for index in range(1024):
        challenge = Challenge("org", "carol", "bob", "3" * 32, f"{index:032x}", "catalog")
        assert len(list(missed(key, carol.seal("bob", challenge.frame(None))))) == 1
    assert list(missed(key, notices[0])) == []

    late_conflicts = []
    late = pair.channel("bob", Documents(), pair.right_access, late_conflicts)
    carol_access = Admission("carol")
    carol_access.active.add("carol")
    pair.channel("carol", Documents(), carol_access, [])
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(probes) == 1 and not expired and not missed_conflicts and not late_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert expired and not missed_conflicts and not late_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(probes) == 3 and len({nonce for nonce, _ in probes}) == 3
    assert missed_conflicts == ["bob"]
    assert late_conflicts == []
    assert missed_channel.pull("carol") is PullResult.CONFLICT
    assert late.pull("carol") is PullResult.COMPLETE
    calls = len(pair.network.calls)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(pair.network.calls) == calls
    assert pair.left_conflicts == pair.right_conflicts == ["bob"]


def test_conflict_recheck_keeps_each_original_instance_pending_until_acknowledged(monkeypatch):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import read_frame

    from .support import Documents, Pair

    pair = Pair()
    second_conflicts = []
    pair.channel("bob", Documents(), pair.right_access, second_conflicts)
    key = next(key for key, handlers in pair.network.handlers.items() if len(handlers) == 2)
    handlers = pair.network.handlers[key]
    first, second = handlers
    query = pair.network.query
    probes = []

    def intercept(query_key, packet, **kwargs):
        challenge, _, _ = read_frame(pair.seals.packets[packet][3])
        if challenge.operation == "conflict":
            return []
        if challenge.operation == "conflict_probe":
            probes.append(challenge.nonce)
            handlers[:] = [first] if len(probes) == 1 else [second]
            try:
                return query(query_key, packet, **kwargs)
            finally:
                handlers[:] = [first, second]
        return query(query_key, packet, **kwargs)

    monkeypatch.setattr(pair.network, "query", intercept)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert not pair.right_conflicts and not second_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.right_conflicts == ["bob"] and not second_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.right_conflicts == second_conflicts == ["bob"]
    assert len(probes) == 2 and probes[0] != probes[1]
    calls = len(pair.network.calls)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(pair.network.calls) == calls
    assert pair.left_conflicts == ["bob"]


def test_conflict_recheck_requires_the_same_instance_for_probe_and_confirmation(monkeypatch):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import read_frame

    from .support import Documents, Pair

    pair = Pair()
    second_conflicts = []
    pair.channel("bob", Documents(), pair.right_access, second_conflicts)
    key = next(key for key, handlers in pair.network.handlers.items() if len(handlers) == 2)
    handlers = pair.network.handlers[key]
    first, second = handlers
    query = pair.network.query
    probes = []

    def intercept(query_key, packet, **kwargs):
        challenge, _, _ = read_frame(pair.seals.packets[packet][3])
        if challenge.operation == "conflict":
            return []
        if challenge.operation == "conflict_probe":
            probes.append(challenge.nonce)
        if not probes:
            return query(query_key, packet, **kwargs)
        selected = [first] if challenge.operation == "conflict_probe" else [second]
        if len(probes) > 1:
            selected = [first, second]
        handlers[:] = selected
        try:
            return query(query_key, packet, **kwargs)
        finally:
            handlers[:] = [first, second]

    monkeypatch.setattr(pair.network, "query", intercept)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(probes) == 1
    assert not pair.right_conflicts and not second_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(probes) == 2 and probes[0] != probes[1]
    assert pair.right_conflicts == second_conflicts == ["bob"]


def test_evicted_probe_cannot_confirm_and_a_new_challenge_can_complete(monkeypatch):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import Challenge, read_frame
    from mobe.core.runtime.ports import KeySpace

    from .support import Documents, Pair

    pair = Pair()
    second_conflicts = []
    pair.channel("bob", Documents(), pair.right_access, second_conflicts)
    pair.right_access.active.add("carol")
    carol = pair.seals.for_device("org", "carol")
    handlers = pair.network.handlers[KeySpace().conversation_sync("bob")]
    handler = handlers[0]
    query = pair.network.query
    probes = []
    evicted = False

    def intercept(query_key, packet, **kwargs):
        nonlocal evicted
        challenge, _, _ = read_frame(pair.seals.packets[packet][3])
        if challenge.operation == "conflict":
            return []
        if challenge.operation == "conflict_probe":
            probes.append(challenge.nonce)
            return query(query_key, packet, **kwargs)
        if challenge.operation == "conflict_confirm" and not evicted:
            for index in range(128):
                filler = Challenge(
                    "org", "carol", "bob", f"{index + 1:032x}", f"{index + 1:032x}", "conflict_probe",
                )
                body = read_frame(pair.seals.packets[packet][3])[2]
                filler_packet = carol.seal("bob", filler.frame(body))
                assert len(list(handler(query_key, filler_packet))) == 1
            assert list(handler(query_key, packet)) == []
            evicted = True
            return []
        return query(query_key, packet, **kwargs)

    monkeypatch.setattr(pair.network, "query", intercept)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert evicted and not pair.right_conflicts and not second_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(probes) == 2 and probes[0] != probes[1]
    assert pair.right_conflicts == second_conflicts == ["bob"]


@pytest.mark.parametrize("failed_operation", ["conflict_probe", "conflict_confirm"])
def test_transport_closed_preserves_pending_conflict_confirmations(monkeypatch, failed_operation):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import read_frame
    from mobe.core.runtime.ports import TransportClosed

    from .support import Documents, Pair

    pair = Pair()
    second_conflicts = []
    pair.channel("bob", Documents(), pair.right_access, second_conflicts)
    query = pair.network.query
    dropped = False
    failed = False

    def intercept(query_key, packet, **kwargs):
        nonlocal dropped, failed
        challenge, _, _ = read_frame(pair.seals.packets[packet][3])
        if challenge.operation == "conflict" and not dropped:
            dropped = True
            return []
        if challenge.operation == failed_operation and not failed:
            failed = True
            raise TransportClosed("session closed")
        return query(query_key, packet, **kwargs)

    monkeypatch.setattr(pair.network, "query", intercept)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert dropped and failed
    assert not pair.right_conflicts and not second_conflicts
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.right_conflicts == second_conflicts == ["bob"]


def test_authentication_rejection_drops_requests_and_retries_bad_replies(monkeypatch):
    from mobe.core.domain.messaging.conversations.sync import DeviceAuthenticationRejected, PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import Challenge, read_frame
    from mobe.core.runtime.ports import KeySpace

    from .support import DeviceSeal, Pair

    pair = Pair(right={"shared": {"new": "body"}})
    original_open = DeviceSeal.open
    original_list = pair.right.list_conversations
    reads = []
    rejects = []
    reject_at = ("bob", "catalog")

    def open_packet(self, packet):
        opened = original_open(self, packet)
        if opened is not None:
            challenge, responder, _ = read_frame(opened[1])
            if (self.device, challenge.operation) == reject_at:
                rejects.append(responder)
                raise DeviceAuthenticationRejected
        return opened

    def list_right():
        reads.append("bob")
        return original_list()

    monkeypatch.setattr(DeviceSeal, "open", open_packet)
    monkeypatch.setattr(pair.right, "list_conversations", list_right)
    key = KeySpace().conversation_sync("bob")
    request = Challenge("org", "alice", "bob", "1" * 32, "2" * 32, "catalog")
    packet = pair.seals.for_device("org", "alice").seal("bob", request.frame(None))
    handler, = pair.network.handlers[key]
    assert list(handler(key, packet)) == []
    assert rejects == [None]
    assert not reads and not pair.left.vectors and not pair.left.merges
    assert not pair.right.deltas

    reject_at = ("alice", "delta")
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert len(rejects) == 2 and rejects[1] is not None
    assert pair.right.deltas == [("shared", b"")]
    assert not pair.left.merges

    reject_at = None
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.right.deltas == [("shared", b""), ("shared", b"")]
    assert len(pair.left.merges) == 1
    assert pair.left.rows == pair.right.rows
