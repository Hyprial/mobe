from __future__ import annotations

from asyncio import CancelledError
import base64
from threading import Event, Thread
import traceback

import pytest

from .support import ADAPTER, OPERATION, SOURCE, TARGET, KeyBox, block_values, confirm_first_block, connected, endpoint, port


def key_forms(payload: str) -> tuple[bytes, tuple[str, ...]]:
    key = base64.urlsafe_b64decode(payload + "=")
    assert len(key) == 32
    return key, (payload, base64.b64encode(key).decode().rstrip("="), key.hex(), repr(key)[2:-1])


def secrets_reachable(key: bytes, *roots: object) -> list[object]:
    found, seen, queue = [], set(), list(roots)
    while queue:
        value = queue.pop()
        if id(value) in seen or isinstance(value, (KeyBox, type)):
            continue
        seen.add(id(value))
        module = type(value).__module__
        if isinstance(value, bytes) and value == key or type(value).__name__ == "AESGCM":
            found.append(value)
        elif isinstance(value, str) and any(form in value for form in key_forms(base64.urlsafe_b64encode(key).decode().rstrip("="))[1]):
            found.append(value)
        elif isinstance(value, dict):
            queue.extend(value.values())
        elif isinstance(value, (tuple, list, set, frozenset)):
            queue.extend(value)
        elif module.startswith(ADAPTER):
            queue.extend(getattr(value, "__dict__", {}).values())
            for cls in type(value).__mro__:
                for slot in getattr(cls, "__slots__", ()):
                    if hasattr(value, slot):
                        queue.append(getattr(value, slot))
    return found


def adapter_trace_values(error: BaseException) -> list[object]:
    values: list[object] = []
    errors: list[BaseException | None] = [error]
    seen: set[int] = set()
    adapter_frames = 0
    while errors:
        current = errors.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        errors.extend((current.__cause__, current.__context__))
        values.extend(current.args)
        trace = current.__traceback__
        while trace is not None:
            if trace.tb_frame.f_globals["__name__"].startswith(ADAPTER):
                adapter_frames += 1
                values.extend(trace.tb_frame.f_locals.values())
            trace = trace.tb_next
    assert adapter_frames > 0, "the traceback inspection must reach an adapter frame"
    return values


def assert_closed(channel) -> None:
    for action in (lambda: channel.seal("file", b"", last=True), lambda: channel.open(b""), channel.finish):
        with pytest.raises(port().MoveChannelBroken):
            action()


def test_each_new_offer_draws_a_distinct_key() -> None:
    box = KeyBox()
    moves = endpoint(SOURCE, box)
    for operation in ("attempt-1", "attempt-2", "attempt-3"):
        _, channel = moves.offer(operation, TARGET)
        channel.close()
    keys = [key_forms(entry["payload"])[0] for entry in box.sealed]
    assert len(set(keys)) == 3


@pytest.mark.parametrize("confirmed", [False, True])
def test_close_releases_keys_on_both_ends_and_disables_further_use(confirmed) -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    target = endpoint(TARGET, box).accept(OPERATION, offer)
    key, _forms = key_forms(box.sealed[0]["payload"])
    try:
        if confirmed:
            confirm_first_block(source, target)
        for end in (source, target):
            assert secrets_reachable(key, end), "the control must observe live key or cipher material"
            end.close()
            end.close()
            assert not secrets_reachable(key, end)
            assert_closed(end)
    finally:
        source.close()
        target.close()


def test_refused_envelope_leaves_no_key_in_adapter_error_or_logs(caplog) -> None:
    class BadKeyBox(KeyBox):
        def seal_move_key(self, params, *, deadline=None):
            super().seal_move_key(params, deadline=deadline)
            raise ValueError(params["payload"])

    box = BadKeyBox()
    moves = endpoint(SOURCE, box)
    boundary = port()
    with pytest.raises((boundary.MoveRefused, boundary.MoveChannelBroken)) as failure:
        moves.offer(OPERATION, TARGET)
    payload = box.sealed[0]["payload"]
    key, forms = key_forms(payload)
    text = "".join(traceback.format_exception(failure.value)) + repr(failure.value) + caplog.text
    assert not any(form in text for form in forms)
    assert not secrets_reachable(key, *adapter_trace_values(failure.value))


def test_bad_open_binding_releases_key_and_allows_a_valid_retry() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    target = endpoint(TARGET, box)
    binding = box.sealed[0]["binding"]
    key, forms = key_forms(box.sealed[0]["payload"])
    try:
        box.sealed[0]["binding"] = {**binding, "messageId": "wrong-operation"}
        with pytest.raises(port().MoveChannelBroken) as failure:
            target.accept(OPERATION, offer)
        assert not any(form in repr(failure.value) for form in forms)
        assert not secrets_reachable(key, *adapter_trace_values(failure.value))
        box.sealed[0]["binding"] = binding
        accepted = target.accept(OPERATION, offer)
        try:
            assert accepted.peer.device_id == SOURCE
        finally:
            accepted.close()
    finally:
        source.close()


def test_cancelled_key_open_and_channel_close_both_allow_reaccepting_the_operation() -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    target = endpoint(TARGET, box)
    payload = box.sealed[0]["payload"]
    key, forms = key_forms(payload)
    try:
        box.failure = CancelledError(payload)
        with pytest.raises(CancelledError) as failure:
            target.accept(OPERATION, offer)
        assert not any(form in repr(failure.value) for form in forms)
        assert not secrets_reachable(key, *adapter_trace_values(failure.value))
        box.failure = None
        first = target.accept(OPERATION, offer)
        try:
            assert first.peer.device_id == SOURCE
        finally:
            first.close()
        second = target.accept(OPERATION, offer)
        try:
            assert second is not first
            assert block_values(second.open(source.seal("prepare", b"", last=True))) == ("prepare", b"", True)
        finally:
            second.close()
    finally:
        source.close()


@pytest.mark.parametrize("error_type", [TimeoutError, CancelledError])
def test_reply_timeout_or_cancellation_closes_and_redacts_the_channel(error_type) -> None:
    box = KeyBox()
    offer, source = endpoint(SOURCE, box).offer(OPERATION, TARGET)
    key, forms = key_forms(box.sealed[0]["payload"])
    boundary = port()
    expected = CancelledError if error_type is CancelledError else boundary.MoveChannelBroken

    def replies():
        yield b"noise"
        raise error_type(forms[0])

    try:
        source.seal("prepare", b"", last=True)
        assert secrets_reachable(key, source)
        with pytest.raises(expected) as failure:
            source.open_reply(replies())
        text = "".join(traceback.format_exception(failure.value))
        assert not any(form in text for form in forms)
        assert not secrets_reachable(key, source, *adapter_trace_values(failure.value))
        assert_closed(source)
        assert box.sealed[0]["payload"].encode() not in offer
    finally:
        source.close()


def test_open_channel_advances_reply_candidates_until_one_authenticates() -> None:
    source, target = connected()
    requested: list[int] = []
    try:
        target.open(source.seal("prepare", b"", last=True))
        wire = target.seal("ready", b"synthetic reply", last=True)

        def replies():
            for index, candidate in enumerate((b"noise", wire, b"unused"), start=1):
                requested.append(index)
                yield candidate

        opened = source.open_reply(replies())
        assert block_values(opened) == ("ready", b"synthetic reply", True)
        assert requested == [1, 2]
    finally:
        source.close()
        target.close()


def test_closed_channel_never_advances_a_reply_iterator() -> None:
    source, target = connected()
    requested: list[int] = []
    try:
        target.open(source.seal("prepare", b"", last=True))
        wire = target.seal("ready", b"synthetic reply", last=True)

        def replies():
            requested.append(1)
            yield wire

        source.close()
        with pytest.raises(port().MoveChannelBroken):
            source.open_reply(replies())
        assert requested == []
    finally:
        source.close()
        target.close()


def test_close_finishes_while_a_reader_waits_for_a_reply() -> None:
    source, target = connected()
    target.open(source.seal("prepare", b"", last=True))
    wire = target.seal("ready", b"", last=True)
    entered, release, closed = Event(), Event(), Event()
    requested: list[int] = []
    released_in_time: list[bool] = []
    results: list[object] = []
    error = port().MoveChannelBroken

    def replies():
        requested.append(1)
        entered.set()
        released_in_time.append(release.wait(10))
        yield wire
        requested.append(2)
        yield b"unused"

    def read() -> None:
        try:
            results.append(source.open_reply(replies()))
        except BaseException as failure:
            results.append(type(failure))

    def close() -> None:
        source.close()
        closed.set()

    reader = Thread(target=read, daemon=True)
    closer = Thread(target=close, daemon=True)
    reader.start()
    try:
        entered_in_time = entered.wait(5)
        closer.start()
        closed_while_waiting = closed.wait(2)
    finally:
        release.set()
        reader.join(5)
        if closer.ident is not None:
            closer.join(5)
        target.close()
    assert entered_in_time, "the reader did not reach the waiting iterator"
    assert closed_while_waiting, "channel close waited for the reply iterator"
    assert not reader.is_alive() and not closer.is_alive()
    assert released_in_time == [True], "the reply iterator timed out"
    assert requested == [1]
    assert results == [error]
    assert_closed(source)


def test_block_and_wire_representations_hide_content() -> None:
    source, target = connected()
    payload = b"unique synthetic content marker"
    try:
        wire = source.seal("prepare", payload, last=True)
        received = target.open(wire)
        assert received.data == payload
        assert payload not in wire
        assert payload.decode() not in repr(received)
    finally:
        source.close()
        target.close()
