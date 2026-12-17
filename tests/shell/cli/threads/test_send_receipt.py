"""Only a missing receipt for the write calls for a history check."""

import json

import pytest

from mobe.cli.commands.common import support
from mobe.kernel import RequestPortError, ipc_errors
from tests.shell.cli.groups.support import GROUP_ID
from tests.shell.cli.threads.support import BOB, C_ONE, OPERATOR, invoke, record


def _send(conversation, *args):
    target = [] if conversation == GROUP_ID else ["--to", BOB]
    if conversation is not None:
        target += ["--conversation", conversation]
    return invoke("send", "--from", OPERATOR, *target, "--summary", "private-note", *args, "private-body")


def _failure(error):
    def fail(_params):
        raise error

    return fail


@pytest.mark.parametrize("conversation", [None, C_ONE, GROUP_ID])
@pytest.mark.parametrize("error_type", [
    ipc_errors.IpcTimeoutError, ipc_errors.DaemonUnavailableError, ipc_errors.DaemonDisconnectedError,
])
def test_missing_write_receipt_is_not_a_safe_resend(monkeypatch, conversation, error_type):
    data = {"operationId": "first"}
    error = error_type("retry now", data)
    calls = record(monkeypatch, {"message.send": _failure(error)})
    result = _send(conversation, "--json")
    assert result.exit_code == 1
    assert [name for name, _ in calls] == ["message.send"]
    reply = json.loads(result.stdout)
    text = reply["error"]
    assert reply == {"ok": False, "code": error.code, "data": data, "error": text}
    assert "unconfirmed" in text and "do not resend" in text
    assert "retry" not in text and "private-" not in text and BOB not in text
    assert "mobe message history --conversation " + (conversation or "CONVERSATION_ID") in text
    assert ("mobe message conversation list" in text) == (conversation is None)
    if conversation == GROUP_ID:
        assert "message status" not in text and "membership" in text
        assert f"mobe message group show {GROUP_ID}" in text
    else:
        assert "mobe message status --from SENDER --message-id MESSAGE_ID" in text
        assert "group show" not in text


def test_uncertain_human_output_omits_raw_input_and_does_not_instruct_retry(monkeypatch):
    calls = record(monkeypatch, {"message.send": _failure(ipc_errors.IpcTimeoutError("timeout"))})
    result = _send("unsafe-arg $(echo private-body)")
    assert result.exit_code == 1
    assert [name for name, _ in calls] == ["message.send"]
    assert "unconfirmed" in result.output and "do not resend" in result.output
    assert "message conversation list" in result.output and "private-" not in result.output


@pytest.mark.parametrize("code", ["INVALID_JSON", "INVALID_RESPONSE", "INVALID_ARGUMENT", "UNSUPPORTED_TARGET"])
def test_explicit_refusal_does_not_gain_recovery_advice(monkeypatch, code):
    error = support.CliError(code, "refused", {"field": "to"})
    calls = record(monkeypatch, {"message.send": _failure(error)})
    result = _send(C_ONE, "--json")
    assert result.exit_code == 1
    assert [name for name, _ in calls] == ["message.send"]
    assert json.loads(result.stdout) == {"ok": False, "code": code, "error": "refused", "data": error.data}


def test_member_lookup_failure_is_before_the_write(monkeypatch):
    error = ipc_errors.IpcTimeoutError("member lookup expired")
    calls = record(monkeypatch, {"conversations.get": _failure(error)})
    result = _send(GROUP_ID, "--mention", "worker", "--json")
    assert result.exit_code == 1
    assert [name for name, _ in calls] == ["conversations.get"]
    assert json.loads(result.stdout)["error"] == str(error)


def test_connect_failure_is_known_before_send(monkeypatch):
    detail = "isolated/daemon.sock: [Errno 2] No such file or directory"
    error = ipc_errors.DaemonUnavailableError(detail, before_send=True)
    calls = record(monkeypatch, {"message.send": _failure(error)})
    result = _send(GROUP_ID, "--json")
    assert result.exit_code == 1
    assert len(calls) == 1
    reply = json.loads(result.stdout)
    assert reply["code"] == error.code and "not dispatched" in reply["error"]
    assert detail in reply["error"]
    assert "unconfirmed" not in reply["error"] and "history" not in reply["error"]


def test_unreadable_response_survives_cli_translation(monkeypatch):
    calls = []

    def request(method, params, **_kwargs):
        calls.append(method)
        raise RequestPortError("INVALID_JSON", "parser detail", response_missing=True) from ValueError()

    monkeypatch.setattr(support, "daemon_request", request)
    monkeypatch.setattr(support, "ensure_listening", lambda *args: None)
    monkeypatch.setattr(support, "worker_session_binding", lambda: None)
    result = _send(GROUP_ID, "--json")
    assert result.exit_code == 1 and calls == ["message.send"]
    reply = json.loads(result.stdout)
    assert reply["code"] == "INVALID_JSON" and "unconfirmed" in reply["error"]
    assert "parser detail" not in reply["error"]


def test_submitted_outcome_unknown_preserves_operation_data(monkeypatch):
    error = support.CliError("SUBMIT_OUTCOME_UNKNOWN", "unknown", {"operationId": "once"})
    calls = record(monkeypatch, {"message.send": _failure(error)})
    result = _send(None, "--json")
    assert result.exit_code == 1 and len(calls) == 1
    body = json.loads(result.stdout)
    assert "do not resend" in body["error"] and body["data"] == error.data
    assert body["code"] == error.code


def test_transport_error_does_not_invent_an_envelope_code(monkeypatch):
    calls = record(monkeypatch, {"message.send": _failure(OSError("private-note"))})
    result = _send(C_ONE, "--json")
    assert result.exit_code == 1 and len(calls) == 1
    body = json.loads(result.stdout)
    assert set(body) == {"ok", "error"} and not body["ok"]
    assert "unconfirmed" in body["error"] and "private-note" not in body["error"]


def test_definite_restoring_refusal_is_unchanged(monkeypatch):
    error = ipc_errors.DaemonRestoringError("not ready")
    calls = record(monkeypatch, {"message.send": _failure(error)})
    result = _send(C_ONE, "--json")
    assert result.exit_code == 1 and len(calls) == 1
    assert json.loads(result.stdout) == {"ok": False, "code": error.code, "error": str(error)}
