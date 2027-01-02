from __future__ import annotations

import ast
import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.services.forwarding.controller import ForwardingSidecarController
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.edge.services.forwarding.replies import ReplyDispatcher


class _FakeStdout:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines
        self.consumed: list[bytes] = []

    def __iter__(self):
        for line in self._lines:
            self.consumed.append(line)
            yield line


class _FakeProcess:
    def __init__(self, lines: list[bytes], status: int | None = 7) -> None:
        self.stdout = _FakeStdout(lines)
        self._status = status

    def poll(self) -> int | None:
        return self._status


def _reader(lines: list[bytes], status: int | None = 7):
    controller = object.__new__(ForwardingSidecarController)
    controller._process = _FakeProcess(lines, status)
    controller._replies = ReplyDispatcher()
    controller._reply_to_admission_read = lambda _line: False
    return controller


def test_stdout_reader_delivers_valid_frames_and_ignores_non_string_ids() -> None:
    lines = [
        (json.dumps({"v": 8, "requestId": "target", "event": "first"}) + "\n").encode(),
        (json.dumps({"v": 8, "requestId": [], "event": "invalid-id"}) + "\n").encode(),
        (json.dumps({"v": 8, "requestId": "target", "event": "second"}) + "\n").encode(),
    ]
    controller = _reader(lines)
    waiter = controller._replies.register("target")

    controller._read_stdout()

    assert [waiter.mailbox.get_nowait()["event"], waiter.mailbox.get_nowait()["event"]] == [
        "first",
        "second",
    ]
    assert len(controller._process.stdout.consumed) == 3


@pytest.mark.parametrize(
    ("lines", "status", "code", "message", "cause"),
    [
        ([b"not-json\n", b'{"v":8,"requestId":"target"}\n'], 7, "BAD_REQUEST", "forwarding sidecar emitted invalid JSON", "invalid-reply"),
        ([b"x" * (1024 * 1024 + 1), b'{"v":8,"requestId":"target"}\n'], 7, "BAD_REQUEST", "forwarding sidecar emitted invalid JSON", "invalid-reply"),
        ([(json.dumps({"v": 7}) + "\n").encode(), b'{"v":8,"requestId":"target"}\n'], 7, "SIDECAR_PROTOCOL_MISMATCH", "forwarding sidecar protocol mismatch: expected v8, saw v7", "protocol-mismatch"),
        ([], 7, "BAD_REQUEST", "forwarding sidecar closed stdout with status 7", "pipe-closed"),
    ],
)
def test_stdout_reader_fatal_errors_drain_stdout_and_wake_waiters(
    lines, status, code, message, cause
) -> None:
    controller = _reader(lines, status)
    waiter = controller._replies.register("target")
    result: list[BaseException] = []

    def wait_for_reply() -> None:
        try:
            controller._next(waiter, deadline=time.monotonic() + 2)
        except BaseException as error:
            result.append(error)

    thread = threading.Thread(target=wait_for_reply)
    thread.start()
    controller._read_stdout()
    thread.join(1)

    assert not thread.is_alive()
    assert len(result) == 1
    assert isinstance(result[0], ForwardingSidecarError)
    assert result[0].code == code
    assert str(result[0]) == message
    assert result[0].cause == cause
    assert result[0] is not controller._replies.fatal
    assert len(controller._process.stdout.consumed) == len(lines)


def _legacy_controller() -> ForwardingSidecarController:
    controller = object.__new__(ForwardingSidecarController)
    controller._lock = threading.Lock()
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    controller._forwarding_request_ids = False
    controller._timeout = 1.0
    controller._closing = False
    controller._process = SimpleNamespace(poll=lambda: None)
    controller._send = lambda _payload: None
    controller._terminate_owned_process = lambda: None
    return controller


def _wait_for_untagged_waiter(controller: ForwardingSidecarController):
    deadline = time.monotonic() + 1
    while controller._replies._untagged_waiter is None and time.monotonic() < deadline:
        time.sleep(0.001)
    assert controller._replies._untagged_waiter is not None
    return controller._replies._untagged_waiter


def test_legacy_expose_discards_a_timed_out_receipt_before_reusing_the_wire() -> None:
    controller = _legacy_controller()
    controller._timeout = 0.01
    controller._expose_capable = True
    controller._expiry_capable = False
    port = {"port": 8447, "target": "tcp:127.0.0.1:8447", "proxyProtocol": "none"}
    old = "nodekey:" + "a" * 64
    new = "nodekey:" + "b" * 64
    writes = []
    controller._send = writes.append
    with pytest.raises(ForwardingSidecarError, match="timed out"):
        controller.expose(port, admission="keys", keys=[old])
    assert len(writes) == 1
    assert "requestId" not in writes[0]
    receive = controller._next
    delivered = []

    def receive_late(waiter, *, deadline):
        if not delivered:
            controller._replies.deliver({"event": "exposed", **port, "admission": "keys", "keyCount": 1})
            delivered.append("old")
        if len(writes) == 2:
            controller._replies.deliver({"event": "error", "code": "INTERNAL"})
            delivered.append("new")
        return receive(waiter, deadline=deadline)

    controller._next = receive_late
    with pytest.raises(ForwardingSidecarError) as refused:
        controller.expose(port, admission="keys", keys=[new])
    assert refused.value.code == "INTERNAL"
    assert [item["keys"] for item in writes] == [[old], [new]]
    assert delivered == ["old", "new"]
    assert controller._replies._untagged_waiter is None


@pytest.mark.parametrize("late", [False, True])
def test_legacy_exposure_ignores_notifications_between_replies(late: bool) -> None:
    controller = _legacy_controller()
    controller._timeout = 0.01
    controller._terminate_owned_process = lambda: pytest.fail("a notification retired a live sidecar")
    commands = []
    controller._send = commands.append
    request = {"v": 8, "op": "expose", "port": 8447}
    if late:
        with pytest.raises(ForwardingSidecarError, match="timed out"):
            controller._request(request, "exposed")
    roster = controller._replies.register("roster")

    def notify():
        controller._replies.deliver({"event": "membership-changed", "revision": 4})
        controller._replies.deliver({"requestId": "roster", "event": "membership-status"})
        controller._replies.deliver({"event": "readiness", "readiness": {"member": True}})

    if late:
        notify()
        controller._replies.deliver({"event": "exposed", "port": 8447})

    def submit(payload):
        commands.append(payload)
        if not late:
            notify()
        controller._replies.deliver({"event": "error", "code": "INTERNAL"})

    controller._send = submit
    with pytest.raises(ForwardingSidecarError) as refused:
        controller._request(request, "exposed")
    assert refused.value.code == "INTERNAL"
    assert commands == [request] * (2 if late else 1)
    assert roster.mailbox.get_nowait() == {"requestId": "roster", "event": "membership-status"}
    assert roster.mailbox.empty()
    assert controller._replies.fatal is None
    assert controller._replies._untagged_waiter is None
    controller._replies.unregister(roster)


def test_missing_legacy_reply_prevents_an_ambiguous_second_write() -> None:
    controller = _legacy_controller()
    controller._timeout = 0.01
    writes, retired = [], []
    controller._send = writes.append
    controller._terminate_owned_process = lambda: retired.append(True)
    with pytest.raises(ForwardingSidecarError, match="timed out"):
        controller._request({"v": 8, "op": "status"}, "state")
    assert retired == []
    with pytest.raises(ForwardingSidecarError, match="timed out"):
        controller._request({"v": 8, "op": "unexpose", "port": 8447}, "unexposed")
    assert writes == [{"v": 8, "op": "status"}]
    assert retired == [True]
    assert controller._replies._untagged_waiter is None


def test_close_after_a_legacy_timeout_releases_the_waiter() -> None:
    controller = _legacy_controller()
    controller._timeout = 0.01
    with pytest.raises(ForwardingSidecarError, match="timed out"):
        controller._request({"v": 8, "op": "status"}, "state")
    controller.close()
    assert controller._replies._untagged_waiter is None


def test_legacy_status_ignores_late_tagged_replies() -> None:
    controller = _legacy_controller()
    status_result: list[dict[str, object]] = []
    status = threading.Thread(
        target=lambda: status_result.append(controller._request({"v": 8, "op": "status"}, "state"))
    )
    status.start()
    _wait_for_untagged_waiter(controller)
    controller._replies.deliver({"v": 8, "requestId": "late", "event": "state"})
    assert status.is_alive()
    controller._replies.deliver({"v": 8, "event": "state"})
    status.join(1)

    assert status_result == [{"v": 8, "event": "state"}]


def test_legacy_close_ignores_late_tagged_replies() -> None:
    controller = _legacy_controller()
    close = threading.Thread(target=controller.close)
    close.start()
    waiter = _wait_for_untagged_waiter(controller)
    controller._replies.deliver({"v": 8, "requestId": "late", "event": "exited"})
    close.join(0.1)
    assert close.is_alive()
    assert waiter.mailbox.empty()
    controller._replies.deliver({"v": 8, "event": "exited"})
    close.join(1)
    assert not close.is_alive()


def test_concurrent_requests_receive_reverse_order_replies() -> None:
    dispatcher = ReplyDispatcher()
    first = dispatcher.register("first")
    second = dispatcher.register("second")

    dispatcher.deliver({"requestId": "second", "event": "second"})
    dispatcher.deliver({"requestId": "first", "event": "first"})

    assert first.mailbox.get_nowait()["event"] == "first"
    assert second.mailbox.get_nowait()["event"] == "second"


def test_late_reply_after_unregister_is_dropped() -> None:
    dispatcher = ReplyDispatcher()
    old = dispatcher.register("old")
    dispatcher.unregister(old)
    dispatcher.deliver({"requestId": "old", "event": "late"})
    current = dispatcher.register("current")
    dispatcher.deliver({"requestId": "current", "event": "current"})

    assert current.mailbox.get_nowait()["event"] == "current"
    assert old.mailbox.empty()


def test_untagged_error_reaches_current_request_only() -> None:
    dispatcher = ReplyDispatcher()
    request = dispatcher.register("request", untagged="error")
    roster = dispatcher.register("roster")

    dispatcher.deliver({"event": "error", "code": "busy"})

    assert request.mailbox.get_nowait()["code"] == "busy"
    assert roster.mailbox.empty()


def test_untagged_sidecar_replies_use_one_waiter() -> None:
    dispatcher = ReplyDispatcher()
    waiter = dispatcher.register(None, untagged="any")

    dispatcher.deliver({"event": "state"})

    assert waiter.mailbox.get_nowait()["event"] == "state"
    with pytest.raises(RuntimeError, match="only one"):
        dispatcher.register(None, untagged="any")


def test_untagged_waiters_drop_tagged_events_and_startup_accepts_them() -> None:
    dispatcher = ReplyDispatcher()
    legacy = dispatcher.register(None, untagged="any")
    dispatcher.deliver({"requestId": "late", "event": "state"})
    assert legacy.mailbox.empty()
    dispatcher.unregister(legacy)
    startup = dispatcher.register(None, untagged="all")
    dispatcher.deliver({"requestId": "startup", "event": "state"})
    assert startup.mailbox.get_nowait()["event"] == "state"


def test_next_returns_a_reply_already_queued_after_deadline() -> None:
    controller = object.__new__(ForwardingSidecarController)
    waiter = ReplyDispatcher().register("request")
    reply = {"v": 8, "event": "state", "requestId": "request"}
    waiter.mailbox.put(reply)

    assert controller._next(waiter, deadline=time.monotonic() - 1) == reply


def test_next_preserves_internal_cause_when_cloning_a_fatal_error() -> None:
    controller = object.__new__(ForwardingSidecarController)
    waiter = ReplyDispatcher().register("request")
    waiter.mailbox.put(ForwardingSidecarError("closed", code="FORWARD_PROTOCOL", cause="pipe-closed"))

    with pytest.raises(ForwardingSidecarError) as caught:
        controller._next(waiter, deadline=time.monotonic() + 1)

    assert str(caught.value) == "closed"
    assert caught.value.code == "FORWARD_PROTOCOL"
    assert caught.value.cause == "pipe-closed"


def test_membership_response_preserves_timeout_cause_when_rebuilding_the_error() -> None:
    controller = object.__new__(ForwardingSidecarController)
    waiter = ReplyDispatcher().register("request")
    deadline = time.monotonic() - 1

    with pytest.raises(ForwardingSidecarError) as original:
        controller._next(waiter, deadline=deadline)
    assert original.value.code == "FORWARD_PROTOCOL"
    assert str(original.value) == "forwarding sidecar response timed out"
    assert original.value.cause == "response-timeout"

    with pytest.raises(ForwardingSidecarError) as caught:
        controller._membership_response("membership-status", "request", 3.0, waiter, deadline)

    assert str(caught.value) == "Tailnet membership command membership-status timed out after 3s."
    assert caught.value.code == "MEMBERSHIP_SIDECAR_TIMEOUT"
    assert caught.value.cause == "response-timeout"
    assert caught.value.details == {"operation": "membership-status", "leg": "membership-status", "budgetSeconds": 3.0}


@pytest.mark.parametrize(
    ("status", "cause", "message"),
    [(7, "sidecar-exited", "forwarding sidecar exited with status 7"),
     (None, "pipe-closed", "forwarding sidecar stdin closed")],
)
def test_send_classifies_exit_and_closed_pipe(status, cause, message) -> None:
    def write(_payload):
        raise BrokenPipeError

    controller = object.__new__(ForwardingSidecarController)
    controller._process = SimpleNamespace(
        poll=lambda: status, returncode=status, stdin=SimpleNamespace(write=write)
    )
    with pytest.raises(ForwardingSidecarError) as caught:
        controller._send({"op": "status"})
    assert (caught.value.code, str(caught.value), caught.value.cause) == ("FORWARD_PROTOCOL", message, cause)


def test_remote_error_fallback_cause_keeps_wire_code_and_message() -> None:
    controller = _legacy_controller()
    controller._send = lambda _payload: controller._replies.deliver({"event": "error", "message": "busy"})
    with pytest.raises(ForwardingSidecarError) as caught:
        controller._request({"op": "status"}, "state")
    assert (caught.value.code, str(caught.value), caught.value.cause) == (
        "FORWARD_PROTOCOL", "FORWARD_PROTOCOL: busy", "remote-error"
    )
    assert controller._forwarding_error({"code": "UNAVAILABLE"}).cause is None


def test_fatal_error_wakes_all_waiters_and_is_sticky() -> None:
    dispatcher = ReplyDispatcher()
    first = dispatcher.register("first")
    second = dispatcher.register("second")
    fatal = ForwardingSidecarError("invalid", code="BAD_REQUEST")

    assert dispatcher.fail(fatal) is fatal
    assert first.mailbox.get_nowait() is fatal
    assert second.mailbox.get_nowait() is fatal
    assert dispatcher.fail(ForwardingSidecarError("other", code="FORWARD_PROTOCOL")) is fatal

    later = dispatcher.register("later")
    assert later.mailbox.get_nowait() is fatal


def test_failed_send_unregisters_request_waiter() -> None:
    controller = object.__new__(ForwardingSidecarController)
    controller._lock = threading.Lock()
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    controller._forwarding_request_ids = True

    def send(_payload):
        raise ForwardingSidecarError("send failed", code="FORWARD_PROTOCOL")

    controller._send = send
    with pytest.raises(ForwardingSidecarError, match="send failed"):
        controller._request({"v": 8, "op": "status"}, "state")

    assert not controller._replies._waiters
    assert controller._replies._untagged_waiter is None


def test_cancel_unregisters_request_waiter() -> None:
    controller = object.__new__(ForwardingSidecarController)
    controller._lock = threading.Lock()
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    controller._timeout = 1.0
    controller._forwarding_request_ids = True
    cancel = threading.Event()
    controller._client_key_derivation_capable = True
    controller._send = lambda _payload: cancel.set()

    with pytest.raises(ForwardingSidecarError, match="cancelled"):
        controller.derive_client_key_correlated(
            "nodekey:" + "11" * 32, timeout=0.1, cancel=cancel
        )

    assert not controller._replies._waiters
    assert controller._replies._untagged_waiter is None


def test_an_error_without_a_code_is_refused() -> None:
    with pytest.raises(TypeError, match="code"):
        ForwardingSidecarError("missing code")


_CAUSES = {
    "response-timeout", "queue-full", "sidecar-exited", "pipe-closed", "shutdown",
    "protocol-mismatch", "invalid-reply", "remote-error", "invalid-request",
    "invalid-record", "conflict", "not-configured", "reconcile-failed", "roster-unverified",
}


def _unexplained(call: ast.Call) -> bool:
    given = {keyword.arg: keyword.value for keyword in call.keywords}
    code, cause = given.get("code"), given.get("cause")
    if code is None:
        return True
    named = code.value if isinstance(code, ast.Constant) else getattr(code, "attr", getattr(code, "id", ""))
    if named != "FORWARD_PROTOCOL" and (isinstance(code, ast.Constant) or named.isupper()):
        return False
    values = (cause.body, cause.orelse) if isinstance(cause, ast.IfExp) else (cause,)
    return any(
        value is None or (isinstance(value, ast.Constant) and value.value not in _CAUSES) for value in values
    )


@pytest.mark.parametrize(("source", "unexplained"), [
    ('E("m")', True),
    ('E("m", code="FORWARD_PROTOCOL")', True),
    ('E("m", code="FORWARD_PROTOCOL", cause="typo")', True),
    ('E("m", code=code)', True),
    ('E("m", code=error.code)', True),
    ('E("m", code=code, cause=None)', True),
    ('E("m", code=code, cause="typo")', True),
    ('E("m", code=ipc_errors.FORWARD_PROTOCOL)', True),
    ('E("m", code="FORWARD_PROTOCOL", cause="queue-full")', False),
    ('E("m", code=code, cause=remote_cause(code))', False),
    ('E("m", code="BAD_REQUEST")', False),
    ('E("m", code=ipc_errors.SERVICE_UNAVAILABLE)', False),
])
def test_the_cause_rule_itself(source, unexplained) -> None:
    assert _unexplained(ast.parse(source, mode="eval").body) is unexplained


def test_every_sidecar_error_that_can_be_forward_protocol_names_a_cause() -> None:
    root = Path(__file__).resolve().parents[4]
    checked = 0
    missing: list[str] = []
    for path in sorted([*root.glob("src/mobe/**/*.py"), *root.glob("scripts/**/*.py")]):
        source = path.read_text(encoding="utf-8")
        if "ForwardingSidecarError(" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            if getattr(node.func, "id", getattr(node.func, "attr", None)) != "ForwardingSidecarError":
                continue
            checked += 1
            if _unexplained(node):
                missing.append(f"{path.relative_to(root)}:{node.lineno}")
    assert checked > 100
    assert not missing, missing


def test_fatal_error_wakes_waiters_blocked_in_queue_get() -> None:
    dispatcher = ReplyDispatcher()
    waiter = dispatcher.register("request")
    received: list[BaseException] = []

    def receive() -> None:
        received.append(waiter.mailbox.get(timeout=1))

    thread = threading.Thread(target=receive)
    thread.start()
    dispatcher.fail(ForwardingSidecarError("closed", code="FORWARD_PROTOCOL"))
    thread.join(1)

    assert not thread.is_alive()
    assert len(received) == 1
    assert isinstance(received[0], ForwardingSidecarError)
    with pytest.raises(queue.Empty):
        waiter.mailbox.get_nowait()
