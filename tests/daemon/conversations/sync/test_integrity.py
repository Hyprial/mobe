from dataclasses import replace

import pytest

from .support import Pair


@pytest.mark.parametrize("problem", ["missing", "error", "timeout", "digest", "duplicate", "key", "mixed", "unsealed"])
def test_bad_or_partial_answer_never_advances_document_and_retry_uses_current_vector(problem):
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import CHUNK_BYTES

    pair = Pair({"shared": {"a": "local"}}, {"shared": {"b": "x" * (2 * CHUNK_BYTES), "c": "remote"}})

    def damage_delta(key, samples, errors):
        if len(pair.network.calls) != 2:
            return samples
        assert len(samples) == 3
        if problem == "missing":
            return samples[1:]
        if problem == "error":
            errors.append("query failed")
            return samples
        if problem == "timeout":
            raise TimeoutError
        if problem == "digest":
            return [pair.seals.rewrite(sample, lambda frame: frame[-1].__setitem__(3, "0" * 64)) for sample in samples]
        if problem == "duplicate":
            def change_first_byte(frame):
                encoded = frame[-1][4]
                frame[-1][4] = ("A" if encoded[0] != "A" else "B") + encoded[1:]

            duplicate = pair.seals.rewrite(samples[0], change_first_byte)
            return [*samples, duplicate]
        if problem == "key":
            return [replace(samples[0], key=f"{key}/other"), *samples[1:]]
        if problem == "mixed":
            mixed = pair.seals.rewrite(samples[0], lambda frame: frame.__setitem__(7, "private"))
            return [mixed, *samples[1:]]
        return [replace(samples[0], payload=b"[]"), *samples[1:]]

    pair.network.intercept = damage_delta
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert pair.left.merges == []
    assert pair.left.rows == {"shared": {"a": "local"}}
    pair.left.rows["shared"]["c"] = "remote"
    pair.network.intercept = lambda key, samples, errors: list(reversed(samples)) + samples[:1]
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.right.deltas == [("shared", b'["a"]'), ("shared", b'["a", "c"]')]
    assert len(pair.left.merges) == 1
    assert pair.left.rows == {"shared": {"a": "local", **pair.right.rows["shared"]}}


def test_previous_reply_cannot_be_reused_for_a_new_challenge():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"b": "body"}})
    captured = []

    def remember(key, samples, errors):
        if len(pair.network.calls) == 2:
            captured.extend(samples)
            return []
        return samples

    pair.network.intercept = remember
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert captured
    pair.network.intercept = lambda key, samples, errors: captured if len(pair.network.calls) == 4 else samples
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert pair.left.merges == []


def test_vector_and_catalog_limits_fail_without_silent_truncation():
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.domain.messaging.conversations.sync.wire import MAX_CATALOG_ENTRIES, MAX_VECTOR_BYTES

    pair = Pair(right={"shared": {"b": "body"}})
    pair.left.state_vector = lambda conversation: b"x" * (MAX_VECTOR_BYTES + 1)
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert len(pair.network.calls) == 1
    assert not pair.right.deltas

    pair.right.rows.update({f"shared-{i}": {} for i in range(MAX_CATALOG_ENTRIES)})
    pair.right_access.members.update({name: {"alice", "bob"} for name in pair.right.rows})
    pair.left_access.members.update(pair.right_access.members)
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert len(pair.network.calls) == 2
    assert not pair.left.merges
