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
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi import PI_HARNESS_ATTACH_EXTENSION
from mobe.core.edge.api.mcp import StatelessDaemonProxy, create_mcp_server
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import link_directory
from tests.daemon.harnesses.pi.extension._pi_test_support import RecordingDaemon, node_environment, sdk_root

PI_MOBE_EXTENSION = PI_HARNESS_ATTACH_EXTENSION.with_name("pi_mobe.ts")
PI_DAEMON_IPC = PI_MOBE_EXTENSION.with_name("pi_daemon_ipc.ts")
PI_LOCAL_IPC = PI_MOBE_EXTENSION.with_name("pi_local_ipc.ts")
BATCH_TEXT = "[Harness Network inbox batch cursor=pi-bridge]\nBYTE-EXACT-秘密"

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
    elif method == "message.pending.list":
        result = {
            "ok": True,
            "messages": [
                {
                    "messageId": "m-1",
                    "deliveryId": "m-1",
                    "conversationId": "c-1",
                    "from": "hq-adjutant",
                    "intent": "request",
                    "message": "status?",
                }
            ],
        }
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
const pi = { registerTool(def) { tools[def.name] = def; } };
factory(pi, process.env.TEST_PI_ATTACHED ? { result() {}, rejection() {} } : undefined);

const [toolName, argsJson] = process.argv.slice(2);
const tool = tools[toolName];
if (!tool) {
  process.stdout.write(JSON.stringify({ missing: toolName, have: Object.keys(tools), described: tools }) + "\\n");
  process.exit(0);
}
const result = await tool.execute("call-1", JSON.parse(argsJson));
process.stdout.write(JSON.stringify(result) + "\\n");
"""


@pytest.fixture()
def rig(tmp_path: Path):
    assert NODE is not None and TYPEBOX is not None
    (tmp_path / "node_modules").mkdir()
    link_directory(TYPEBOX, tmp_path / "node_modules" / "typebox")
    for source in (PI_MOBE_EXTENSION, PI_DAEMON_IPC, PI_LOCAL_IPC):
        shutil.copy(source, tmp_path / source.name)
    (tmp_path / "driver.ts").write_text(DRIVER, encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="mobe-pi-ext-") as state_dir:
        endpoint = Path(state_dir) / "daemon.sock"
        daemon = RecordingDaemon(endpoint, _respond)

        def invoke(
            tool: str, args: dict[str, object], *, env: dict[str, str] | None = None
        ) -> dict[str, object]:
            environment = node_environment(tmp_path, {
                "MOBE_WORKER_ACTOR": "agent:allen:node-1:pi-worker",
                "MOBE_WORKER_SESSION_REF": "sess-pi-1",
                "MOBE_HOME": str(tmp_path),
                "HARNESS_STATE_DIR": state_dir,
                "HARNESS_SOCKET_PATH": str(endpoint),
                "MOBE_NETWORK_ISOLATED": "1",
                **(env or {}),
            })
            completed = subprocess.run(
                [NODE, "driver.ts", tool, json.dumps(args)],
                cwd=tmp_path,
                env=environment,
                capture_output=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            assert completed.returncode == 0, completed.stderr
            return json.loads(completed.stdout.strip())

        try:
            yield daemon, invoke
        finally:
            daemon.close()


def _result_text(result: dict[str, object]) -> str:
    content = result["content"]
    assert isinstance(content, list)
    return str(content[0]["text"])  # type: ignore[index]


def test_extension_registers_the_harness_toolset(rig) -> None:  # type: ignore[no-untyped-def]
    _, invoke = rig
    probe = invoke("__missing__", {})
    assert set(probe["have"]) == {*MOBE_MESSAGE_TOOLS, "harness_route"}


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


@pytest.mark.parametrize("env", [
    {"TEST_PI_ATTACHED": "1"},
    {"MOBE_PI_TERMINAL": "1"},
    {"MOBE_WORKER_ACTOR": "", "MOBE_WORKER_SESSION_REF": ""},
])
def test_route_is_absent_outside_managed_headless_pi(rig, env):
    daemon, invoke = rig
    probe = invoke("__missing__", {}, env=env)
    assert set(probe["have"]) == set(MOBE_MESSAGE_TOOLS)
    assert not daemon.frames


@pytest.mark.parametrize("label", ["done", "ask"])
def test_route_returns_a_typed_choice_without_sending_or_acknowledging(rig, label):
    daemon, invoke = rig
    args = {"label": label, "messageId": "one", "message": "next step"}
    result = invoke("harness_route", args)
    assert result["details"]["route"] == args
    assert "isError" not in result
    assert not daemon.frames


@pytest.mark.parametrize("change", [
    {"label": "user"}, {"messageId": ""}, {"message": " "},
])
def test_invalid_route_stays_local(rig, change):
    daemon, invoke = rig
    args = {"label": "ask", "messageId": "one", "message": "check"}
    result = invoke("harness_route", {**args, **change})
    assert result["isError"] is True
    assert not daemon.frames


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

    payload = json.loads(_result_text(result))
    assert payload["delivery"]["text"] == BATCH_TEXT
    assert payload["items"][0]["messageId"] == "m-1"
    assert daemon.frames[0]["method"] == "message.pending.batch"
    assert "fetched" not in daemon.frames[0]["params"]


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


def test_daemon_down_is_a_clean_tool_error(rig) -> None:  # type: ignore[no-untyped-def]
    daemon, invoke = rig
    daemon.close()
    result = invoke("harness_send", {"to": "hq-adjutant", "summary": "hi", "message": "hi"})

    assert result.get("isError") is True
    assert "DAEMON_UNAVAILABLE" in _result_text(result)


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
