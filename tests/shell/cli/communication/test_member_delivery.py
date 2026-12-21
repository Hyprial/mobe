"""Operator inbox inspection and explicit authorization are not carrier acknowledgements."""

import json
import os
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.runtime._owned_applications import owned_applications as owned_applications
from tests.shell.cli.communication.test_cli_query import READER, _app, _cli_root_app, _cli_support

METHOD = "message.member_delivery.retry"
PARAMS = {"recipient": READER, "member": "primary", "deliveryId": "m-1",
          "expectedAttempt": 1, "acceptPossibleDuplicate": True}


def _row(seq, state="unknown"):
    return {"actor": READER, "member": "primary", "deliveryId": f"m-{seq}",
            "state": state, "attempt": 1, "seq": seq, "launchId": "private",
            "messageIds": [f"m-{seq}"], "turnId": "private"}


def test_operator_reads_scoped_page_then_retries_only_on_explicit_confirmation(tmp_path, monkeypatch):
    app = _app(tmp_path)
    app._ipc_peer.pid = os.getppid()
    read = Mock(side_effect=lambda actor, *, after, limit: [_row(i) for i in range(after + 1, 52)][:limit])
    write = Mock(side_effect=[{"authorized": True, "reason": "authorized"},
                              {"authorized": False, "reason": "not_unknown"}])
    monkeypatch.setattr(app._inbox, "member_deliveries", read, raising=False)
    monkeypatch.setattr(app._inbox, "retry_member_delivery", write, raising=False)
    monkeypatch.setattr(_cli_support, "_daemon_request", lambda method, params, **kw:
                        app.handle(method, params, _trusted_message_origin="ipc"))
    runner = CliRunner()
    first = runner.invoke(_cli_root_app, ["message", "inbox", READER, "--json"])
    assert first.exit_code == 0, first.output
    inbox = json.loads(first.stdout)
    assert inbox["entries"] == []
    assert inbox["memberDeliveries"][0] == {"member": "primary", "deliveryId": "m-1",
                                           "attempt": 1, "state": "unknown"}
    assert len(inbox["memberDeliveries"]) == 50 and inbox["nextDeliveryAfter"] == 50
    second = runner.invoke(_cli_root_app, ["message", "inbox", READER, "--delivery-after", "50", "--json"])
    assert second.exit_code == 0, second.output
    last = json.loads(second.stdout)
    assert [r["deliveryId"] for r in last["memberDeliveries"]] == ["m-51"]
    assert "nextDeliveryAfter" not in last
    read.assert_called_with(READER, after=50, limit=51)
    args = ["message", "retry-member-delivery", READER, "primary", "m-1", "--expected-attempt", "1", "--json"]
    assert runner.invoke(_cli_root_app, args).exit_code != 0
    write.assert_not_called()
    authorized = runner.invoke(_cli_root_app, [*args, "--accept-possible-duplicate"])
    assert authorized.exit_code == 0, authorized.output
    assert json.loads(authorized.stdout) == {"ok": True, "authorized": True}
    write.assert_called_once_with(READER, "primary", "m-1", 1)
    with pytest.raises(DaemonRequestError) as repeated:
        app.handle(METHOD, PARAMS, _trusted_message_origin="ipc")
    assert repeated.value.data == {"reason": "not_unknown"}


@pytest.mark.parametrize("origin", ["worker", None, "local-gui", "mobile"])
def test_another_origin_cannot_inspect_or_authorize(tmp_path, monkeypatch, origin):
    app = _app(tmp_path)
    app._ipc_peer.pid = os.getppid()
    read, write = Mock(return_value=[_row(1)]), Mock()
    monkeypatch.setattr(app._inbox, "member_deliveries", read, raising=False)
    monkeypatch.setattr(app._inbox, "retry_member_delivery", write, raising=False)
    inbox = app.handle("message.query", {"view": "inbox", "from": READER}, _trusted_message_origin=origin)
    assert "memberDeliveries" not in inbox
    with pytest.raises(DaemonRequestError) as denied:
        app.handle(METHOD, PARAMS, _trusted_message_origin=origin)
    assert denied.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("peer", ["missing", "member", "daemon-child"])
def test_every_local_process_inspects_and_authorizes(tmp_path, monkeypatch, peer):
    app = _app(tmp_path)
    app._ipc_peer.pid = None if peer == "missing" else (os.getpid() if peer == "daemon-child" else os.getppid())
    app._member_terminal_connector = Mock(owns_peer=Mock(return_value=peer == "member"))
    write = Mock(return_value={"authorized": True, "reason": "authorized"})
    monkeypatch.setattr(app._inbox, "member_deliveries", Mock(return_value=[_row(1)]), raising=False)
    monkeypatch.setattr(app._inbox, "retry_member_delivery", write, raising=False)
    inbox = app.handle("message.query", {"view": "inbox", "from": READER}, _trusted_message_origin="ipc")
    assert [row["deliveryId"] for row in inbox["memberDeliveries"]] == ["m-1"]
    assert app.handle(METHOD, PARAMS, _trusted_message_origin="ipc") == {"ok": True, "authorized": True}
    write.assert_called_once_with(READER, "primary", "m-1", 1)


def test_agent_session_cli_reads_member_deliveries_and_retries(tmp_path, monkeypatch):
    app = _app(tmp_path)
    app._ipc_peer.pid = os.getppid()
    write = Mock(return_value={"authorized": True, "reason": "authorized"})
    monkeypatch.setattr(app._inbox, "member_deliveries", Mock(return_value=[_row(1)]), raising=False)
    monkeypatch.setattr(app._inbox, "retry_member_delivery", write, raising=False)
    monkeypatch.setenv("MOBE_WORKER_ACTOR", READER)
    monkeypatch.setenv("MOBE_WORKER_SESSION_REF", "worker-session")
    sent = []

    def request(method, params, **_kwargs):
        sent.append((method, params))
        return app.handle(method, params, _trusted_message_origin="ipc")

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    runner = CliRunner()
    result = runner.invoke(_cli_root_app, ["message", "inbox", READER, "--json"])
    assert result.exit_code == 0, result.output
    assert sent[-1][1]["sessionRef"] == "worker-session"
    assert [row["deliveryId"] for row in json.loads(result.stdout)["memberDeliveries"]] == ["m-1"]
    result = runner.invoke(_cli_root_app, ["message", "retry-member-delivery", READER, "primary", "m-1",
                                          "--expected-attempt", "1", "--accept-possible-duplicate", "--json"])
    assert result.exit_code == 0, result.output
    write.assert_called_once_with(READER, "primary", "m-1", 1)


def test_authority_read_and_retry_use_original_scoped_record(tmp_path):
    from tests.daemon.harnesses.interactive.member_channel.inbox_support import open_member_inbox
    from tests.shell.cli.communication.test_cli_query import _message

    app = _app(tmp_path)
    app._ipc_peer.pid = os.getppid()
    app._inbox.close()
    app._inbox = open_member_inbox(tmp_path)
    other = "agent:op:node-1:other"
    for key, actor in (("m-1", READER), ("private-other", other)):
        app._inbox.receive(_message(key, recipient=actor, sender="user:op", text="payload"))
        result = app._inbox.reserve_member_delivery(actor, "primary", "private-launch", key, (key,))
        assert result == {"reserved": True, "attempt": 1}
    def read():
        return app.handle("message.query", {"from": READER, "view": "inbox"}, _trusted_message_origin="ipc")["memberDeliveries"]
    def retry(params):
        return app.handle(METHOD, params, _trusted_message_origin="ipc")
    assert read() == [{"deliveryId": "m-1", "member": "primary", "attempt": 1, "state": "unknown"}]
    for changes in ({"recipient": other}, {"member": "secondary"}, {"deliveryId": "private-other"}):
        with pytest.raises(DaemonRequestError) as refused:
            retry({**PARAMS, **changes})
        assert refused.value.data == {"reason": "not_found"}
    assert retry(PARAMS) == {"ok": True, "authorized": True}
    assert read()[0]["state"] == "retry_authorized"
    assert app._inbox.reserve_member_delivery(READER, "primary", "replacement", "m-1", ("m-1",), expected_attempt=1)["attempt"] == 2
    with pytest.raises(DaemonRequestError) as stale:
        retry(PARAMS)
    assert stale.value.data == {"reason": "attempt_mismatch"}
    assert read()[0]["state"] == "unknown" and read()[0]["attempt"] == 2


def test_retry_exposure_and_local_scope(tmp_path, monkeypatch):
    app = _app(tmp_path)
    app._ipc_peer.pid = os.getppid()
    write = Mock()
    monkeypatch.setattr(app._inbox, "retry_member_delivery", write, raising=False)
    spec = METHOD_REGISTRY.get(METHOD).spec
    assert spec.audience == ("local-operator",) and not spec.http_exposed and spec.retry == "never"
    for changes in ({"acceptPossibleDuplicate": False}, {"expectedAttempt": 0},
                    {"expectedAttempt": True}, {"recipient": "agent:op:remote:reader"},
                    {"recipient": "agent:other:node-1:reader"}, {"origin": "ipc"}):
        with pytest.raises(DaemonRequestError) as refused:
            app.handle(METHOD, {**PARAMS, **changes}, _trusted_message_origin="ipc")
        assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    write.assert_not_called()
