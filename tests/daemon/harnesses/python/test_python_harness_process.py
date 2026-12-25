# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - PythonHarnessProcess now receives its PAC/inbox delivery_gate explicitly
#   from core/app composition (python_worker_delivery_gate); standalone tests
#   inject it and patch delivery_pending on mobe.core.domain.messaging.interface.
"""Parent-side Jev admission, result, and JSONL log tests.

Reduced worker environments preserve an ambient SYSTEMROOT when present;
isolated HOME selection and the PATH-only failure probes remain unchanged.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mobe.core.runtime.ports import HarnessDelivery, HarnessResultStatus
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxMessage,
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.kernel import HarnessLaunchSpec
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.operations.top import read_worker_turn_stats
from mobe.core.edge.adapters.harness import python_worker
from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess
from mobe.core.runtime.harness.worker_channel import build_worker_channel


from tests.daemon.inbox.authority.full_writer.support import PARSED_PAYLOAD, stop_parsing

from .support import BINDING, bound_spec, child_launch


def _environment(state_dir: Path | None = None) -> dict[str, str]:
    environment = {
        name: value
        for name, value in os.environ.items()
        if name in {"PATH", "HOME", "LANG", "PYTHONPATH", "SYSTEMROOT"}
    }
    if state_dir is not None:
        environment["HARNESS_STATE_DIR"] = str(state_dir)
        home = state_dir.parent / "isolated-home"
        home.mkdir(parents=True, exist_ok=True)
        environment["HOME"] = str(home)
    return environment


def _process(tmp_path: Path, *, on_turn_completed=None, url=BINDING.url) -> PythonHarnessProcess:  # type: ignore[no-untyped-def]
    spec = HarnessLaunchSpec(
        "jev",
        "route-chooser",
        True,
        cwd=str(Path.cwd()),
        command=(
            sys.executable,
            "-m",
            "mobe.core.edge.adapters.harness.python_worker._python_worker",
            "--kind",
            "jev",
        ),
    )
    return PythonHarnessProcess(
        bound_spec(spec),
        complete_launch=child_launch(_environment(tmp_path / "state"), url),
        on_turn_completed=on_turn_completed,
        delivery_gate=python_worker_delivery_gate,
    )


def test_python_worker_skips_a_consumed_delivery_before_writing_the_call(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    recipient = "agent:alice:mac:route-chooser"
    item = HarnessDelivery(
        "python-consumed",
        "conversation",
        "sender",
        recipient,
        '{"state":{"secret":"unique skipped python body"},"questions":{}}',
    )
    inbox = InboxService(state_dir / "inbox.sqlite3", MemoryDeliveryTransport())
    assert inbox.receive(
        InboxMessage(
            message_id=item.delivery_id,
            conversation_id=item.conversation_id,
            sender="agent:alice:mac:requester",
            recipient=recipient,
            payload=item.message.encode(),
            intent="request",
            lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1,
        ),
        now_ms=1,
    ).acknowledged
    assert inbox.ack(recipient, item.delivery_id).acknowledged
    channel = build_worker_channel(
        actor=recipient,
        session_ref="python-pending-fence",
        mobe_home=tmp_path / "home",
        state_dir=state_dir,
    )
    spec = HarnessLaunchSpec(
        "jev",
        "route-chooser",
        True,
        cwd=str(Path.cwd()),
        command=(
            sys.executable,
            "-m",
            "mobe.core.edge.adapters.harness.python_worker._python_worker",
            "--kind",
            "jev",
        ),
    )
    process = PythonHarnessProcess(
        bound_spec(spec),
        complete_launch=child_launch(_environment(state_dir)),
        worker_channel=channel,
        delivery_gate=python_worker_delivery_gate,
    )
    writer = process._write_frame  # noqa: SLF001 - pre-write admission probe
    written: list[object] = []
    process._write_frame = written.append  # type: ignore[method-assign]  # noqa: SLF001
    try:
        assert process.enqueue(item)
        assert written == []
        [result] = process.drain_results()
        assert result.status is HarnessResultStatus.INTERRUPTED
        assert result.failure_code == "already-consumed"
        assert process.in_flight == 0
    finally:
        process._write_frame = writer  # type: ignore[method-assign]  # noqa: SLF001
        process.stop()
        inbox.close()

    log_path = state_dir / "logs" / "workers" / "jev-route-chooser.jsonl"
    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    skipped = [line for line in records if line["event"] == "worker.turn.skipped"]
    assert [(line["deliveryId"], line["reason"]) for line in skipped] == [
        (item.delivery_id, "already-consumed")
    ]
    assert not any(line["event"] == "worker.turn.failed" for line in records)
    assert "unique skipped python body" not in log_path.read_text()


def test_python_worker_prompts_a_system_notice_without_an_inbox_row(
    tmp_path: Path, monkeypatch,
) -> None:
    state_dir = tmp_path / "state"
    process = _process(tmp_path)
    process.worker_channel = build_worker_channel(
        actor="agent:alice:mac:route-chooser",
        session_ref="python-notice-fence",
        mobe_home=tmp_path / "home",
        state_dir=state_dir,
    )
    monkeypatch.setattr(
        "mobe.core.domain.messaging.interface.delivery_pending",
        lambda *_args, **_kwargs: pytest.fail("notice consulted inbox projection"),
    )
    writer = process._write_frame  # noqa: SLF001 - pre-write admission probe
    written: list[bytes] = []
    process._write_frame = written.append  # type: ignore[method-assign]  # noqa: SLF001
    notice = HarnessDelivery(
        "python-notice",
        "conversation",
        "system:mobe:remote-node",
        "agent:alice:mac:route-chooser",
        '{"message":"delivery failed","systemNotice":true}',
        notice=True,
    )
    try:
        assert process.enqueue(notice)
        assert [json.loads(line) for line in written] == [
            {
                "v": 1,
                "op": "call",
                "id": notice.delivery_id,
                "payload": {"message": "delivery failed", "systemNotice": True},
            }
        ]
    finally:
        process._write_frame = writer  # type: ignore[method-assign]  # noqa: SLF001
        process.stop()


def test_python_worker_warns_once_per_projection_failure_kind(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    process = _process(tmp_path)
    process.worker_channel = build_worker_channel(
        actor="agent:alice:mac:route-chooser",
        session_ref="python-projection-warning-fence",
        mobe_home=tmp_path / "home",
        state_dir=state_dir,
    )
    writer = process._write_frame  # noqa: SLF001 - pre-write admission probe
    written: list[bytes] = []
    process._write_frame = written.append  # type: ignore[method-assign]  # noqa: SLF001
    try:
        for index in range(2):
            assert process.enqueue(
                HarnessDelivery(
                    f"python-unknown-{index}",
                    "conversation",
                    "sender",
                    "agent:alice:mac:route-chooser",
                    "{}",
                )
            )
    finally:
        process._write_frame = writer  # type: ignore[method-assign]  # noqa: SLF001
        process.stop()

    log_path = state_dir / "logs" / "workers" / "jev-route-chooser.jsonl"
    records = [json.loads(line) for line in log_path.read_text().splitlines()]
    warnings = [
        item
        for item in records
        if item["event"] == "worker.delivery_projection_unreadable"
    ]
    assert [(item["level"], item["failureKind"]) for item in warnings] == [
        ("warn", "FileNotFoundError")
    ]
    # UNKNOWN (an unreadable inbox) runs the turn: every call frame is written.
    frames = [json.loads(line) for line in written]
    assert [frame.get("id") for frame in frames if frame.get("op") == "call"] == [
        "python-unknown-0",
        "python-unknown-1",
    ]


def _string_values(value: object):
    """Yield decoded string values so redaction is checked after JSON parsing."""

    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _string_values(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _string_values(nested)


class _Input:
    """Worker input that keeps the written frames, or raises instead."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.lines: list[bytes] = []

    def write(self, line: bytes) -> None:
        if self.error is not None:
            raise self.error
        self.lines.append(line)

    def flush(self) -> None:
        pass


@pytest.fixture
def reserving(tmp_path: Path):
    """A ready process and a way to replace its input until the test ends."""

    process = _process(tmp_path)
    child = process._process  # noqa: SLF001 - admission-only control
    stdin = child.stdin

    def use(worker_input: _Input) -> _Input:
        child.stdin = worker_input
        return worker_input

    try:
        yield process, use
    finally:
        child.stdin = stdin
        process.stop()


def _call(delivery_id: str, text: str = '{"message":"next"}') -> HarnessDelivery:
    return HarnessDelivery(delivery_id, "conversation", "sender", "route-chooser", text)


def _payloads(worker_input: _Input) -> list[object]:
    return [json.loads(line)["payload"] for line in worker_input.lines]


def test_text_that_is_not_parsed_is_written_as_text(reserving, monkeypatch) -> None:
    process, use = reserving
    written = use(_Input())
    text = PARSED_PAYLOAD.decode()
    with monkeypatch.context() as patch:
        stop_parsing(patch, PARSED_PAYLOAD)
        assert process.enqueue(_call("opaque", text))
    assert _payloads(written) == [text]


@pytest.mark.parametrize("error", [RecursionError, ValueError])
def test_text_that_is_not_encoded_as_json_is_written_as_text(reserving, monkeypatch, error) -> None:
    process, use = reserving
    written = use(_Input())
    text = PARSED_PAYLOAD.decode()
    encode = json.dumps

    def refuse(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("payload") == json.loads(text):
            raise error("sample payload")
        return encode(value, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(json, "dumps", refuse)
        assert process.enqueue(_call("opaque", text))
        assert process.in_flight == 1
    assert process.enqueue(_call("next"))
    assert process.in_flight == 2
    assert _payloads(written) == [text, {"message": "next"}]


@pytest.mark.parametrize("text", ['{"state":NaN}', '{"state":1e999}'])
def test_content_that_is_not_parsed_is_passed_as_text(reserving, text) -> None:
    process, use = reserving
    written = use(_Input())
    assert process.enqueue(_call("opaque", text))
    assert process.enqueue(_call("next"))
    assert _payloads(written) == [text, {"message": "next"}]


def _settled(process: PythonHarnessProcess, count: int) -> dict[str, tuple[object, str | None]]:
    results: dict[str, tuple[object, str | None]] = {}
    deadline = time.monotonic() + 10
    while len(results) < count and time.monotonic() < deadline:
        results.update((item.delivery_id, (item.status, item.failure_code)) for item in process.drain_results())
        time.sleep(0.01)
    return results


@pytest.mark.parametrize("text", ['{"state":NaN}', '{"state":"","\\ud800":""}'])
def test_the_worker_answers_every_call_and_keeps_running(tmp_path: Path, text: str) -> None:
    process = _process(tmp_path)
    try:
        assert process.enqueue(_call("opaque", text))
        first = _settled(process, 1)
        assert process.enqueue(_call("next"))
        refused = (HarnessResultStatus.FAILED, "PROVIDER_INVALID_REQUEST")
        assert first | _settled(process, 1) == {"opaque": refused, "next": refused}
        assert process.running
        assert process.last_error is None
    finally:
        process.stop()


def test_a_frame_that_is_not_read_is_a_protocol_failure(tmp_path: Path, monkeypatch) -> None:
    process = _process(tmp_path)
    parse = json.loads

    def refuse(value, *args, **kwargs):
        if '"type":"error"' in value:
            raise RecursionError("sample frame")
        return parse(value, *args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(json, "loads", refuse)
            assert process.enqueue(_call("opaque"))
            results = _settled(process, 1)
        assert results == {"opaque": (HarnessResultStatus.FAILED, "HARNESS_TRANSIENT_FAILURE")}
        assert process.last_error == "worker protocol failure: worker output failed: RecursionError"
    finally:
        process.stop()


@pytest.mark.parametrize("error", [ValueError, RuntimeError, MemoryError])
def test_a_call_that_is_not_written_is_not_reserved(reserving, error) -> None:
    process, use = reserving
    use(_Input(error("sample input")))
    for index in range(process.max_in_flight + 1):
        with pytest.raises(error, match="sample input"):
            process.enqueue(_call(f"refused-{index}"))
        assert process.in_flight == 0
    written = use(_Input())
    assert process.enqueue(_call("refused-0"))
    assert process.in_flight == 1
    assert _payloads(written) == [{"message": "next"}]


def test_a_call_over_the_frame_limit_is_not_reserved(reserving, monkeypatch) -> None:
    process, use = reserving
    written = use(_Input())
    with monkeypatch.context() as patch:
        patch.setattr(python_worker, "_MAX_LINE_BYTES", 256)
        with pytest.raises(ValueError, match="worker frame exceeds"):
            process.enqueue(_call("large", "x" * 256))
        assert process.in_flight == 0
        assert process.enqueue(_call("next"))
    assert process.in_flight == 1
    assert _payloads(written) == [{"message": "next"}]


def test_parent_rejects_the_eleventh_reserved_call(tmp_path: Path) -> None:
    process = _process(tmp_path)
    writer = process._write_frame  # noqa: SLF001 - admission-only control
    process._write_frame = lambda _frame: None  # noqa: SLF001
    try:
        def delivery(index: int) -> HarnessDelivery:
            return HarnessDelivery(
                f"id-{index}", "conversation", "sender", "route-chooser", "{}"
            )

        assert all(process.enqueue(delivery(index)) for index in range(10))
        assert process.in_flight == 10
        assert process.enqueue(delivery(10)) is False
        assert process.in_flight == process.max_in_flight == 10
    finally:
        process._write_frame = writer  # noqa: SLF001
        process.stop()


def test_bounded_result_drain_keeps_unclaimed_worker_results(tmp_path: Path) -> None:
    observed = []
    process = _process(
        tmp_path, on_turn_completed=lambda delivery, result, *, turn_id, **timing: observed.append(delivery.delivery_id)
    )
    try:
        deadline = time.monotonic() + 2
        for index in range(2):
            assert process.enqueue(HarnessDelivery(
                f"bounded-{index}", "conversation", "sender", "route-chooser",
                json.dumps({"state": {}, "questions": {}}),
            ))
            # The worker executes calls concurrently. Establish result
            # arrival order without consuming either result before the test.
            while process._results.qsize() != index + 1:
                assert time.monotonic() < deadline
                time.sleep(0.005)
        with pytest.raises(ValueError):
            process.drain_results(-1)
        assert process.drain_results(0) == ()
        assert observed == []
        first = process.drain_results(1)
        assert [result.delivery_id for result in first] == ["bounded-0"]
        assert observed == ["bounded-0"]
        assert "bounded-1" in process._records
        assert process._results.qsize() == 1
        second = process.drain_results(1)
        assert [result.delivery_id for result in second] == ["bounded-1"]
        assert observed == ["bounded-0", "bounded-1"]
        assert process.drain_results(1) == ()
    finally:
        process.stop()


def test_parent_logs_ready_metric_and_turn_error_without_payload(tmp_path: Path) -> None:
    state = tmp_path / "state"
    process = _process(tmp_path)
    try:
        delivery = HarnessDelivery(
            "id-error", "conversation", "sender", "route-chooser",
            json.dumps(
                {
                    "state": {"secret": "not logged", "业务": "不可记录🔒"},
                    "questions": {},
                }
            ),
        )
        assert process.enqueue(delivery)
        result = ()
        for _ in range(40):
            result = process.drain_results()
            if result:
                break
            time.sleep(0.025)
        assert result and result[0].failure_code == "PROVIDER_INVALID_REQUEST"
        log_path = state / "logs" / "workers" / "jev-route-chooser.jsonl"
        # The reader thread publishes the result before it logs the turn's
        # trailing "send" script.metric (python_worker._handle_terminal puts the
        # result, then calls _log_script_send, whose duration covers the
        # handoff).  Draining the result therefore does not mean that line is
        # written yet; wait for it, bounded, instead of racing it.
        lines: list[dict[str, object]] = []
        deadline = time.monotonic() + 2.0
        while True:
            lines = [json.loads(line) for line in log_path.read_text().splitlines()]
            sends = [
                line for line in lines
                if line.get("event") == "script.metric" and line.get("segment") == "send"
            ]
            if sends or time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        events = [line["event"] for line in lines]
        assert "script.ready" in events
        assert "worker.started" in events
        assert "worker.turn.started" in events
        assert "worker.turn.failed" in events
        assert events.count("script.metric") == 3
        # Logger.log currently writes ensure_ascii=False (log/__init__.py:377),
        # so the raw-text assertion is intentional for both credential-shaped
        # ASCII and non-ASCII business content.
        rendered = log_path.read_text()
        assert "not logged" not in rendered
        assert "不可记录🔒" not in rendered
        parsed_values = [
            text
            for line in lines
            for text in _string_values(line)
        ]
        assert all("not logged" not in text for text in parsed_values)
        assert all("不可记录🔒" not in text for text in parsed_values)
    finally:
        process.stop()


def test_parent_reports_completed_turn_to_observer(tmp_path: Path) -> None:
    observed: list[tuple[HarnessDelivery, object, dict[str, object]]] = []

    def observer(delivery, result, *, turn_id, **facts):
        facts["turn_id"] = turn_id
        observed.append((delivery, result, facts))

    process = _process(tmp_path, on_turn_completed=observer)
    try:
        delivery = HarnessDelivery(
            "id-observed",
            "conversation",
            "sender",
            "route-chooser",
            json.dumps({"state": {}, "questions": {}}),
        )
        assert process.enqueue(delivery)
        deadline = time.monotonic() + 2
        while not process.drain_results():
            assert time.monotonic() < deadline
            time.sleep(0.025)
        assert len(observed) == 1
        assert observed[0][0] == delivery
        assert observed[0][2]["tool_names"] == ()
        assert observed[0][2]["turn_id"].startswith("turn:")
        assert observed[0][2]["ended_at_ms"] >= observed[0][2]["started_at_ms"]
    finally:
        process.stop()


def test_missing_worker_generation_marker_distrusts_turn_statistics(tmp_path: Path) -> None:
    log_path = tmp_path / "workers.jsonl"
    log_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-09-20T00:00:00.000Z",
                        "event": "worker.turn.started",
                        "messageId": "m1",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-09-20T00:00:01.000Z",
                        "event": "worker.turn.completed",
                        "messageId": "m1",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert read_worker_turn_stats(log_path) is None


def test_gateway_authentication_failure_is_permanent_and_redacted(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Reject(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_error(401, "synthetic-private-upstream-diagnostic")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Reject)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    process = _process(tmp_path, url=f"http://127.0.0.1:{server.server_port}")
    try:
        delivery = HarnessDelivery(
            "id-auth", "conversation", "sender", "route-chooser",
            json.dumps(
                {
                    "state": {"ticket": "redacted"},
                    "questions": {"urgent": {"type": "noul"}},
                }
            ),
        )
        assert process.enqueue(delivery)
        result = ()
        for _ in range(40):
            result = process.drain_results()
            if result:
                break
            time.sleep(0.025)
        assert result and result[0].failure_code == "PROVIDER_AUTHENTICATION_FAILED"
        assert "synthetic-private-upstream-diagnostic" not in repr(result)
        assert BINDING.key not in repr(result)
    finally:
        process.stop()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_the_jev_ready_frame_keeps_exactly_its_published_keys(tmp_path: Path) -> None:
    """An older parent (autoupdate installed new worker scripts but held the
    daemon restart) validates the exact key set: a new key there would fail
    every python-worker start until the restart."""

    process = _process(tmp_path)
    try:
        assert process.running
        frame_keys = set(process.startup or {})
    finally:
        process.stop()
    assert frame_keys == {
        "v",
        "type",
        "kind",
        "pid",
        "effectiveConfig",
        "typesafeSdkVersion",
        "scriptSha256",
        "startupHash",
        "credentialSource",
    }


def _fake_jev_ready_error(tmp_path: Path, body: str):
    from mobe.core.runtime.harness.protocol.common import HarnessStartError

    fake = tmp_path / "fake_jev.py"
    fake.write_text(body, encoding="utf-8")
    spec = HarnessLaunchSpec(
        "jev", "route-chooser", True, cwd=str(tmp_path), command=(sys.executable, str(fake))
    )
    environment = {"PATH": os.environ.get("PATH", "")}
    if "SYSTEMROOT" in os.environ:
        environment["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    with pytest.raises(HarnessStartError) as exc_info:
        PythonHarnessProcess(
            spec,
            env=environment,
            startup_timeout_seconds=5,
        delivery_gate=python_worker_delivery_gate)
    return exc_info.value


def test_a_jev_ready_frame_carrying_mobe_commit_is_refused_as_invalid_fields(
    tmp_path: Path,
) -> None:
    """The key-set check must reject the deleted commit key before the script
    hash check (a fake cannot know the real on-disk hash)."""

    error = _fake_jev_ready_error(
        tmp_path,
        "import json, os, sys\n"
        "sys.stdout.reconfigure(newline='\\n')\n"
        "print(json.dumps({'v':1,'type':'ready','kind':'jev','pid':os.getpid(),"
        "'effectiveConfig':{'concurrency':10,'mode':'pool','protocolVersion':1},"
        "'typesafeSdkVersion':'0.7.0','scriptSha256':'0'*64,'startupHash':'0'*64,"
        "'credentialSource':None,"
        "'mobeCommit':'3137ed2ad92e5bb2c4369661d660815b63ae787b'}), flush=True)\n"
        "sys.stdin.read()\n",
    )
    assert "invalid fields" in str(error)


def test_an_early_exiting_worker_reports_its_exit_code_and_stderr_tail(
    tmp_path: Path,
) -> None:
    error = _fake_jev_ready_error(
        tmp_path,
        "import sys\n"
        "print('BOOM-EXIT-3', file=sys.stderr, flush=True)\n"
        "sys.exit(3)\n",
    )
    assert error.returncode == 3
    assert "BOOM-EXIT-3" in error.stderr_tail
    assert "Recent stderr:" in str(error)


def test_the_stderr_tail_redacts_credential_shaped_text(tmp_path: Path) -> None:
    error = _fake_jev_ready_error(
        tmp_path,
        "import sys\n"
        "print('api_key=BOOM-SECRET-SENTINEL', file=sys.stderr, flush=True)\n"
        "sys.exit(1)\n",
    )
    assert "BOOM-SECRET-SENTINEL" not in str(error)
    assert "[REDACTED]" in error.stderr_tail


def test_python_harness_process_requires_delivery_gate() -> None:
    spec = HarnessLaunchSpec("jev", "route-chooser", True, cwd=str(Path.cwd()))
    with pytest.raises(TypeError, match="delivery_gate"):
        PythonHarnessProcess(spec)  # type: ignore[call-arg]


def test_a_second_stop_is_not_a_success_while_the_worker_still_runs(tmp_path: Path, monkeypatch) -> None:
    worker = _process(tmp_path)
    child = worker._process
    assert child is not None
    worker._stop_timeout_seconds = 0.2
    try:
        with monkeypatch.context() as unstoppable:
            unstoppable.setattr(worker, "_write_frame", lambda line: None)
            unstoppable.setattr(child, "terminate", lambda: None)
            unstoppable.setattr(child, "kill", lambda: None)
            for _ in range(2):
                with pytest.raises(subprocess.TimeoutExpired):
                    worker.stop()
                assert child.poll() is None
        worker.stop()
        assert child.poll() is not None
        worker.stop()
    finally:
        child.kill()
        child.wait(timeout=5)


def test_stop_ends_a_running_worker_whose_stdin_is_already_closed(tmp_path: Path) -> None:
    worker = _process(tmp_path)
    child = worker._process
    assert child is not None and child.stdin is not None
    pipe, child.stdin = child.stdin, io.BytesIO()
    child.stdin.close()
    try:
        assert child.poll() is None
        worker.stop()
        assert child.poll() is not None
    finally:
        pipe.close()
        child.kill()
        child.wait(timeout=5)
