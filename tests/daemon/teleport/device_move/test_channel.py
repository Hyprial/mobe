"""Every block opens once, in its place, or the whole move fails."""

from __future__ import annotations

import pytest

from mobe.core.edge.adapters.teleport import channel
from mobe.core.runtime.ports.interface import MAX_MOVE_BLOCK_BYTES, MoveBlock, MoveChannelBroken

from .support import DESKTOP, LAPTOP, OPERATION, KeyBox, connected, device, talking

HEADER = 35


def broken(action) -> None:
    with pytest.raises(MoveChannelBroken) as caught:
        action()
    assert caught.value.__context__ is None


def assert_unusable(end) -> None:
    broken(lambda: end.seal("file", b"", last=True))
    broken(end.finish)


def test_blocks_travel_both_ways_and_hide_the_content() -> None:
    source, target = talking()
    wires = [source.seal("file", b"first", last=False), source.seal("file", b"second", last=True)]
    assert [target.open(wire) for wire in wires] == [
        MoveBlock("file", b"first", False), MoveBlock("file", b"second", True),
    ]
    target.finish()
    assert source.open_reply([target.seal("received", b"yes", last=True)]) == MoveBlock("received", b"yes", True)
    source.finish()
    assert target.open(source.seal("commit", b"", last=True)) == MoveBlock("commit", b"", True)
    assert all(b"first" not in wire and b"second" not in wire for wire in wires)


def test_a_missing_block_breaks_the_move() -> None:
    source, target = talking()
    source.seal("file", b"one", last=False)
    second = source.seal("file", b"two", last=True)
    broken(lambda: target.open(second))
    assert_unusable(target)


def test_a_missing_block_in_the_middle_breaks_the_move() -> None:
    source, target = talking()
    wires = [source.seal("file", data, last=data == b"3") for data in (b"1", b"2", b"3")]
    target.open(wires[0])
    broken(lambda: target.open(wires[2]))
    broken(lambda: target.open(wires[1]))


def test_a_repeated_block_breaks_the_move() -> None:
    source, target = connected()
    wire = source.seal("file", b"one", last=False)
    target.open(wire)
    broken(lambda: target.open(wire))
    assert_unusable(target)


def test_swapped_blocks_break_the_move() -> None:
    source, target = talking()
    first, second = (source.seal("file", data, last=False) for data in (b"one", b"two"))
    broken(lambda: target.open(second))
    broken(lambda: target.open(first))


@pytest.mark.parametrize("position", [0, 1, 32, 33, 34, HEADER, HEADER + 4, -17, -1])
def test_a_changed_byte_breaks_the_move(position) -> None:
    source, target = connected()
    wire = bytearray(source.seal("file", b"content", last=True))
    wire[position] ^= 1
    broken(lambda: target.open(bytes(wire)))


def test_a_changed_salt_after_the_first_block_breaks_the_move() -> None:
    source, target = talking()
    target.open(source.seal("file", b"one", last=False))
    wire = bytearray(source.seal("file", b"two", last=True))
    wire[1] ^= 1
    broken(lambda: target.open(bytes(wire)))


@pytest.mark.parametrize("length", [0, 1, HEADER, HEADER + 4, HEADER + 4 + 15, -1])
def test_a_truncated_block_breaks_the_move(length) -> None:
    source, target = connected()
    wire = source.seal("file", b"content", last=True)
    broken(lambda: target.open(wire[:length]))


def test_a_missing_last_block_breaks_the_move() -> None:
    source, target = talking()
    target.open(source.seal("file", b"one", last=False))
    broken(target.finish)
    broken(lambda: target.open(source.seal("file", b"two", last=True)))


def test_nothing_received_is_not_complete() -> None:
    _source, target = connected()
    broken(target.finish)


def test_a_block_does_not_open_in_the_other_direction() -> None:
    source, _target = connected()
    wire = source.seal("file", b"one", last=True)
    broken(lambda: source.open_reply([wire]))


def test_a_block_of_another_move_does_not_open() -> None:
    box = KeyBox()
    first, _target = connected("operation-1", box)
    _source, second = connected("operation-2", box)
    broken(lambda: second.open(first.seal("file", b"one", last=True)))


def test_the_operation_is_bound_even_with_the_same_key() -> None:
    source, target = connected()
    key = b"k" * channel.KEY_BYTES
    one = channel.EncryptedMoveChannel(key, "operation-1", target.peer, source=False)
    other = channel.EncryptedMoveChannel(key, "operation-2", source.peer, source=True)
    same = channel.EncryptedMoveChannel(key, "operation-1", source.peer, source=True)
    assert one._try(other.seal("file", b"one", last=True)) is None
    assert one.open(same.seal("file", b"one", last=True)).data == b"one"


def test_foreign_replies_before_the_real_one_are_ignored() -> None:
    source, target = connected()
    _other, stranger = connected()
    target.open(source.seal("prepare", b"", last=True))
    old = target.seal("ready", b"1", last=True)
    foreign = stranger.seal("ready", b"no", last=True)
    replies = [b"", b"noise", foreign, bytes(60), old[:-1], old, foreign]
    assert source.open_reply(replies).data == b"1"
    target.open(source.seal("commit", b"", last=True))
    fresh = target.seal("done", b"2", last=True)
    assert source.open_reply([foreign, old, fresh]).data == b"2"


def test_only_foreign_replies_break_the_move() -> None:
    source, _target = connected()
    _other, stranger = connected()
    broken(lambda: source.open_reply([b"noise", stranger.seal("ready", b"", last=True)]))
    assert_unusable(source)
    broken(lambda: connected()[0].open_reply([]))


def test_a_kind_cannot_change_inside_a_message() -> None:
    source, _target = talking()
    source.seal("file", b"one", last=False)
    broken(lambda: source.seal("commit", b"", last=True))


@pytest.mark.parametrize("kind", ["", "File", "file\n", "a" * 33, "größe"])
def test_invalid_kinds_are_not_sent(kind) -> None:
    source, _target = connected()
    broken(lambda: source.seal(kind, b"", last=True))


def test_block_size_and_count_are_limited(monkeypatch) -> None:
    source, target = talking()
    assert len(target.open(source.seal("file", bytes(MAX_MOVE_BLOCK_BYTES), last=False)).data) == MAX_MOVE_BLOCK_BYTES
    broken(lambda: source.seal("file", bytes(MAX_MOVE_BLOCK_BYTES + 1), last=False))
    broken(lambda: target.open(bytes(MAX_MOVE_BLOCK_BYTES + 200)))
    source, target = talking()
    wires = [source.seal("file", b"", last=False) for _ in range(3)]
    monkeypatch.setattr(channel, "MAX_MOVE_BLOCKS", 3)
    target.open(wires[0])
    target.open(wires[1])
    broken(lambda: target.open(wires[2]))
    broken(lambda: source.seal("file", b"", last=False))


def test_two_ends_with_the_same_key_never_encrypt_alike() -> None:
    source, _target = connected()
    key = b"k" * channel.KEY_BYTES
    ends = [channel.EncryptedMoveChannel(key, "operation-1", source.peer, source=True) for _ in range(2)]
    first, second = (end.seal("file", b"same", last=True) for end in ends)
    assert first[1:33] != second[1:33]
    assert first[HEADER + 4:] != second[HEADER + 4:]
    end = channel.EncryptedMoveChannel(key, "operation-1", source.peer, source=False)
    assert end.seal("file", b"same", last=True)[HEADER:] != end.seal("file", b"same", last=True)[HEADER:]


def test_the_source_sends_one_block_before_the_target_answers() -> None:
    source, target = connected()
    first = source.seal("prepare", b"", last=True)
    broken(lambda: source.seal("file", b"content", last=True))
    assert_unusable(source)
    assert target.open(first).kind == "prepare"


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("answered", [False, True])
def test_a_recorded_move_fails_at_its_second_block(restarted, answered) -> None:
    box = KeyBox()
    offer, source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    moves = device(DESKTOP, box)
    target = moves.accept(OPERATION, offer)
    recorded = [source.seal("prepare", b"", last=True)]
    target.open(recorded[0])
    source.open(target.seal("ready", b"", last=True))
    recorded += [source.seal("file", b"content", last=True), source.seal("commit", b"", last=True)]
    assert [target.open(wire).kind for wire in recorded[1:]] == ["file", "commit"]
    if not restarted:
        broken(lambda: moves.accept(OPERATION, offer))
        return
    again = device(DESKTOP, box).accept(OPERATION, offer)
    assert again.open(recorded[0]).kind == "prepare"
    if answered:
        again.seal("ready", b"", last=True)
    broken(lambda: again.open(recorded[1]))
    broken(lambda: again.open(recorded[2]))
    assert_unusable(again)


def test_the_target_is_not_finished_after_the_first_block_alone() -> None:
    source, target = connected()
    target.open(source.seal("prepare", b"", last=True))
    broken(target.finish)
    source, target = talking()
    target.open(source.seal("commit", b"", last=True))
    target.finish()
    source.finish()


def test_a_reply_to_another_run_does_not_start_the_content() -> None:
    source, target = connected()
    twin = channel.EncryptedMoveChannel(target._secret, OPERATION, target.peer, source=False)
    first = source.seal("prepare", b"", last=True)
    target.open(first)
    twin.open(first)
    source.open(target.seal("ready", b"", last=True))
    wire = source.seal("file", b"content", last=True)
    broken(lambda: twin.open(wire))
    assert target.open(wire).data == b"content"


@pytest.mark.parametrize(("kind", "data"), [(b"file", b""), (None, b""), ("file", "text"), ("file", None), ("file", bytearray(3))])
def test_other_types_are_not_sent(kind, data) -> None:
    source, _target = connected()
    broken(lambda: source.seal(kind, data, last=True))
    assert_unusable(source)
