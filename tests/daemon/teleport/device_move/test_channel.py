from __future__ import annotations

from itertools import repeat

import pytest

from .support import OPERATION, SOURCE, TARGET, KeyBox, block_values, confirm_first_block, connected, endpoint, port


def test_both_directions_carry_multiple_blocks_and_authenticated_replies() -> None:
    source, target = connected()
    try:
        assert confirm_first_block(source, target) == ("ready", b"synthetic ready", True)
        for number, data in enumerate((b"synthetic first content", b"synthetic final content")):
            wire = source.seal("file", data, last=number == 1)
            assert data not in wire
            assert block_values(target.open(wire)) == ("file", data, number == 1)
        target.finish()
        for number, reply in enumerate((b"synthetic reply first", b"synthetic reply final")):
            wire = target.seal("received", reply, last=number == 1)
            assert reply not in wire
            assert block_values(source.open_reply([b"noise", wire])) == ("received", reply, number == 1)
        source.finish()
    finally:
        source.close()
        target.close()


def test_source_cannot_send_the_second_block_without_a_reply() -> None:
    source, target = connected()
    try:
        first = source.seal("prepare", b"", last=True)
        assert target.open(first).kind == "prepare"
        with pytest.raises(port().MoveChannelBroken):
            source.seal("file", b"synthetic content", last=True)
        with pytest.raises(port().MoveChannelBroken):
            source.open_reply([target.seal("ready", b"", last=True)])
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize("stage", ["initial-reply", "second-block-sent", "follow-up-incomplete"])
def test_source_cannot_finish_before_a_complete_follow_up_reply(stage: str) -> None:
    source, target = connected()
    try:
        assert confirm_first_block(source, target) == ("ready", b"synthetic ready", True)
        if stage != "initial-reply":
            second = source.seal("file", b"synthetic content", last=True)
            if stage == "follow-up-incomplete":
                assert block_values(target.open(second)) == ("file", b"synthetic content", True)
                target.finish()
                reply = target.seal("received", b"synthetic partial reply", last=False)
                assert block_values(source.open(reply)) == ("received", b"synthetic partial reply", False)
        with pytest.raises(port().MoveChannelBroken):
            source.finish()
    finally:
        source.close()
        target.close()


def test_source_finishes_after_the_target_checks_the_second_block_and_replies() -> None:
    source, target = connected()
    try:
        assert confirm_first_block(source, target) == ("ready", b"synthetic ready", True)
        second = source.seal("file", b"synthetic content", last=True)
        assert block_values(target.open(second)) == ("file", b"synthetic content", True)
        target.finish()
        reply = target.seal("received", b"synthetic follow-up reply", last=True)
        assert block_values(source.open(reply)) == ("received", b"synthetic follow-up reply", True)
        source.finish()
    finally:
        source.close()
        target.close()


def test_target_cannot_finish_after_the_first_block_alone() -> None:
    source, target = connected()
    try:
        confirm_first_block(source, target)
        with pytest.raises(port().MoveChannelBroken):
            target.finish()
        with pytest.raises(port().MoveChannelBroken):
            target.open(source.seal("file", b"", last=True))
    finally:
        source.close()
        target.close()


def test_recorded_second_block_cannot_confirm_a_new_target_end() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    target = endpoint(TARGET, box).accept(OPERATION, offer)
    new_target = endpoint(TARGET, box).accept(OPERATION, offer)
    try:
        first = source.seal("prepare", b"", last=True)
        assert target.open(first).kind == new_target.open(first).kind == "prepare"
        first_reply = target.seal("ready", b"", last=True)
        new_target.seal("ready", b"", last=True)
        assert source.open(first_reply).kind == "ready"
        second = source.seal("file", b"synthetic session data", last=True)
        assert target.open(second).data == b"synthetic session data"
        target.finish()
        with pytest.raises(port().MoveChannelBroken):
            new_target.open(second)
    finally:
        source.close()
        target.close()
        new_target.close()


@pytest.mark.parametrize("failure", ["missing", "repeat", "reordered", "truncated", "changed", "direction", "operation"])
def test_invalid_next_block_breaks_the_channel(failure) -> None:
    source, target = connected()
    other_source, other_target = connected(operation="other-operation")
    try:
        confirm_first_block(source, target)
        first = source.seal("file", b"first", last=False)
        second = source.seal("file", b"second", last=False)
        third = source.seal("file", b"third", last=True)
        receiver = target
        if failure == "missing":
            assert target.open(first).data == b"first"
            invalid = third
        elif failure == "repeat":
            assert target.open(first).data == b"first"
            invalid = first
        elif failure == "reordered":
            invalid = second
        elif failure == "truncated":
            invalid = first[:-1]
        elif failure == "changed":
            invalid = first[:-1] + bytes([first[-1] ^ 1])
        elif failure == "direction":
            receiver = source
            invalid = first
        else:
            invalid = other_source.seal("prepare", b"", last=True)
        with pytest.raises(port().MoveChannelBroken):
            receiver.open(invalid)
        with pytest.raises(port().MoveChannelBroken):
            receiver.open(first)
    finally:
        for channel in (source, target, other_source, other_target):
            channel.close()


def test_finish_requires_the_last_block_of_the_message() -> None:
    source, target = connected()
    try:
        confirm_first_block(source, target)
        assert not target.open(source.seal("file", b"unfinished", last=False)).last
        with pytest.raises(port().MoveChannelBroken):
            target.finish()
        with pytest.raises(port().MoveChannelBroken):
            target.open(source.seal("file", b"late", last=True))
    finally:
        source.close()
        target.close()


@pytest.mark.parametrize(("kind", "data", "last"), [
    ("", b"", True), ("File", b"", True), ("a" * 33, b"", True), ("file", "text", True), ("file", b"", 1),
])
def test_bad_block_arguments_close_the_sending_end(kind, data, last) -> None:
    source, target = connected()
    try:
        with pytest.raises(port().MoveChannelBroken):
            source.seal(kind, data, last=last)
        with pytest.raises(port().MoveChannelBroken):
            source.seal("file", b"", last=True)
    finally:
        source.close()
        target.close()


def test_kind_cannot_change_before_the_message_ends() -> None:
    source, target = connected()
    try:
        confirm_first_block(source, target)
        assert not target.open(source.seal("file", b"first", last=False)).last
        with pytest.raises(port().MoveChannelBroken):
            source.seal("commit", b"", last=True)
    finally:
        source.close()
        target.close()


def test_block_size_and_directional_count_are_bounded() -> None:
    limits = port().MoveLimits(max_block_bytes=32, max_blocks=2)
    source, target = connected(limits=limits)
    try:
        confirm_first_block(source, target)
        assert target.open(source.seal("file", bytes(32), last=True)).data == bytes(32)
        with pytest.raises(port().MoveChannelBroken):
            source.seal("file", b"", last=True)
        with pytest.raises(port().MoveChannelBroken):
            target.seal("received", bytes(33), last=True)
    finally:
        source.close()
        target.close()


def test_reply_candidate_budget_stops_scanning_and_breaks_the_channel() -> None:
    limits = port().MoveLimits(max_reply_candidates=2)
    source, target = connected(limits=limits)
    try:
        target.open(source.seal("prepare", b"", last=True))
        ready = target.seal("ready", b"", last=True)
        candidates = iter((b"noise", b"more noise", b"outside budget", ready))
        with pytest.raises(port().MoveChannelBroken):
            source.open_reply(candidates)
        assert next(candidates) == b"outside budget"
        with pytest.raises(port().MoveChannelBroken):
            source.open(ready)
    finally:
        source.close()
        target.close()


def test_no_reply_is_a_channel_failure() -> None:
    source, target = connected()
    try:
        source.seal("prepare", b"", last=True)
        with pytest.raises(port().MoveChannelBroken):
            source.open_reply(repeat(b"foreign", 1))
        with pytest.raises(port().MoveChannelBroken):
            source.finish()
    finally:
        source.close()
        target.close()
