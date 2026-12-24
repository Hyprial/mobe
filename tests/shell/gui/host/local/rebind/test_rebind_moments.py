"""A write that meets an account change, seen only from the browser side (#2292).

The account changes at three moments: after the host's last check but before the
daemon is called, while the daemon holds the write, and after the daemon answered but
before the browser is told. In each the write runs at most once, never under the other
account, and the reply says ``unknown`` exactly when the daemon was called. The same
holds when the receipt is lost without an account change. ``authority`` is the only
seam: it is read before every step, so a change placed inside one read is exact and no
wait is a sleep. The daemon is the scripted ``PhaseDaemon`` and its call list is the
count of what really left.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from mobe.kernel import ipc_errors
from tests.shell.gui.host.local.support import FAILURE_BOUND_SECONDS, open_local, serve, world
from tests.shell.request_http.rebind.support import OTHER, OWNER, write_home

WRITE = "agent.stop"
PARAMS = {"name": "worker"}
CONTRACT = Path(__file__).parents[6] / "contract" / "daemon-request" / "openapi.json"


def _receipt() -> dict[str, Any]:
    operation = json.loads(CONTRACT.read_text(encoding="utf-8"))["paths"][f"/daemon/request/{WRITE}"]["post"]
    return next(example["result"] for example in operation["x-mobe-examples"] if example["kind"] == "success")


class Scene:
    """One served host whose account the test changes inside a chosen authority read."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = tmp_path
        self.daemon = world(tmp_path, monkeypatch, phase="serving")
        self.daemon.handlers[WRITE] = lambda _params: _receipt()
        self.local = open_local(tmp_path)
        self.reads_left: int | None = None
        self.changed_before_the_answer = False

    def change_account(self) -> None:
        before = self.local.authority()
        write_home(self.home, owner=OTHER)
        self.daemon.become_serving(OTHER, epoch="daemon-epoch-9")
        assert self.local.wait_for_change(before, FAILURE_BOUND_SECONDS)

    def authority(self) -> Any:
        """The current authority; the armed read answers with the value before or after the change."""
        if self.changed_before_the_answer:
            self.changed_before_the_answer = False
            self.change_account()
        value = self.local.authority()
        if self.reads_left is not None:
            self.reads_left -= 1
            if self.reads_left == 0:
                self.reads_left = None
                self.change_account()
        return value

    @property
    def writes(self) -> list[dict[str, Any]]:
        return [params for method, params in self.daemon.calls if method == WRITE]

    def run(self, before_write: Callable[[], None] = lambda: None) -> Any:
        async def scenario(gateway: Any) -> Any:
            opened = await gateway.open()
            assert opened.session["principal"]["owner"] == OWNER
            before_write()
            return await gateway.call(f"/daemon/request/{WRITE}", method="POST", body=PARAMS, headers=opened.headers())

        try:
            return serve(self.local, scenario, authority=self.authority)
        finally:
            self.local.close()


def test_the_write_runs_once_without_a_change(tmp_path, monkeypatch) -> None:
    scene = Scene(tmp_path, monkeypatch)
    reply = scene.run()
    assert (reply.status, reply.json["ok"], reply.json["dispatch"]) == (200, True, "dispatched"), reply.raw
    assert scene.writes == [PARAMS]


def test_a_change_after_the_last_check_and_before_the_call_sends_nothing(tmp_path, monkeypatch) -> None:
    scene = Scene(tmp_path, monkeypatch)
    reply = scene.run(lambda: setattr(scene, "reads_left", 2))
    assert reply.status >= 400 and reply.json["ok"] is False, reply.raw
    assert scene.writes == []


def test_a_change_while_the_daemon_holds_the_write_is_unknown(tmp_path, monkeypatch) -> None:
    scene = Scene(tmp_path, monkeypatch)

    def held(_params: dict[str, Any]) -> dict[str, Any]:
        scene.change_account()
        return _receipt()

    scene.daemon.handlers[WRITE] = held
    reply = scene.run()
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (409, "GUI_SESSION_CHANGED", "unknown"), reply.raw
    assert scene.writes == [PARAMS]


def test_a_change_after_the_answer_and_before_the_reply_is_unknown(tmp_path, monkeypatch) -> None:
    scene = Scene(tmp_path, monkeypatch)

    def answered(_params: dict[str, Any]) -> dict[str, Any]:
        scene.changed_before_the_answer = True
        return _receipt()

    scene.daemon.handlers[WRITE] = answered
    reply = scene.run()
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (409, "GUI_SESSION_CHANGED", "unknown"), reply.raw
    assert scene.writes == [PARAMS]


@pytest.mark.parametrize(
    "lost",
    [
        ipc_errors.DaemonDisconnectedError("connection lost after the request was sent"),
        ipc_errors.IpcTimeoutError("no receipt in time", before_send=False),
        RuntimeError("unexpected"),
    ],
    ids=["disconnected", "timeout", "unexpected"],
)
def test_a_lost_receipt_is_unknown_and_never_sent_again(tmp_path, monkeypatch, lost) -> None:
    scene = Scene(tmp_path, monkeypatch)
    scene.daemon.refusals[WRITE] = lost
    reply = scene.run()
    assert reply.json["ok"] is False and reply.json["dispatch"] == "unknown", reply.raw
    assert scene.writes == [PARAMS]


def test_an_unusable_receipt_is_unknown_and_never_sent_again(tmp_path, monkeypatch) -> None:
    scene = Scene(tmp_path, monkeypatch)
    scene.daemon.handlers[WRITE] = lambda _params: {"not": "a receipt"}
    reply = scene.run()
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (502, "INVALID_RESPONSE", "unknown"), reply.raw
    assert scene.writes == [PARAMS]
