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
