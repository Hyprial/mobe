import pytest

from .support import Pair


@pytest.mark.parametrize(
    ("endpoint", "operation"),
    [("right", "list_conversations"), ("left", "state_vector"), ("right", "delta"), ("left", "merge")],
)
def test_storage_failure_retries_without_advancing_document(endpoint, operation):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.runtime.ports import StorageError

    pair = Pair({"shared": {"a": "local"}}, {"shared": {"b": "remote", "c": "new local"}})
    documents = getattr(pair, endpoint)
    original = getattr(documents, operation)

    def unavailable(*_args):
        raise StorageError("unavailable")

    setattr(documents, operation, unavailable)
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert not pair.left.merges
    assert pair.left.rows == {"shared": {"a": "local"}}

    pair.left.rows["shared"]["c"] = "new local"
    setattr(documents, operation, original)
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.right.deltas[-1] == ("shared", b'["a", "c"]')
    assert len(pair.left.merges) == 1
    assert pair.left.rows == {"shared": {"a": "local", "b": "remote", "c": "new local"}}


def test_unknown_merge_outcome_retries_from_the_vector_that_was_committed():
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.runtime.ports import StorageError

    pair = Pair(right={"shared": {"b": "remote"}})
    original = pair.left.merge

    def lose_receipt(conversation, delta):
        original(conversation, delta)
        raise StorageError("unavailable")

    pair.left.merge = lose_receipt
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert len(pair.left.merges) == 1
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.right.deltas[-1] == ("shared", b'["b"]')
    assert len(pair.left.merges) == 1


def test_conflict_receipt_waits_for_local_status_storage_and_skips_late_instance():
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.runtime.ports import StorageError

    class FailOnce(list):
        calls = 0

        def append(self, device):
            self.calls += 1
            if self.calls == 1:
                raise StorageError("unavailable")
            super().append(device)

    pair = Pair()
    pair.bob.close()
    retried = FailOnce()
    pair.bob = pair.channel("bob", pair.right, pair.right_access, retried)
    other = []
    late = []
    pair.channel("bob", pair.right, pair.right_access, other)

    def attach_after_challenge(key, samples, errors):
        if len(pair.network.calls) == 1:
            pair.channel("bob", pair.right, pair.right_access, late)
        return samples

    pair.network.intercept = attach_after_challenge
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.left_conflicts == other == ["bob"]
    assert not retried and not late
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert retried == ["bob"]
    assert retried.calls == 2
    assert not late
    from mobe.core.domain.messaging.conversations.sync.wire import read_frame

    challenges = [read_frame(pair.seals.packets[packet][3])[0] for _, packet in pair.network.calls]
    assert [challenge.operation for challenge in challenges] == [
        "catalog", "conflict", "conflict_probe", "conflict_confirm",
    ]
    assert challenges[2].nonce == challenges[3].nonce
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(pair.network.calls) == 4
