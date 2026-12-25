"""Step 2 (#2308): CLI ``mobe message send --route``, slow/disconnect socket, and unsupported platform."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.root import app as _cli_root_app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.runtime.ports.platform_messaging import (
    OperationFailure,
    SendItemReceipt,
    SendReceipt,
    SendRequest,
    items_with_state,
)
from mobe.kernel import ipc_errors, listen_local_ipc
from tests.daemon.conversations.bypass.bypass_support import boot
from tests.support.golden.app import ADAPTER, OWNER_USER, golden_daemon as golden_daemon


def _serve_once(
    socket_path: Path,
    handler: Any,
) -> tuple[threading.Thread, list[dict[str, Any]], threading.Event]:
    received: list[dict[str, Any]] = []
    ready = threading.Event()

    def run() -> None:
        listener = listen_local_ipc(socket_path)
        listener.settimeout(30.0)
        ready.set()
        try:
            while True:
                conn, _peer = listener.accept()
                try:
                    data = bytearray()
                    while b"\n" not in data:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data.extend(chunk)
                    if not data:
                        continue
                    frame = json.loads(data.decode("utf-8"))
                    received.append(frame)
                    reply = handler(frame)
                    if reply is not None:
                        conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")
                    break
                finally:
                    conn.close()
        finally:
            listener.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5.0)
    return thread, received, ready


def _cli_env(tmp_path: Path, *, state_dir: Path | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    home = tmp_path / "home"
    state = state_dir or (tmp_path / "state")
    home.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps({"owner": "op", "nodeId": "n1"}), encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "MOBE_HOME": str(home),
        "HARNESS_STATE_DIR": str(state),
        "MOBE_NETWORK_ISOLATED": "1",
        "MOBE_SERVICE_AUTOINSTALL": "0",
    }
    if extra:
        env.update(extra)
    return env


def test_cli_without_route_keeps_typer_usage_errors_and_rejects_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *a, **k: calls.append((a, k)) or {"ok": True})

    missing_msg = CliRunner().invoke(_cli_root_app, ["message", "send", "--to", "user:alice", "--summary", "s"])
    assert missing_msg.exit_code == 2
    assert "Missing argument" in missing_msg.output

    missing_to = CliRunner().invoke(_cli_root_app, ["message", "send", "--from", "user:alice", "--summary", "s", "hi"])
    assert missing_to.exit_code == 2
    assert "--to" in missing_to.output

    adapter_without_route = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:alice", "--to", "user:bob", "--summary", "s", "--adapter", "lark", "hi", "--json"],
    )
    assert adapter_without_route.exit_code == 1
    assert json.loads(adapter_without_route.stdout)["code"] == ipc_errors.INVALID_ARGUMENT
    assert calls == []


@pytest.mark.parametrize(
    "conflict_args",
    [
        ["--to", "user:bob"],
        ["--conversation", "g.group1"],
        ["--reply-to", "msg-1"],
        ["--mention", "alpha"],
        ["--topic", "updates"],
    ],
)
def test_cli_route_rejects_conflicting_flags_and_empty_payload(
    monkeypatch: pytest.MonkeyPatch, conflict_args: list[str]
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda *a, **k: calls.append((a, k)) or {"ok": True})

    res = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:alice", "--route", "group", *conflict_args, "hi", "--json"],
    )
    assert res.exit_code == 1
    assert json.loads(res.stdout)["code"] == ipc_errors.INVALID_ARGUMENT
    assert calls == []


def test_cli_route_file_only_and_timeout_respects_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = tmp_path / "note.txt"
    img = tmp_path / "img.png"
    doc.write_text("hi", encoding="utf-8")
    img.write_bytes(b"png")
    recorded: list[tuple[str, dict[str, Any], float | None]] = []

    def fake_request(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        recorded.append((method, params, kwargs.get("timeout")))
        return {
            "ok": True,
            "adapter": "lark",
            "route": "group",
            "posts": [{"chatId": "oc_1", "nativeMessageId": "om_1"}],
            "items": [
                {"route": "group", "chatId": "oc_1", "kind": "text", "state": "confirmed", "nativeMessageId": "om_1"},
                {"route": "group", "chatId": "oc_1", "kind": "file", "index": 0, "state": "confirmed", "fileName": "note.txt", "nativeMessageId": "om_2"},
            ],
        }

    monkeypatch.setattr(_cli_support, "_daemon_request", fake_request)
    monkeypatch.delenv("MOBE_IPC_ROUNDTRIP_SECONDS", raising=False)

    res = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:alice", "--route", "group", "--adapter", "lark", "--file", str(doc), "--image", str(img), "--json"],
    )
    assert res.exit_code == 0, res.output
    assert recorded[-1][0] == "adapter.routes.send"
    assert "message" not in recorded[-1][1]
    assert [r["kind"] for r in recorded[-1][1]["resourcePaths"]] == ["file", "image"]
    assert recorded[-1][2] == 300.0

    monkeypatch.setenv("MOBE_IPC_ROUNDTRIP_SECONDS", "42")
    res_env = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:alice", "--route", "group", "hello", "--json"],
    )
    assert res_env.exit_code == 0, res_env.output
    assert recorded[-1][2] is None
    from mobe.kernel.impl.ipc.client import _default_request_timeout

    assert _default_request_timeout("adapter.routes.send") == 42.0

    monkeypatch.setenv("MOBE_IPC_ROUNDTRIP_SECONDS", "not-a-number")
    res_bad = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", "user:alice", "--route", "group", "hello", "--json"],
    )
    assert res_bad.exit_code == 0, res_bad.output
    assert recorded[-1][2] is None
    assert _default_request_timeout("adapter.routes.send") == 15.0

    spec = METHOD_REGISTRY.get("adapter.routes.send")
    assert spec is not None and spec.spec.call_timeout_seconds is None


def test_route_slow_real_cli_survives_over_15s_and_disconnect_reports_unknown_once(
    tmp_path: Path,
) -> None:
    mobe_bin = str(Path(sys.executable).with_name("mobe"))
    state_slow = tmp_path / "state-slow"
    state_slow.mkdir()
    sock_slow = state_slow / "daemon.sock"

    def slow_answer(frame: dict[str, Any]) -> dict[str, Any]:
        time.sleep(16.0)
        return {
            "version": 1,
            "id": frame["id"],
            "ok": True,
            "result": {
                "ok": True,
                "adapter": "lark",
                "route": "group",
                "posts": [{"chatId": "oc_slow", "nativeMessageId": "om_slow"}],
            },
        }

    thread, received, _ = _serve_once(sock_slow, slow_answer)
    env_slow = _cli_env(tmp_path / "slow", state_dir=state_slow)
    completed = subprocess.run(
        [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "slow-hello", "--json"],
        env=env_slow,
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    thread.join(timeout=5.0)
    assert completed.returncode == 0, completed.stderr or completed.stdout
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True and payload["posts"] == [{"chatId": "oc_slow", "nativeMessageId": "om_slow"}]
    assert len(received) == 1 and received[0]["method"] == "adapter.routes.send"

    state_drop = tmp_path / "state-drop"
    state_drop.mkdir()
    sock_drop = state_drop / "daemon.sock"
    drop_thread, drop_received, _ = _serve_once(sock_drop, lambda _frame: None)
    env_drop = _cli_env(tmp_path / "drop", state_dir=state_drop)
    dropped = subprocess.run(
        [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "drop-hello", "--json"],
        env=env_drop,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    drop_thread.join(timeout=5.0)
    assert dropped.returncode == 1
    drop_payload = json.loads(dropped.stdout)
    assert drop_payload["ok"] is False
    assert drop_payload["code"] == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert "data" not in drop_payload or drop_payload["data"] is None
    assert len(drop_received) == 1

    state_absent = tmp_path / "state-absent"
    state_absent.mkdir()
    env_absent = _cli_env(tmp_path / "absent", state_dir=state_absent, extra={"MOBE_DAEMON_AUTOSTART": "0"})
    absent = subprocess.run(
        [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "no-daemon", "--json"],
        env=env_absent,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert absent.returncode == 1
    absent_payload = json.loads(absent.stdout)
    assert absent_payload["ok"] is False
    assert absent_payload["code"] == ipc_errors.DAEMON_UNAVAILABLE
    assert "Message not dispatched" in absent_payload["error"]


@pytest.mark.parametrize(
    ("code", "daemon_msg", "items", "expected_phrases", "forbidden_phrases"),
    [
        (
            ipc_errors.USER_DELIVERY_FAILED,
            "the platform refused the post",
            [
                {"route": "group", "chatId": "oc_1", "kind": "text", "state": "confirmed", "nativeMessageId": "om_txt"},
                {"route": "group", "chatId": "oc_1", "kind": "file", "index": 0, "state": "not-sent", "reason": "provider-refused"},
                {"route": "group", "chatId": "oc_1", "kind": "image", "index": 1, "state": "unattempted"},
            ],
            [
                "Partly sent. Do not resend the whole message; send only the items marked not-sent or unattempted.",
                "confirmed  group  oc_1  text  om_txt",
                "not-sent  group  oc_1  file[0]  provider-refused",
                "unattempted  group  oc_1  image[1]",
            ],
            ["Check the chat before resending", "Nothing was sent."],
        ),
        (
            ipc_errors.USER_DELIVERY_FAILED,
            "the platform refused the post",
            [
                {"route": "group", "chatId": "oc_1", "kind": "text", "state": "not-sent", "reason": "provider-refused"},
                {"route": "group", "chatId": "oc_1", "kind": "file", "index": 0, "state": "unattempted"},
            ],
            [
                "the platform refused the post",
                "Nothing was sent.",
                "not-sent  group  oc_1  text  provider-refused",
                "unattempted  group  oc_1  file[0]",
            ],
            ["Partly sent.", "Check the chat before resending"],
        ),
        (
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            "the post may have arrived; check the chat before retrying",
            [
                {"route": "group", "chatId": "oc_1", "kind": "text", "state": "confirmed", "nativeMessageId": "om_txt"},
                {"route": "group", "chatId": "oc_1", "kind": "file", "index": 0, "state": "unknown", "reason": "outcome-unknown"},
            ],
            [
                "Partly sent. Do not resend the whole message; send only the items marked not-sent or unattempted.",
                "Check the chat before resending the items marked unknown.",
                "confirmed  group  oc_1  text  om_txt",
                "unknown  group  oc_1  file[0]  outcome-unknown",
            ],
            ["Nothing was sent."],
        ),
        (
            ipc_errors.USER_DELIVERY_FAILED,
            "the platform refused the post",
            [
                {"route": "dm", "chatId": "oc_dm", "kind": "text", "state": "confirmed", "nativeMessageId": "om_dm_t"},
                {"route": "dm", "chatId": "oc_dm", "kind": "file", "index": 0, "state": "confirmed", "nativeMessageId": "om_dm_f"},
                {"route": "group", "chatId": "oc_grp", "kind": "text", "state": "not-sent", "reason": "provider-refused"},
                {"route": "group", "chatId": "oc_grp", "kind": "file", "index": 0, "state": "unattempted"},
            ],
            [
                "Partly sent. Do not resend the whole message; send only the items marked not-sent or unattempted.",
                "confirmed  dm  oc_dm  text  om_dm_t",
                "confirmed  dm  oc_dm  file[0]  om_dm_f",
                "not-sent  group  oc_grp  text  provider-refused",
                "unattempted  group  oc_grp  file[0]",
            ],
            ["Nothing was sent."],
        ),
    ],
    ids=["text-confirmed-file-refused", "all-not-sent", "confirmed-and-unknown", "fanout-first-ok-second-failed"],
)
def test_route_partial_failure_human_and_json_cli_output(
    tmp_path: Path,
    code: str,
    daemon_msg: str,
    items: list[dict[str, Any]],
    expected_phrases: list[str],
    forbidden_phrases: list[str],
) -> None:
    mobe_bin = str(Path(sys.executable).with_name("mobe"))
    error_data = {
        "adapter": "lark",
        "route": "group",
        "partial": any(row["state"] == "confirmed" for row in items),
        "posts": [
            {"chatId": row["chatId"], "nativeMessageId": row["nativeMessageId"]}
            for row in items
            if row["kind"] == "text" and row["state"] == "confirmed"
        ],
        "items": items,
    }

    def fail_reply(frame: dict[str, Any]) -> dict[str, Any]:
        return {
            "version": 1,
            "id": frame["id"],
            "ok": False,
            "error": {"code": code, "message": daemon_msg, "data": error_data},
        }

    state_human = tmp_path / "state-human"
    state_human.mkdir()
    t_h, rec_h, _ = _serve_once(state_human / "daemon.sock", fail_reply)
    human = subprocess.run(
        [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "hello"],
        env=_cli_env(tmp_path / "cli-human", state_dir=state_human),
        capture_output=True, text=True, timeout=20.0, check=False,
    )
    t_h.join(timeout=5.0)
    assert human.returncode == 1
    assert len(rec_h) == 1
    combined = human.stdout + human.stderr
    for phrase in expected_phrases:
        assert combined.count(phrase) == 1, (phrase, combined)
    for phrase in forbidden_phrases:
        assert phrase not in combined, (phrase, combined)

    state_json = tmp_path / "state-json"
    state_json.mkdir()
    t_j, rec_j, _ = _serve_once(state_json / "daemon.sock", fail_reply)
    as_json = subprocess.run(
        [mobe_bin, "message", "send", "--from", "user:op", "--route", "group", "hello", "--json"],
        env=_cli_env(tmp_path / "cli-json", state_dir=state_json),
        capture_output=True, text=True, timeout=20.0, check=False,
    )
    t_j.join(timeout=5.0)
    assert as_json.returncode == 1
    assert len(rec_j) == 1
    lines = [line for line in as_json.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["ok"] is False
    assert payload["code"] == code
    assert payload["data"] == error_data


def test_route_unsupported_stub_platform_penetrates_to_cli_with_zero_outbound(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    gateway = booted.daemon.gateway
    work = Path(os.path.realpath(booted.daemon.root)) / "work"
    work.mkdir(exist_ok=True)
    doc = work / "report.txt"
    doc.write_text("payload", encoding="utf-8")

    class _NoFilePlatform:
        def send(self, request: SendRequest) -> SendReceipt | OperationFailure:
            if getattr(request, "attachments", ()):
                return OperationFailure(
                    "not-sent",
                    ValueError("files not supported"),
                    items=items_with_state(
                        request.attachments,
                        "not-sent",
                        include_text=request.has_text,
                        reason="platform does not support file attachments",
                    ),
                    kind="unsupported",
                    operation="send",
                    reason="platform does not support file attachments",
                    retryable=False,
                )
            return SendReceipt(
                "om-text-only",
                items=(SendItemReceipt("text", None, "confirmed", native_message_id="om-text-only"),),
            )

    monkeypatch.setattr(app, "_platform_messaging", lambda _gateway: _NoFilePlatform())

    def dispatch_to_app(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        try:
            return app.handle(method, params, _trusted_message_origin="ipc")
        except Exception as error:
            code = getattr(error, "code", None)
            if isinstance(code, str):
                raise _cli_support.CliError(code, str(error), getattr(error, "data", None)) from error
            raise

    monkeypatch.setattr(_cli_support, "_daemon_request", dispatch_to_app)

    res = CliRunner().invoke(
        _cli_root_app,
        [
            "message", "send",
            "--from", OWNER_USER,
            "--route", "group",
            "--file", str(doc),
            "--json",
            "try file",
        ],
    )

    assert res.exit_code == 1
    body = json.loads(res.stdout)
    assert body["ok"] is False
    assert body["code"] == "ADAPTER_OPERATION_FAILED"
    assert body["data"] == {
        "operation": "send",
        "kind": "unsupported",
        "reason": "platform does not support file attachments",
        "retryable": False,
        "adapter": ADAPTER,
        "route": "group",
        "partial": False,
        "posts": [],
        "items": [
            {
                "route": "group",
                "chatId": "oc_group_chat",
                "kind": "text",
                "state": "not-sent",
                "reason": "platform does not support file attachments",
            },
            {
                "route": "group",
                "chatId": "oc_group_chat",
                "kind": "file",
                "index": 0,
                "state": "not-sent",
                "fileName": "report.txt",
                "reason": "platform does not support file attachments",
            },
        ],
    }
    assert gateway.calls == [] and gateway.files == [] and gateway.images == []


def test_route_fanout_first_chat_confirmed_second_unsupported_preserves_partial_and_warns_cli(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.support.identity.cell_push import edit_gateway

    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app
    edit_gateway(
        app,
        routes=[
            {"name": "dm", "type": "direct", "nativeId": "oc_dm_chat"},
            {"name": "group", "type": "direct", "nativeId": "oc_group_chat"},
            {"name": "both", "type": "fanout", "members": ["dm", "group"]},
        ],
    )

    class _SecondChatUnsupportedPlatform:
        def send(self, request: SendRequest) -> SendReceipt | OperationFailure:
            if request.target.native_id == "oc_dm_chat":
                return SendReceipt(
                    "om_dm_ok",
                    items=(SendItemReceipt("text", None, "confirmed", native_message_id="om_dm_ok"),),
                )
            return OperationFailure(
                "not-sent",
                ValueError("second chat unsupported"),
                items=(
                    SendItemReceipt(
                        "text", None, "not-sent", reason="second chat does not support this operation"
                    ),
                ),
                kind="unsupported",
                operation="send",
                reason="second chat does not support this operation",
                retryable=False,
            )

    monkeypatch.setattr(app, "_platform_messaging", lambda _gw: _SecondChatUnsupportedPlatform())

    def dispatch_to_app(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        try:
            return app.handle(method, params, _trusted_message_origin="ipc")
        except Exception as error:
            code = getattr(error, "code", None)
            if isinstance(code, str):
                raise _cli_support.CliError(code, str(error), getattr(error, "data", None)) from error
            raise

    monkeypatch.setattr(_cli_support, "_daemon_request", dispatch_to_app)

    as_json = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", OWNER_USER, "--route", "both", "--json", "fanout hello"],
    )
    assert as_json.exit_code == 1
    body = json.loads(as_json.stdout)
    assert body["ok"] is False
    assert body["code"] == ipc_errors.ADAPTER_OPERATION_FAILED
    assert body["data"] == {
        "operation": "send",
        "kind": "unsupported",
        "reason": "second chat does not support this operation",
        "retryable": False,
        "adapter": ADAPTER,
        "route": "both",
        "partial": True,
        "posts": [{"chatId": "oc_dm_chat", "nativeMessageId": "om_dm_ok"}],
        "items": [
            {"route": "dm", "chatId": "oc_dm_chat", "kind": "text", "state": "confirmed", "nativeMessageId": "om_dm_ok"},
            {
                "route": "group", "chatId": "oc_group_chat", "kind": "text", "state": "not-sent",
                "reason": "second chat does not support this operation",
            },
        ],
    }

    human = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", OWNER_USER, "--route", "both", "fanout hello"],
    )
    assert human.exit_code == 1
    assert "Partly sent. Do not resend the whole message; send only the items marked not-sent or unattempted." in human.output
    assert "confirmed  dm  oc_dm_chat  text  om_dm_ok" in human.output
    assert "not-sent  group  oc_group_chat  text  second chat does not support this operation" in human.output


def test_route_unsupported_with_confirmed_item_and_no_native_id_still_warns_partial(
    golden_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    booted = boot(golden_daemon, monkeypatch)
    app = booted.daemon.app

    class _ConfirmedWithoutTopIdPlatform:
        def send(self, request: SendRequest) -> SendReceipt | OperationFailure:
            del request
            return OperationFailure(
                "not-sent",
                ValueError("file unsupported"),
                items=(
                    SendItemReceipt("text", None, "confirmed", native_message_id="om_txt_only"),
                    SendItemReceipt("file", 0, "not-sent", reason="file unsupported"),
                ),
                kind="unsupported",
                operation="send",
                reason="file unsupported",
                retryable=False,
                native_message_id=None,
            )

    monkeypatch.setattr(app, "_platform_messaging", lambda _gw: _ConfirmedWithoutTopIdPlatform())

    def dispatch_to_app(method: str, params: dict[str, Any], **_kwargs: Any) -> Any:
        try:
            return app.handle(method, params, _trusted_message_origin="ipc")
        except Exception as error:
            code = getattr(error, "code", None)
            if isinstance(code, str):
                raise _cli_support.CliError(code, str(error), getattr(error, "data", None)) from error
            raise

    monkeypatch.setattr(_cli_support, "_daemon_request", dispatch_to_app)

    as_json = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", OWNER_USER, "--route", "group", "--json", "hello"],
    )
    assert as_json.exit_code == 1
    body = json.loads(as_json.stdout)
    assert body["code"] == ipc_errors.ADAPTER_OPERATION_FAILED
    assert body["data"]["partial"] is True
    assert body["data"]["posts"] == []
    assert [row["state"] for row in body["data"]["items"]] == ["confirmed", "not-sent"]

    human = CliRunner().invoke(
        _cli_root_app,
        ["message", "send", "--from", OWNER_USER, "--route", "group", "hello"],
    )
    assert human.exit_code == 1
    assert "Partly sent. Do not resend the whole message; send only the items marked not-sent or unattempted." in human.output
    assert "confirmed  group  oc_group_chat  text  om_txt_only" in human.output
    assert "not-sent  group  oc_group_chat  file[0]  file unsupported" in human.output
