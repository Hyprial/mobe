import os
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest

from mobe.kernel import listen_local_ipc
from tests.integration.e2e.e2e004.test_e2e004_outbound_daemon_owner import load_runner


def test_failure_preserves_gateway_evidence_with_live_daemon_state(
    tmp_path, monkeypatch, capsys
):
    runner = load_runner()
    monkeypatch.setenv("MOBE_E2E_ROOT", str(tmp_path))
    evidence = {
        "evidence.ndjson": '{"kind":"gateway.ready"}\n',
        "gateway-1.stdout": "first gateway output\n",
        "gateway-1.stderr": "first gateway error\n",
        "gateway-2.stdout": "second gateway output\n",
        "gateway-2.stderr": "second gateway error\n",
    }
    listener = None
    failure = runner.ContractFailure("original failure")
    try:
        with pytest.raises(runner.ContractFailure) as caught:
            with runner._FailurePreservingTempDir(
                prefix="a16-", dir=runner._flow.short_temp_root()
            ) as temporary:
                root = Path(temporary)
                for name, text in evidence.items():
                    (root / name).write_text(text)
                secrets = root / "outbound-daemon" / "home" / "secrets"
                secrets.mkdir(parents=True)
                (secrets / "credential.json").write_text("injected credential fixture")
                if os.name != "nt":
                    (secrets / "linked-credential.json").symlink_to(tmp_path / "missing-credential")
                listener = listen_local_ipc(root / "outbound-daemon" / "daemon.sock")
                raise failure
    finally:
        if listener is not None:
            listener.close()

    assert caught.value is failure
    assert not root.exists()
    assert "failure-state preserve failed" not in capsys.readouterr().err
    preserved = tmp_path / "artifacts" / "E2E-004"
    assert {file.name: file.read_text() for file in preserved.iterdir()} == evidence


@pytest.mark.skipif(os.name == "nt", reason="Windows may disallow symlink creation")
def test_preservation_does_not_follow_symlinks_named_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = load_runner()
    monkeypatch.setenv("MOBE_E2E_ROOT", str(tmp_path))
    fixture = tmp_path / "fixture"
    fixture.write_text("private fixture")
    with pytest.raises(runner.ContractFailure):
        with runner._FailurePreservingTempDir(dir=tmp_path) as temporary:
            root = Path(temporary)
            (root / "evidence.ndjson").write_text('{"kind":"gateway.ready"}\n')
            (root / "gateway-1.stderr").symlink_to(fixture)
            raise runner.ContractFailure("fixture failure")

    preserved = tmp_path / "artifacts" / "E2E-004"
    assert sorted(file.name for file in preserved.iterdir()) == ["evidence.ndjson"]


@pytest.mark.parametrize("stop_error", ["timeout", "cli-error", "incomplete"])
def test_outbound_stop_failure_reports_a16_and_never_starts_a17(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stop_error: str,
) -> None:
    runner = load_runner()
    flow = runner._flow
    stop_budget = sys.modules["_daemon_runner"].stop_harness_timeout()
    stop_timeouts = []
    prepared = []
    reply_text = ""
    chat_id = "test-group"
    monkeypatch.setenv("MOBE_E2E_ROOT", str(tmp_path))
    monkeypatch.setattr(runner, "LARK_CLI", Path(sys.executable))
    monkeypatch.setattr(runner, "load_approved_target", lambda **_: runner.ApprovedTarget(
        runner.APP_ID, "fixture", chat_id, "group", None, None,
    ))
    monkeypatch.setattr(runner, "verify_user_identity", lambda: {"verified": True, "user.tokenStatus": "valid"})
    monkeypatch.setattr(runner, "resolve_bot_dm_chat_id", lambda: "test-dm")
    monkeypatch.setattr(flow, "clear_onit_reactions", lambda *_: None)
    monkeypatch.setattr(flow.LarkSdkGateway, "from_credentials", lambda *_: None)
    monkeypatch.setattr(runner, "stop_gateway", lambda *_: None)
    monkeypatch.setattr(runner, "start_gateway", lambda *args: (args[2].touch(), StringIO(), StringIO()))
    monkeypatch.setattr(runner, "user_send", lambda *_, **__: "request")
    monkeypatch.setattr(runner, "user_reply", lambda *_, **__: "followup")
    monkeypatch.setattr(runner, "user_send_content", lambda *_: "post")
    monkeypatch.setattr(runner, "user_send_attachment", lambda *_: "attachment")
    monkeypatch.setattr(runner, "expected_image_text", lambda _: "image")
    monkeypatch.setattr(runner, "expected_file_text", lambda _: "file")
    monkeypatch.setattr(runner, "wait_for_onit", lambda _: [{"action_time": 1}])
    monkeypatch.setattr(runner, "wait_for_no_onit", lambda _: None)
    monkeypatch.setattr(runner, "write_command", lambda *_, **__: "command")
    monkeypatch.setattr(runner, "assert_provider_failure", lambda *_: {
        "status": "rejected", "accepted": [], "rejected": ["delivery"], "reaction_retained": True, "clear_calls": 0,
    })
    monkeypatch.setattr(runner, "nontext_roundtrip", lambda **_: {
        "harness": "harness", "agent_text_digest": "digest", "text_length": 1, "reply_native": "reply",
    })

    def issue_delivery(_root, _request, text, tag):
        nonlocal reply_text
        if tag.startswith("initial_"):
            reply_text = text
        return "command", "delivery"

    def wait_for_evidence(_path, kind, *_args, **_kwargs):
        records = {
            "gateway.ready": {},
            "sdk.event": {"chat_label": runner.native_id_label(chat_id), "chat_type": "group",
                          "message_type": "text", "event_id": "event", "reply_to": "reply"},
            "harness.request.accepted": {"target_actor_id": runner.ACTOR.actor_id, "harness_message_id": "harness"},
            "adapter.inbound": {"status": "forwarded"},
            "adapter.delivery": {"status": "accepted", "native_message_id": "reply"},
            "harness.delivery.accepted": {},
            "adapter.replay": {"status": "duplicate"},
        }
        return {"ts": "fixture", "ts_ms": 1, **records[kind]}

    def get_message(message_id):
        if message_id == "native-file":
            return {"msg_type": "file", "content": {"file_key": "file-key"}}
        return {"reply_to": "request", "content": (
            f"Agent: {runner.ACTOR.display_name}\nReplied-At: fixture\nReply-To: request\n{reply_text}"
        )}

    def prepare(root, *, cleanup, **kwargs):
        prepared.append(kwargs.get("renewal_lark_cli"))
        if prepared != [None]:
            pytest.fail("A17 attempted to start after the A16 stop failed")
        (root / "outbound-workspace").mkdir()
        (root / "state" / "daemon.sock").touch()
        environment = {"HARNESS_STATE_DIR": str(root / "state"), "MOBE_WORKER_ACTOR": "agent",
                       "E2E_OUTBOUND_USER_TARGET": "user"}
        cleanup.callback(runner._transports_outbound._try_stop_outbound_daemon,
                         Path(sys.executable), environment, _ports=runner._transports_outbound_ports())
        return Path(sys.executable), environment, {"version": "fixture"}

    def mobe_cli(_executable, _environment, *args, timeout=None):
        if args[:2] == ("daemon", "stop"):
            stop_timeouts.append(timeout)
            if stop_error == "timeout":
                raise subprocess.TimeoutExpired(args, stop_budget)
            if stop_error == "cli-error":
                raise runner.ContractFailure("fixture stop refusal")
            return {"ok": True, "teardownCompleted": False}
        attachment = Path(args[args.index("--file") + 1])
        return {"deliveries": [{"resourceDeliveries": [{
            "kind": "file", "fileName": attachment.name, "mediaType": "text/plain",
            "sizeBytes": attachment.stat().st_size, "nativeMessageId": "native-file", "fileKey": "file-key",
        }]}]}

    def download(*args, cwd):
        (cwd / args[args.index("--output") + 1]).write_bytes((cwd / runner.ATTACHMENT_FILE_NAME).read_bytes())

    monkeypatch.setattr(runner, "issue_delivery", issue_delivery)
    monkeypatch.setattr(runner, "wait_for_evidence", wait_for_evidence)
    monkeypatch.setattr(runner, "get_message", get_message)
    monkeypatch.setattr(runner, "prepare_outbound_daemon", prepare)
    monkeypatch.setattr(runner, "mobe_cli", mobe_cli)
    monkeypatch.setattr(runner, "lark_cli", download)
    monkeypatch.setattr(flow, "run_route_send_steps", lambda **_: [])

    assert runner.run_contract() == 1
    output = capsys.readouterr()
    reason = {
        "timeout": "outbound daemon stop timed out",
        "cli-error": "outbound daemon stop failed",
        "incomplete": "outbound daemon teardown was not confirmed",
    }[stop_error]
    assert f"ASSERT FAIL E2E-004.A16-outbound-file-route-roundtrip {reason}" in output.out
    assert "ASSERT PASS E2E-004.A16-outbound-file-route-roundtrip " not in output.out
    assert "RESULT FAIL E2E-004 feishu-roundtrip verified=12/17 " in output.out
    assert "ASSERT BLOCKED E2E-004.A17-renewal-notice-switch-off prior assertion failed" in output.err
    assert "CLEANUP WARN E2E-004 outbound-daemon" in output.err
    assert "Traceback" not in output.out + output.err
    assert prepared == [None]
    assert stop_timeouts == [stop_budget, stop_budget]
