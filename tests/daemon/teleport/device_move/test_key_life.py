"""One key per move: made after the check, bound to the move, and dropped by both ends when it is over."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import logging
from threading import Event, Thread
from types import FunctionType, MethodType, SimpleNamespace

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from mobe.core.edge.adapters.teleport import DeviceMoves, channel, devices
from mobe.core.runtime.ports import TailnetError
from mobe.core.runtime.ports.interface import DeviceRosters, MoveChannelBroken, MoveRefused

from .support import ALICE, BOB, BOBS, DESKTOP, LAPTOP, OPERATION, PHONE, KeyBox, connected, device, roster, row, talking

KEY = bytes(range(100, 132))
PAYLOAD = base64.urlsafe_b64encode(KEY).decode().rstrip("=")
FORMS = (PAYLOAD, base64.b64encode(KEY).decode().rstrip("="), KEY.hex(), repr(KEY)[2:-1])


@pytest.fixture
def fixed_key(monkeypatch) -> None:
    monkeypatch.setattr(devices, "secrets", SimpleNamespace(token_bytes=lambda size: KEY[:size]))


def slots(item) -> list:
    names = [name for kind in type(item).__mro__ for name in getattr(kind, "__slots__", ())]
    return [getattr(item, name) for name in names if hasattr(item, name)]


def held_keys(*roots) -> list:
    """Every key or cipher that ``roots`` can reach, without looking into the test's own key port."""
    found, seen, queue = [], set(), list(roots)
    while queue:
        item = queue.pop()
        if id(item) in seen or isinstance(item, (KeyBox, type)):
            continue
        seen.add(id(item))
        if isinstance(item, AESGCM) or (isinstance(item, (bytes, str)) and item and (item == KEY or PAYLOAD in str(item))):
            found.append(item)
        elif isinstance(item, dict):
            queue.extend(item.values())
        elif isinstance(item, (list, tuple, set)):
            queue.extend(item)
        elif isinstance(item, FunctionType):
            queue.extend(cell.cell_contents for cell in item.__closure__ or ())
        elif isinstance(item, MethodType):
            queue.append(item.__self__)
        else:
            queue.extend([*slots(item), *getattr(item, "__dict__", {}).values(), *getattr(item, "args", ())])
    return found


def raised_values(error: BaseException) -> list:
    """The locals of every frame of the adapter that the raised error, or one attached to it, still refers to."""
    values, errors, seen = [], [error], []
    while errors:
        current = errors.pop()
        if current is None or any(current is other for other in seen):
            continue
        seen.append(current)
        values.append(current)
        errors += [current.__context__, current.__cause__]
        trace = current.__traceback__
        while trace is not None:
            if trace.tb_frame.f_globals["__name__"].startswith(devices.__package__):
                values.extend(trace.tb_frame.f_locals.values())
            trace = trace.tb_next
    assert len(values) > len(seen)
    return values


def assert_closed(end) -> None:
    for action in (
        lambda: end.seal("file", b"", last=True), lambda: end.open(b"x"), lambda: end.open_reply([]), end.finish,
    ):
        with pytest.raises(MoveChannelBroken):
            action()


def test_every_move_draws_its_own_key() -> None:
    box = KeyBox()
    moves = device(LAPTOP, box)
    for number in range(5):
        moves.offer(f"operation-{number}", DESKTOP)
    moves.offer("operation-0", DESKTOP)
    assert len(box.sealed) == len({params["payload"] for params in box.sealed}) == 6


def test_one_offer_gives_the_target_one_channel(fixed_key) -> None:
    box = KeyBox()
    offer, source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    target = device(DESKTOP, box)
    first = target.accept(OPERATION, offer)
    with pytest.raises(MoveChannelBroken) as caught:
        target.accept(OPERATION, offer)
    assert held_keys(caught.value.__traceback__.tb_next.tb_frame.f_locals["opened"]) == []
    assert first.open(source.seal("file", b"one", last=True)).data == b"one"


def test_a_failed_accept_does_not_use_up_the_operation() -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    target = device(DESKTOP, box)
    box.failure = TailnetError("later", code="BAD_REQUEST")
    with pytest.raises(MoveChannelBroken):
        target.accept(OPERATION, offer)
    box.failure = None
    assert target.accept(OPERATION, offer).peer.device_id == LAPTOP


@pytest.mark.parametrize(("operation", "change"), [
    ("operation-2", {}), (OPERATION, {"uid": BOB}), (OPERATION, {"device_id": PHONE}), (OPERATION, {"local_device_id": PHONE}),
])
def test_the_same_key_opens_nothing_for_another_move(operation, change) -> None:
    source, target = connected()
    sender = channel.EncryptedMoveChannel(KEY, OPERATION, source.peer, source=True)
    wire = sender.seal("file", b"one", last=True)
    assert channel.EncryptedMoveChannel(KEY, OPERATION, target.peer, source=False).open(wire).data == b"one"
    other = channel.EncryptedMoveChannel(KEY, operation, replace(target.peer, **change), source=False)
    with pytest.raises(MoveChannelBroken):
        other.open(wire)


def test_the_target_is_checked_before_a_key_exists(monkeypatch) -> None:
    events = []

    class Port(KeyBox):
        def seal_move_key(self, params, *, deadline=None):
            events.append("seal")
            return super().seal_move_key(params, deadline=deadline)

    def read(space_id=None):
        events.append("check")
        return DeviceRosters(ALICE, LAPTOP, True, True, (views[0],))

    monkeypatch.setattr(devices, "secrets", SimpleNamespace(token_bytes=lambda size: events.append("key") or KEY[:size]))
    views = [roster()]
    moves = DeviceMoves(read, Port())
    moves.check(DESKTOP)
    moves.offer(OPERATION, DESKTOP)
    assert events == ["check", "check", "key", "seal"]
    events.clear()
    with pytest.raises(MoveRefused):
        moves.offer("operation-2", BOBS)
    views[0] = roster(rows=(row(LAPTOP), row(PHONE)))
    with pytest.raises(MoveRefused):
        moves.offer("operation-3", DESKTOP)
    assert events == ["check", "check"]


@pytest.mark.parametrize("failure", [
    TailnetError(f"request {PAYLOAD}", code="BAD_REQUEST"), TailnetError(PAYLOAD, code="PEER_UPGRADE_REQUIRED"),
])
def test_a_failed_handover_keeps_and_tells_no_key(fixed_key, caplog, failure) -> None:
    caplog.set_level(logging.DEBUG)
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    assert box.sealed[0]["payload"] == PAYLOAD
    box.failure = failure
    for action in (
        lambda: device(LAPTOP, box).offer("operation-2", DESKTOP), lambda: device(DESKTOP, box).accept(OPERATION, offer),
    ):
        with pytest.raises((MoveRefused, MoveChannelBroken)) as caught:
            action()
        assert held_keys(*raised_values(caught.value)) == []
        assert not any(form in str(caught.value) + repr(caught.value) + caplog.text for form in FORMS)


def test_a_malformed_answer_keeps_no_key(fixed_key) -> None:
    box = KeyBox()
    box.seal_move_key = lambda params, *, deadline=None: {}
    with pytest.raises(MoveRefused) as caught:
        device(LAPTOP, box).offer(OPERATION, DESKTOP)
    assert held_keys(*raised_values(caught.value)) == []


def test_a_refused_binding_keeps_no_key(fixed_key) -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    box.sealed[0]["binding"] = {**box.sealed[0]["binding"], "messageId": "other"}
    with pytest.raises(MoveChannelBroken) as caught:
        device(DESKTOP, box).accept(OPERATION, offer)
    assert held_keys(*raised_values(caught.value)) == []


@pytest.mark.parametrize("started", [False, True])
def test_cancel_drops_the_key_at_both_ends(fixed_key, caplog, started) -> None:
    caplog.set_level(logging.DEBUG)
    source, target = connected()
    if started:
        target.open(source.seal("prepare", b"", last=True))
        source.open(target.seal("ready", b"", last=True))
    for end in (source, target):
        parts = [part for part in (end._sending, end._receiving) if part is not None]
        assert held_keys(end) and held_keys(*parts)
        end.close()
        end.close()
        assert held_keys(end, *parts) == []
        assert_closed(end)
    assert not any(form in caplog.text for form in FORMS)


@pytest.mark.parametrize("started", [False, True])
def test_a_broken_channel_drops_the_key(fixed_key, started) -> None:
    source, target = connected()
    if started:
        target.open(source.seal("prepare", b"", last=True))
        source.open(target.seal("ready", b"", last=True))
    for end in (source, target):
        parts = [part for part in (end._sending, end._receiving) if part is not None]
        with pytest.raises(MoveChannelBroken) as caught:
            end.open(bytes(80))
        assert held_keys(end, *parts, *raised_values(caught.value)) == []
        assert_closed(end)


def test_a_wrong_kind_in_the_first_block_drops_the_key(fixed_key, monkeypatch) -> None:
    source, target = connected()
    wire = source.seal("file", b"one", last=True)
    monkeypatch.setattr(channel, "MAX_MOVE_BLOCKS", 0)
    with pytest.raises(MoveChannelBroken) as caught:
        target.open(wire)
    assert held_keys(target, *raised_values(caught.value)) == []


def test_cancel_does_not_wait_for_a_reply() -> None:
    source, target = connected()
    target.open(source.seal("prepare", b"", last=True))
    reply = target.seal("ready", b"", last=True)
    waiting, release, results, asked = Event(), Event(), [], []

    def replies():
        waiting.set()
        release.wait(5)
        yield reply
        asked.append("another reply")
        yield reply

    def read() -> None:
        try:
            results.append(source.open_reply(replies()))
        except MoveChannelBroken as error:
            results.append(error)

    reader = Thread(target=read)
    reader.start()
    assert waiting.wait(5)
    source.close()
    release.set()
    reader.join(5)
    assert [type(result) for result in results] == [MoveChannelBroken] and asked == []


def test_a_closed_channel_asks_for_no_reply() -> None:
    source, _target = connected()
    source.close()
    asked = []

    def replies():
        asked.append("a reply")
        yield b""

    with pytest.raises(MoveChannelBroken):
        source.open_reply(replies())
    assert asked == []


@pytest.mark.parametrize("ends", [connected, talking])
def test_replies_that_fail_drop_the_key(fixed_key, ends) -> None:
    source, _target = ends()
    parts = [part for part in (source._sending, source._receiving) if part is not None]

    def replies():
        yield b"noise"
        raise ConnectionError("the network is gone")

    with pytest.raises(ConnectionError, match="the network is gone") as caught:
        source.open_reply(replies())
    assert held_keys(source, *parts, *raised_values(caught.value)) == []
    assert_closed(source)


def interrupted(monkeypatch, box: KeyBox, place: str, error: BaseException) -> None:
    """Let the next step after the key exists end with ``error``."""

    def fail(*_values, **_options):
        raise error

    if place == "key port":
        box.seal_move_key = box.open_move_key = fail
    elif place == "encoding":
        monkeypatch.setattr(devices, "json", SimpleNamespace(dumps=fail, loads=devices.json.loads))
        monkeypatch.setattr(devices, "_binding", fail)
    else:
        monkeypatch.setattr(channel, "HKDF", lambda **_options: SimpleNamespace(derive=fail))


@pytest.mark.parametrize("place", ["key port", "encoding", "channel"])
@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(3), asyncio.CancelledError("stop"), RuntimeError(PAYLOAD)])
@pytest.mark.parametrize("name", ["offer", "accept"])
def test_an_interrupted_handover_keeps_no_key(fixed_key, monkeypatch, place, error, name) -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    source, target = device(LAPTOP, box), device(DESKTOP, box)
    interrupted(monkeypatch, box, place, error)
    with pytest.raises(BaseException) as caught:
        source.offer("operation-2", DESKTOP) if name == "offer" else target.accept(OPERATION, offer)
    assert type(caught.value) is (MoveChannelBroken if isinstance(error, RuntimeError) else type(error))
    assert held_keys(*raised_values(caught.value)) == []
    assert not any(form in repr(caught.value) for form in FORMS)
    if not isinstance(error, RuntimeError):
        assert caught.value.args == error.args


def test_an_accept_interrupted_at_its_end_closes_the_channel(fixed_key) -> None:
    box = KeyBox()
    offer, _source = device(LAPTOP, box).offer(OPERATION, DESKTOP)
    target = device(DESKTOP, box)

    class Accepted(set):
        def add(self, _operation):
            raise KeyboardInterrupt

    target._accepted = Accepted()
    with pytest.raises(KeyboardInterrupt) as caught:
        target.accept(OPERATION, offer)
    assert held_keys(*raised_values(caught.value)) == []


def test_an_interrupted_seal_drops_the_key(fixed_key, monkeypatch) -> None:
    source, _target = connected()
    sending = source._sending

    def fail(*_values):
        raise KeyboardInterrupt

    monkeypatch.setattr(channel, "_HEADER", SimpleNamespace(pack=fail))
    with pytest.raises(KeyboardInterrupt) as caught:
        source.seal("file", b"one", last=True)
    assert held_keys(source, sending, *raised_values(caught.value)) == []
    assert_closed(source)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), RuntimeError(PAYLOAD)])
def test_an_interrupted_first_block_drops_the_key(fixed_key, monkeypatch, error) -> None:
    source, target = connected()
    wire = source.seal("file", b"one", last=True)

    def fail(_secret):
        raise error

    monkeypatch.setattr(channel, "HKDF", lambda **_options: SimpleNamespace(derive=fail))
    with pytest.raises(BaseException) as caught:
        target.open(wire)
    assert type(caught.value) is (MoveChannelBroken if isinstance(error, RuntimeError) else KeyboardInterrupt)
    assert held_keys(target, *raised_values(caught.value)) == []
    assert_closed(target)


def waiting_readers():
    """Two threads that read from one end. The first waits for the network until ``release``."""
    source, target = talking()
    first, second = target.seal("file", b"one", last=True), target.seal("file", b"two", last=True)
    waiting, asked, release, results = Event(), Event(), Event(), {}

    def slow():
        waiting.set()
        release.wait(5)
        yield first

    def quick():
        asked.set()
        yield second

    def read(name, replies) -> None:
        try:
            results[name] = source.open_reply(replies()).data
        except MoveChannelBroken as error:
            results[name] = type(error)

    readers = [Thread(target=read, args=("first", slow)), Thread(target=read, args=("second", quick))]
    readers[0].start()
    assert waiting.wait(5)
    readers[1].start()
    early = asked.wait(0.3)
    return source, readers, release, results, early


def test_two_readers_take_turns() -> None:
    _source, readers, release, results, early = waiting_readers()
    release.set()
    for reader in readers:
        reader.join(5)
    assert results == {"first": b"one", "second": b"two"} and not early


def test_cancel_waits_for_no_reader() -> None:
    source, readers, release, results, _early = waiting_readers()
    closing = Thread(target=source.close)
    closing.start()
    closing.join(2)
    closed = not closing.is_alive()
    release.set()
    for reader in readers:
        reader.join(5)
    assert closed and results == {"first": MoveChannelBroken, "second": MoveChannelBroken}
