import pytest

from .support import Documents, Pair


def test_both_devices_pull_after_offline_writes_and_restore():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair({"shared": {"a": "one"}}, {"shared": {"b": {"future-type": "two"}}})
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.bob.pull("alice") is PullResult.COMPLETE
    assert pair.left.rows == pair.right.rows == {
        "shared": {"a": "one", "b": {"future-type": "two"}},
    }
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert len(pair.left.merges) == 1
    assert pair.right.deltas[-1] == ("shared", b'["a", "b"]')

    pair.alice.close()
    pair.left.rows["shared"] = {"a": "one"}
    pair.alice = pair.channel("alice", pair.left, pair.left_access, pair.left_conflicts)
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.bob.pull("alice") is PullResult.COMPLETE
    assert pair.left.rows == pair.right.rows
    assert not pair.right_conflicts and not pair.left_conflicts


def test_discovery_filters_membership_and_uses_an_empty_vector():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"new": "body"}, "private": {"secret": "hidden"}})
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.left.rows == {"shared": {"new": "body"}}
    assert pair.right.deltas == [("shared", b"")]
    assert pair.left.vectors == ["shared"]


def test_conflict_after_catalog_stops_before_apply_and_notifies_both_instances():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"a": "first"}})
    second = Documents({"shared": {"b": "second"}})
    second_conflicts = []

    def attach_duplicate_after_catalog(key, samples, errors):
        pair.network.intercept = lambda key, samples, errors: samples
        pair.channel("bob", second, pair.right_access, second_conflicts)
        return samples

    pair.network.intercept = attach_duplicate_after_catalog
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.left.merges == []
    assert pair.left_conflicts == ["bob"]
    assert pair.right_conflicts == second_conflicts == ["bob"]
    calls = len(pair.network.calls)
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.bob.pull("alice") is PullResult.CONFLICT
    assert len(pair.network.calls) == calls


def test_next_pull_retries_undelivered_conflict_notice():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair()
    second_conflicts = []
    pair.channel("bob", Documents(), pair.right_access, second_conflicts)

    def lose_notice(_key, samples, _errors):
        if len(pair.network.calls) == 2:
            raise TimeoutError
        return samples

    pair.network.intercept = lose_notice
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert pair.left_conflicts == pair.right_conflicts == second_conflicts == ["bob"]
    assert pair.alice.pull("bob") is PullResult.CONFLICT
    assert len(pair.network.calls) == 3
    assert pair.left_conflicts == pair.right_conflicts == second_conflicts == ["bob"]


def test_transport_closed_retries_without_merging():
    from mobe.core.domain.messaging.conversations.sync import PullResult
    from mobe.core.runtime.ports import TransportClosed

    pair = Pair(right={"shared": {"b": "body"}})
    query = pair.network.query
    failed = False

    def close_once(*args, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            raise TransportClosed("session closed")
        return query(*args, **kwargs)

    pair.network.query = close_once
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert not pair.left.merges and not pair.right.deltas
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.left.rows == pair.right.rows


def test_cross_round_restart_and_duplicate_replies_do_not_signal_conflict():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"a": "first"}})
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    pair.bob.close()
    pair.right.rows["shared"]["b"] = "second"
    pair.bob = pair.channel("bob", pair.right, pair.right_access, pair.right_conflicts)
    pair.network.intercept = lambda key, samples, errors: samples + samples
    assert pair.alice.pull("bob") is PullResult.COMPLETE
    assert pair.left.rows == pair.right.rows
    assert not pair.left_conflicts


@pytest.mark.parametrize("inactive", ["bob", "unknown"])
def test_inactive_or_unknown_devices_are_refused_without_reading_documents(inactive):
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"b": "body"}})
    pair.left_access.active.discard(inactive)
    assert pair.alice.pull(inactive) is PullResult.RETRY
    assert not pair.network.calls
    pair.right_access.active.discard("alice")
    pair.left_access.active.add("bob")
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert not pair.right.deltas and not pair.left.vectors


@pytest.mark.parametrize("phase", ["before-request", "before-reply", "before-merge"])
def test_rechecks_membership_after_local_vector_remote_delta_and_reply(phase):
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"b": "body"}})
    if phase == "before-request":
        pair.left.after_vector = lambda: pair.left_access.members["shared"].remove("alice")
    elif phase == "before-reply":
        pair.right.after_delta = lambda: pair.right_access.members["shared"].remove("alice")
    else:
        def remove_after_reply(key, samples, errors):
            if len(pair.network.calls) == 2:
                pair.left_access.members["shared"].remove("alice")
            return samples

        pair.network.intercept = remove_after_reply
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert not pair.left.merges
    if phase == "before-request":
        assert len(pair.network.calls) == 1
    if phase == "before-reply":
        assert all(record[1] != "bob" for record in list(pair.seals.packets.values())[3:])


def test_close_during_pull_discards_reply_and_releases_only_own_registration():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair(right={"shared": {"b": "body"}})

    def close_after_reply(key, samples, errors):
        if len(pair.network.calls) == 2:
            pair.alice.close()
        return samples

    pair.network.intercept = close_after_reply
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert pair.left.merges == []
    pair.alice.close()
    assert len([handler for handlers in pair.network.handlers.values() for handler in handlers]) == 1


def test_same_device_label_in_another_org_cannot_answer_the_challenge():
    from mobe.core.domain.messaging.conversations.sync import PullResult

    pair = Pair()
    pair.bob.close()
    pair.channel("bob", Documents({"shared": {"b": "body"}}), pair.right_access, [], org="other-org")
    assert pair.alice.pull("bob") is PullResult.RETRY
    assert not pair.left.merges
