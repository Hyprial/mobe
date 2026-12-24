"""Time and length limits of one hc answer, and what they leave alone.

``_Pieces`` stands in for the connection. It hands out a fixed list of pieces
with a pause before each and then ends the stream, so a client without a limit
fails with another error and does not hang the test.
"""

from collections.abc import Sequence
import time
from typing import Any

import pytest

from mobe.core.app.terminals.client import rpc
from mobe.core.app.terminals.client.events import HcEventSubscription
from mobe.core.app.terminals.client.protocol import (
    HcDeliveryUnknownError,
    HcTransportError,
)
from mobe.core.app.terminals.client.rpc import HcClient

_SNAPSHOT = b'{"id":1,"result":{"seq":0,"terminals":[]}}\n'


class _Pieces:
    def __init__(self, pieces: Sequence[bytes], pause: float) -> None:
        self._pieces = list(pieces)
        self._pause = pause

    def settimeout(self, timeout: float | None) -> None:
        assert timeout is None or timeout > 0

    def sendall(self, _data: bytes) -> None:
        pass

    def recv(self, _size: int) -> bytes:
        if not self._pieces:
            return b""
        time.sleep(self._pause)
        return self._pieces.pop(0)

    def close(self) -> None:
        pass


def _serve(monkeypatch: pytest.MonkeyPatch, pieces: Sequence[bytes], pause: float) -> None:
    def connect(*_args: Any) -> _Pieces:
        return _Pieces(pieces, pause)

    monkeypatch.setattr(rpc, "connect_foreign_local_ipc", connect)


def test_an_answer_in_many_pieces_has_one_deadline(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, [b" "] * 100, 0.02)
    client = HcClient(tmp_path / "hc.sock", timeout=0.2)

    with pytest.raises(HcTransportError, match="timed out") as error:
        client.terminal_get("t1")
    assert type(error.value) is HcTransportError

    with pytest.raises(HcDeliveryUnknownError, match="timed out"):
        client.terminal_keys("t1", ["enter"])

    with pytest.raises(HcTransportError, match="timed out"):
        client.subscribe()


def test_an_answer_that_is_too_long_ends_the_request(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rpc, "_ANSWER_LIMIT", 1000, raising=False)
    _serve(monkeypatch, [b" " * 100] * 20, 0.0)
    client = HcClient(tmp_path / "hc.sock", timeout=5.0)

    with pytest.raises(HcTransportError, match="too long") as error:
        client.terminal_get("t1")
    assert type(error.value) is HcTransportError

    with pytest.raises(HcDeliveryUnknownError, match="too long"):
        client.terminal_send("t1", "text")


def test_the_limits_of_an_answer_do_not_cut_off_events(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rpc, "_ANSWER_LIMIT", 1000, raising=False)
    event = b'{"method":"event","params":{"seq":1,"type":"title"}}\n'
    _serve(monkeypatch, [_SNAPSHOT, *([b" " * 100] * 20), event], 0.02)
    client = HcClient(tmp_path / "hc.sock", timeout=5.0)
    subscription = HcEventSubscription(client, read_timeout=0.1)

    assert subscription.next_event().seq == 1
