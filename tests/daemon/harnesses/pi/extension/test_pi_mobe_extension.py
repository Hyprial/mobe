"""Behavioural tests for the pi mobe extension itself.

The extension is TypeScript and runs inside pi's extension runtime, so pytest
cannot import it directly.  Instead these tests:

* stand up a fake daemon on a temporary local IPC endpoint speaking the real
  version-1 newline-delimited JSON IPC (the same wire the MCP proxy speaks),
* load the shipped ``pi_mobe.ts`` under plain ``node`` (>= 23 strips
  types natively) with a stubbed ``ExtensionAPI`` that captures the registered
  tools, and
* invoke the registered tools exactly the way the pi runtime would, asserting
  the daemon saw the worker's canonical actor + session ref and the tool
  mapped the daemon result faithfully.

Skipped when node or a pi installation (for its bundled typebox) is absent.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from queue import Queue

import pytest

from mobe.core.edge.adapters.harness.pi import PI_TERMINAL_EXTENSION
from mobe.core.edge.api.mcp import StatelessDaemonProxy, create_mcp_server
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import link_directory
from tests.daemon.harnesses.pi.extension._pi_test_support import RecordingDaemon, node_environment, sdk_root

PI_DAEMON_IPC = PI_TERMINAL_EXTENSION.with_name("pi_daemon_ipc.ts")
PI_LOCAL_IPC = PI_TERMINAL_EXTENSION.with_name("pi_local_ipc.ts")
BATCH_TEXT = "[Harness Network inbox batch cursor=pi-bridge]\n<<delimiter-like text>> 来源 BODY-SENTINEL"
BODY_SENTINEL = "BODY-SENTINEL"

NODE = shutil.which("node")
PI_ROOT = sdk_root(required=False)
TYPEBOX = PI_ROOT / "node_modules" / "typebox" if PI_ROOT else None

if os.environ.get("MOBE_REQUIRE_PI_SDK") and (NODE is None or TYPEBOX is None or not TYPEBOX.is_dir()):
    # CI installs the pinned SDK; without it every test here skipped in every
    # run, so a missing one there is a broken guard, not a skip.
    raise RuntimeError("MOBE_REQUIRE_PI_SDK is set but node or the pi SDK is missing")

pytestmark = pytest.mark.skipif(
    NODE is None or TYPEBOX is None or not TYPEBOX.is_dir(),
    reason="node and a pi installation (bundled typebox) are required",
)


def _respond(frame: dict[str, object]) -> dict[str, object]:
    request_id = frame.get("id")
    method = frame.get("method")
    params = frame.get("params") or {}
    result: dict[str, object]
    if method == "identity.whoami":
        result = {
            "ok": True,
            "actor": params.get("actor"),
            "sessionRef": params.get("sessionRef"),
            "nodeId": "node-1",
            "sessionRegistered": True,
        }
    elif method == "message.send":
        result = {"ok": True, "deliveries": [{"to": params.get("to")}]}
    elif method == "message.pending.batch":
        result = {
            "ok": True,
            "schemaVersion": 1,
            "format": "inbox-batch-v1",
            "cursor": "cursor-pi-bridge",
            "daemonEpoch": "epoch-1",
            "actor": params.get("actor"),
            "itemCount": 1,
            "totalBodyBytes": 7,
            "inlineLimitBytes": 16384,
            "items": [{"messageId": "m-1", "deliveryId": "m-1"}],
            "delivery": {
                "mode": "inline",
                "text": BATCH_TEXT,
                "spillPath": None,
                "spillBytes": None,
                "spillSha256": None,
            },
        }
    elif method == "progress.list":
        result = {"ok": True, "events": []}
    elif method in {"workflow.complete", "workflow.fail"}:
        result = {"ok": True}
    elif method in {"message.ack", "message.reply"}:
        result = {"ok": True, "messageId": params.get("messageId")}
    elif method == "message.read_body":
        result = {
            "ok": True,
            "messageId": params.get("messageId"),
            "body": "hello body",
            "bodyBytes": 10,
        }
    elif method == "targets":
        result = {"targets": []}
    elif method == "conversations.history":
        result = {"ok": True, "conversationId": params.get("conversationId"), "entries": []}
    else:
        return {
            "version": 1,
            "id": request_id,
            "error": {"code": "METHOD_NOT_FOUND", "message": str(method)},
        }
    return {"version": 1, "id": request_id, "result": result}


DRIVER = """
import factory from "./pi_mobe.ts";

const tools = {};
const handlers = [];
const pi = {
  registerTool(def) { tools[def.name] = def; },
  on(event) { handlers.push(event); },
};
factory(pi);

async function writeResult(toolName, args) {
  const tool = tools[toolName];
  const result = tool
    ? await tool.execute("call-1", args)
    : { missing: toolName, have: Object.keys(tools), described: tools, handlers };
  process.stdout.write(JSON.stringify(result) + "\\n");
}

const [toolName, argsJson] = process.argv.slice(2);
if (toolName === "--stream") {
  let pending = "";
  for await (const chunk of process.stdin) {
    pending += chunk.toString();
    let newline;
    while ((newline = pending.indexOf("\\n")) !== -1) {
      const [name, args] = JSON.parse(pending.slice(0, newline));
      pending = pending.slice(newline + 1);
      await writeResult(name, args);
    }
  }
} else {
  await writeResult(toolName, JSON.parse(argsJson));
}
"""


@pytest.fixture()
def rig(tmp_path: Path):
    assert NODE is not None and TYPEBOX is not None
    (tmp_path / "node_modules").mkdir()
    link_directory(TYPEBOX, tmp_path / "node_modules" / "typebox")
    for source in (PI_TERMINAL_EXTENSION, PI_DAEMON_IPC, PI_LOCAL_IPC):
        shutil.copy(source, tmp_path / source.name)
    (tmp_path / "driver.ts").write_text(DRIVER, encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="mobe-pi-ext-") as state_dir:
        endpoint = Path(state_dir) / "daemon.sock"
        daemon = RecordingDaemon(endpoint, _respond)

        @contextmanager
        def restart():
            daemon.close()
            replacement = RecordingDaemon(endpoint, _respond)
            try:
                yield replacement
            finally:
                replacement.close()

        def environment(env=None):
            return node_environment(tmp_path, {
                "MOBE_WORKER_ACTOR": "agent:allen:node-1:pi-worker",
                "MOBE_WORKER_SESSION_REF": "sess-pi-1",
                "MOBE_HOME": str(tmp_path),
                "HARNESS_STATE_DIR": state_dir,
                "HARNESS_SOCKET_PATH": str(endpoint),
                "MOBE_NETWORK_ISOLATED": "1",
                **(env or {}),
            })

        def invoke(
            tool: str, args: dict[str, object], *, env: dict[str, str] | None = None
        ) -> dict[str, object]:
            completed = subprocess.run(
                [NODE, "driver.ts", tool, json.dumps(args)],
                cwd=tmp_path,
                env=environment(env),
                capture_output=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            assert completed.returncode == 0, completed.stderr
            return json.loads(completed.stdout.strip())

        @contextmanager
        def stream():
            with (tmp_path / "driver.stderr").open("w+") as errors, subprocess.Popen(
                [NODE, "driver.ts", "--stream"], cwd=tmp_path, env=environment(), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=errors, encoding="utf-8",
            ) as driver:
                assert driver.stdin is not None and driver.stdout is not None
                outgoing, incoming = driver.stdin, driver.stdout

                def exchange(tool, args):
                    line: Queue[str] = Queue(maxsize=1)
                    reader = threading.Thread(target=lambda: line.put_nowait(incoming.readline()), daemon=True)
                    reader.start()
                    outgoing.write(json.dumps([tool, args]) + "\n")
                    outgoing.flush()
                    answer = line.get(timeout=30)
                    if not answer:
                        errors.seek(0)
                        pytest.fail(errors.read())
                    return json.loads(answer)

                try:
                    yield exchange
                    outgoing.close()
                    assert driver.wait(timeout=10) == 0
                finally:
                    if driver.poll() is None:
                        driver.kill()
                        driver.wait(timeout=10)

        invoke.stream = stream
        invoke.restart_daemon = restart
        try:
            invoke.endpoint = endpoint
            yield daemon, invoke
        finally:
            daemon.close()


def _result_text(result: dict[str, object]) -> str:
    content = result["content"]
    assert isinstance(content, list)
    return str(content[0]["text"])  # type: ignore[index]


@pytest.mark.parametrize("env", [
    {},
    {"MOBE_PI_TERMINAL": "1"},
    {"MOBE_WORKER_ACTOR": "", "MOBE_WORKER_SESSION_REF": ""},
])
def test_extension_registers_the_harness_toolset_without_side_effects(rig, env):
    daemon, invoke = rig
    probe = invoke("__missing__", {}, env=env)
    assert set(probe["have"]) == set(MOBE_MESSAGE_TOOLS)
    assert not probe["handlers"]
    assert not daemon.frames


@pytest.mark.parametrize("tool", ["workflow_complete", "workflow_fail"])
def test_workflow_tools_are_described_like_the_mcp_tools(rig, tool) -> None:
    _, invoke = rig
    pi_tool = invoke("__missing__", {})["described"][tool]
    server = create_mcp_server(
        StatelessDaemonProxy(None), actor="agent:a", session_ref="s", workflow_tools=True  # type: ignore[arg-type]
    )
    mcp_tool = server._tool_manager.get_tool(tool)
    assert pi_tool["description"] == mcp_tool.description
    assert set(pi_tool["parameters"]["properties"]) == set(mcp_tool.parameters["properties"])
    assert set(pi_tool["parameters"]["required"]) == set(mcp_tool.parameters["required"])


@pytest.mark.parametrize(("tool", "method", "extra"), [
    ("workflow_complete", "workflow.complete", {}),
    ("workflow_complete", "workflow.complete", {"outputText": "", "expansion": "nodes: []"}),
    ("workflow_fail", "workflow.fail", {"outputText": "why"}),
])
def test_workflow_tools_settle_a_node_as_this_worker(rig, tool, method, extra) -> None:
    daemon, invoke = rig
    args = {"graphId": "wf-1", "nodeId": "plan", "requestId": "req-1", "reasonRef": "spec@abc", **extra}
    result = invoke(tool, args, env={"MOBE_PI_TERMINAL": "1"})
    assert "isError" not in result
    (frame,) = daemon.frames
    assert (frame["method"], frame["params"]) == (
        method, {**args, "actor": "agent:allen:node-1:pi-worker", "sessionRef": "sess-pi-1"},
    )
    assert frame["id"]


def test_an_expansion_over_the_byte_limit_stays_local(rig) -> None:
    daemon, invoke = rig
    result = invoke("workflow_complete", {
        "graphId": "wf-1", "nodeId": "plan", "requestId": "req-1", "reasonRef": "r", "expansion": "x" * 65_535 + "字",
    })
    assert result["isError"] is True
    assert _result_text(result) == "PAC_EXPANSION_INVALID: expansion exceeds 65536 UTF-8 bytes"
    assert daemon.frames == []


@pytest.mark.parametrize("args", [
    {"label": "done", "messageId": "one", "message": "next step"},
    {"label": "ask", "messageId": "one", "message": "check"},
    {"label": "user", "messageId": "one", "message": "check"},
    {"label": "ask", "messageId": "", "message": "check"},
    {"label": "ask", "messageId": "one", "message": " "},
])
def test_retired_route_cannot_stage_a_choice_or_send_a_request(rig, args):
    daemon, invoke = rig
    result = invoke("harness_route", args)
    assert result["missing"] == "harness_route"
    assert not daemon.frames


def test_session_ref_file_binds_current_tools(rig, tmp_path):
    daemon, invoke = rig
    binding = tmp_path / "session-ref"
    binding.write_text("late-session\n", encoding="utf-8")
    binding.chmod(0o666)
    result = invoke("harness_whoami", {}, env={
        "MOBE_WORKER_SESSION_REF": "", "MOBE_WORKER_SESSION_REF_FILE": str(binding),
    })
    expected = {"actor": "agent:allen:node-1:pi-worker", "sessionRef": "late-session"}
    assert "isError" not in result
    assert {key: result["details"][key] for key in expected} == expected
    (frame,) = daemon.frames
    assert frame["method"] == "identity.whoami"
    assert frame["params"] == expected


def test_tools_refuse_linked_session_ref_without_ipc(rig, tmp_path):
    daemon, invoke = rig
    binding = tmp_path / "real-ref"
    binding.write_text("late-session\n", encoding="utf-8")
    linked = tmp_path / "linked-ref"
    try:
        linked.symlink_to(binding)
    except OSError as error:
        if sys.platform == "win32" and getattr(error, "winerror", None) == 1314:
            pytest.skip("creating a Windows symbolic link requires SeCreateSymbolicLinkPrivilege")
        raise
    result = invoke("harness_whoami", {}, env={
        "MOBE_WORKER_SESSION_REF": "", "MOBE_WORKER_SESSION_REF_FILE": str(linked),
    })
    assert result["isError"] is True
    assert "not launched as a managed mobe worker" in _result_text(result)
    assert daemon.frames == []


def test_tools_refuse_conflicting_session_ref_without_ipc(rig, tmp_path):
    daemon, invoke = rig
    binding = tmp_path / "real-ref"
    binding.write_text("late-session\n", encoding="utf-8")
    result = invoke("harness_whoami", {}, env={
        "MOBE_WORKER_SESSION_REF": "direct-session", "MOBE_WORKER_SESSION_REF_FILE": str(binding),
    })
    assert result["isError"] is True
    assert "not launched as a managed mobe worker" in _result_text(result)
    assert daemon.frames == []


def test_whoami_reports_the_worker_canonical_actor(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke("harness_whoami", {})

    assert "isError" not in result
    payload = json.loads(_result_text(result))
    assert payload["actor"] == "agent:allen:node-1:pi-worker"
    assert payload["sessionRegistered"] is True
    (frame,) = daemon.frames
    assert frame["version"] == 1
    assert frame["method"] == "identity.whoami"
    params = frame["params"]
    assert params["actor"] == "agent:allen:node-1:pi-worker"
    assert params["sessionRef"] == "sess-pi-1"


def test_send_wraps_one_target_and_carries_a_mutation_id(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke(
        "harness_send", {"to": "hq-adjutant", "summary": "done", "message": "done"}
    )

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "message.send"
    # A fresh request id doubles as the daemon's idempotency key.
    assert isinstance(frame["id"], str) and frame["id"]
    params = frame["params"]
    # The tool contract is one explicit target; the daemon wire is an array.
    assert params["to"] == ["hq-adjutant"]
    assert params["summary"] == "done"
    assert params["message"] == "done"


def test_send_accepts_an_array_target_and_carries_summary(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke(
        "harness_send",
        {
            "to": ["agent:a", "agent:b"],
            "summary": "fan-out summary",
            "message": "hello",
        },
    )

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "message.send"
    assert frame["params"]["to"] == ["agent:a", "agent:b"]
    assert frame["params"]["summary"] == "fan-out summary"


def test_read_body_reads_one_body_as_a_mutation(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke("harness_read_body", {"messageId": "m-1"})

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "message.read_body"
    assert frame["params"]["messageId"] == "m-1"
    assert isinstance(frame["id"], str) and frame["id"]
    assert json.loads(_result_text(result))["body"] == "hello body"


def test_read_returns_daemon_batch_without_rendering(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke("harness_read", {})

    (frame,) = daemon.frames
    assert frame["method"] == "message.pending.batch"
    assert frame["params"] == {"actor": "agent:allen:node-1:pi-worker", "sessionRef": "sess-pi-1"}
    expected = _respond(frame)["result"]
    assert BODY_SENTINEL in BATCH_TEXT
    assert result["details"] == json.loads(_result_text(result)) == expected


def test_batch_uses_the_daemon_sender_rendering_only(rig, monkeypatch):
    daemon, invoke = rig
    origin = {
        "via": "adapter:lark:fixture",
        "sender": {"kind": "user", "platformId": "ou_fixture", "displayName": "Fixture Guest"},
    }
    batch_text = "origin: sender=Fixture Guest (via adapter:lark:fixture, account ou_fixture)\n" + BATCH_TEXT

    def respond(frame):
        answer = _respond(frame)
        if frame["method"] == "message.pending.batch":
            answer["result"]["items"][0]["origin"] = origin
            answer["result"]["delivery"]["text"] = batch_text
        return answer

    monkeypatch.setattr(daemon, "_respond", respond)
    result = invoke("harness_read", {})
    (frame,) = daemon.frames
    assert frame["method"] == "message.pending.batch"
    assert result["details"] == json.loads(_result_text(result)) == respond(frame)["result"]


def test_read_with_a_conversation_reads_one_history_page(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    group = "g.groupexampleaaaaaaaaaaaaaa"
    result = invoke(
        "harness_read", {"conversationId": group, "mode": "older", "cursor": "c-1", "limit": 2}
    )
    paged_alone = invoke("harness_read", {"limit": 2})

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "conversations.history"
    params = frame["params"]
    assert (params["conversationId"], params["mode"], params["cursor"], params["limit"]) == (
        group, "older", "c-1", 2,
    )
    assert params["sessionRef"] == "sess-pi-1"
    assert paged_alone.get("isError") is True


def test_progress_lists_events_without_fetching_terminal_messages(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke("harness_progress", {"deliveryId": "d-1", "sinceSeq": 2})

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "progress.list"
    assert frame["params"]["deliveryId"] == "d-1"
    assert frame["params"]["sinceSeq"] == 2
    assert "fetched" not in frame["params"]


def test_reply_and_ack_are_mutations(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    reply = invoke(
        "harness_reply", {"messageId": "m-1", "summary": "ack'd", "message": "ack'd"}
    )
    ack = invoke("harness_ack", {"messageId": "m-1"})

    assert "isError" not in reply
    assert "isError" not in ack
    assert [frame["method"] for frame in daemon.frames] == [
        "message.reply",
        "message.ack",
    ]
    assert daemon.frames[0]["params"]["summary"] == "ack'd"
    assert all(frame["id"] for frame in daemon.frames)


def test_targets_rejects_an_invalid_kind_without_calling_the_daemon(
    rig,  # type: ignore[no-untyped-def]
) -> None:
    daemon, invoke = rig
    result = invoke("harness_targets", {"kind": "bogus"})

    assert result.get("isError") is True
    assert "must be agent or user" in _result_text(result)
    assert "channel_route" not in _result_text(result)
    assert daemon.frames == []


def test_targets_refuses_the_retired_channel_route_kind_without_calling_the_daemon(
    rig,  # type: ignore[no-untyped-def]
) -> None:
    daemon, invoke = rig
    result = invoke("harness_targets", {"kind": "channel_route"})

    assert result.get("isError") is True
    assert "must be agent or user" in _result_text(result)
    assert daemon.frames == []


def test_unmanaged_session_fails_closed(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    env = {"MOBE_WORKER_ACTOR": "", "MOBE_WORKER_SESSION_REF": ""}
    result = invoke("harness_whoami", {}, env=env)

    assert result.get("isError") is True
    assert "not launched as a managed mobe worker" in _result_text(result)
    assert daemon.frames == []


def test_daemon_down_is_a_clean_tool_error_then_an_explicit_call_reconnects(rig):
    daemon, invoke = rig
    published_endpoint = invoke.endpoint.read_bytes() if sys.platform == "win32" else None
    assert daemon.frames == []
    daemon.close()
    invoke.endpoint.unlink(missing_ok=True)
    with invoke.stream() as exchange:
        send = {"to": "hq-adjutant", "summary": "hi", "message": "hi"}
        message = "DAEMON_UNAVAILABLE: Harness daemon is not reachable"
        result = exchange("harness_send", send)
        assert result.get("isError") is True
        assert _result_text(result) == message
        assert result["details"]["error"] == message
        if published_endpoint is not None:
            invoke.endpoint.write_bytes(published_endpoint)
            try:
                disconnected = exchange("harness_send", send)
                assert disconnected == result
                invoke.endpoint.write_text("private-endpoint-sentinel", encoding="utf-8")
                malformed = exchange("harness_send", send)
                assert malformed.get("isError") is True
                assert _result_text(malformed) == "IPC_INVALID_ENDPOINT: invalid local daemon IPC endpoint"
                assert malformed["details"]["error"] == _result_text(malformed)
            finally:
                invoke.endpoint.unlink(missing_ok=True)
        assert daemon.frames == []
        with invoke.restart_daemon() as replacement:
            assert replacement.frames == []
            recovered = exchange("harness_whoami", {})
            assert recovered["details"]["sessionRegistered"] is True
            assert [frame["method"] for frame in replacement.frames] == ["identity.whoami"]


@pytest.mark.parametrize("code", ["STALE_SESSION", "SESSION_SUPERSEDED", "DAEMON_BUSY"])
def test_rejected_tool_calls_preserve_the_daemon_error_without_retry_or_settlement(rig, monkeypatch, code):
    daemon, invoke = rig
    monkeypatch.setattr(daemon, "_respond", lambda frame: {
        "version": 1, "id": frame["id"], "error": {"code": code, "message": "refused"},
    })
    result = invoke("harness_ack", {"messageId": "m-1"})
    assert result["isError"] is True
    assert result["details"]["code"] == code
    assert [frame["method"] for frame in daemon.frames] == ["message.ack"]


@pytest.mark.parametrize(
    "target",
    [
        "user:allen",
        "user:someone-else",
        "agent:op:node-1:bob",
        "route:test-bot:allen-dm",
    ],
)
def test_send_keeps_the_daemon_verdict_for_every_target_kind(
    rig, monkeypatch, target
) -> None:
    daemon, invoke = rig
    receipt = {
        "ok": True,
        "messageId": "harness-send-1",
        "deliveries": [{
            "target": target, "accepted": True, "queued": False,
            "nativeMessageId": "om_synthetic_receipt",
        }],
    }
    monkeypatch.setattr(daemon, "_respond", lambda frame: {
        "version": 1, "id": frame["id"], "result": receipt,
    })

    result = invoke(
        "harness_send", {"to": target, "summary": "receipt probe", "message": "receipt probe"}
    )

    assert not result.get("isError", False)
    assert result["details"] == receipt
    assert json.loads(_result_text(result)) == receipt
    assert len(daemon.frames) == 1
    assert daemon.frames[0]["params"]["to"] == [target]
    # The tool never mints a link or self-authorizes on the caller's behalf.
    assert [frame["method"] for frame in daemon.frames] == ["message.send"]


def test_a_queued_send_is_a_successful_single_call_result(rig, monkeypatch) -> None:
    daemon, invoke = rig
    payload = {
        "ok": True,
        "queued": True,
        "reason": "target-not-visible",
        "deliveries": [{
            "target": "agent:op:node-1:bob", "accepted": True,
            "queued": True, "reason": "target-not-visible",
        }],
    }
    monkeypatch.setattr(daemon, "_respond", lambda frame: {
        "version": 1, "id": frame["id"], "result": payload,
    })

    result = invoke(
        "harness_send",
        {"to": "agent:op:node-1:bob", "summary": "s", "message": "hello"},
    )

    assert not result.get("isError", False)
    assert result["details"] == payload
    assert len(daemon.frames) == 1  # A hold never triggers a resend or a poll.


def test_unknown_send_preserves_admitted_custody_receipt(rig, monkeypatch) -> None:
    daemon, invoke = rig
    data = {
        "commandAdmission": "accepted",
        "outcomeKnown": False,
        "messageId": "unknown-message-1",
        "submissionCorrelationId": "inbox:submit:controlled",
        "idempotencyKey": "unknown-send-key",
    }
    monkeypatch.setattr(daemon, "_respond", lambda frame: {
        "version": 1, "id": frame["id"],
        "error": {
            "code": "SUBMIT_OUTCOME_UNKNOWN",
            "message": "submitted inbox command has no confirmed outcome",
            "data": data,
        },
    })

    result = invoke(
        "harness_send", {"to": "user:allen", "summary": "unknown probe", "message": "unknown probe"}
    )

    assert result.get("isError") is True
    assert result["details"]["code"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert result["details"]["data"] == data
    # The model-visible text must retain the custody identity, not only details.
    assert "inbox:submit:controlled" in _result_text(result)
    assert "unknown-message-1" in _result_text(result)
    assert len(daemon.frames) == 1  # No automatic second send after uncertainty.


@pytest.mark.parametrize("tool,params,receipt", [
    (
        "harness_send",
        {"to": "route:test-bot:allen-dm", "summary": "probe", "message": "probe"},
        {"ok": False, "deliveries": [{
            "accepted": False, "queued": True, "code": "TARGET_UNRESOLVED",
        }]},
    ),
    (
        "harness_reply",
        {"messageId": "original-1", "summary": "reply probe", "message": "reply probe"},
        {
            "ok": False, "code": "REPLY_SETTLEMENT_PENDING",
            "messageId": "original-1", "replyMessageId": "stable-reply-1",
            "replied": False, "acknowledged": False, "queued": True,
            "retryable": True,
        },
    ),
])
def test_negative_application_receipt_is_a_tool_error(
    rig, monkeypatch, tool, params, receipt,
) -> None:
    daemon, invoke = rig
    monkeypatch.setattr(daemon, "_respond", lambda frame: {
        "version": 1, "id": frame["id"], "result": receipt,
    })

    result = invoke(tool, params)

    assert result.get("isError") is True
    assert result["details"] == receipt
    assert json.loads(_result_text(result)) == receipt
    assert len(daemon.frames) == 1


def test_reply_forwards_mentions_and_no_mention(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    result = invoke(
        "harness_reply",
        {
            "messageId": "m-group-1",
            "summary": "s",
            "message": "done",
            "mentions": ["a.alphaaaaaaaaaaaaaaaaaaaa"],
            "noMention": True,
        },
    )

    assert "isError" not in result
    (frame,) = daemon.frames
    assert frame["method"] == "message.reply"
    assert frame["params"]["mentions"] == ["a.alphaaaaaaaaaaaaaaaaaaaa"]
    assert frame["params"]["noMention"] is True


def test_body_and_reply_calls_are_owned_by_the_explicit_tools():
    text = PI_TERMINAL_EXTENSION.read_text(encoding="utf-8")
    for needle in ("finalAssistantText", "failOutstanding", "settleMessage", "CODE_REPLY_UNAVAILABLE", "record.message"):
        assert needle not in text, needle
    for tool, method in (("harness_reply", "message.reply"), ("harness_read_body", "message.read_body")):
        assert text.count(f'"{method}"') == 1
        registration = re.search(rf'name: "{tool}"[\s\S]*?(?=\n  pi.registerTool|\Z)', text)
        assert registration is not None and f'invoke("{method}"' in registration[0]


def test_no_prompt_promises_an_automatic_reply() -> None:
    source = Path(__file__).parents[5] / "src" / "mobe"
    offenders = [
        str(path)
        for path in source.rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".ts", ".mjs", ".md", ".txt", ".json"}
        and any(
            phrase in path.read_text(encoding="utf-8", errors="ignore")
            for phrase in ("sends your final reply back", "your final reply is sent back")
        )
    ]
    assert offenders == []
