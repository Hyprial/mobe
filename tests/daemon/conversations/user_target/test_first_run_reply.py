"""UA2: the first-run attempt confirms an Agent's reply that is delivered to the owner.

In-process mirror of
``tests/integration/request_http/onboarding/test_first_run_reply_http.py``:
the real ``FirstRunAttemptService`` with the daemon's own send and reply
authorities (``first_run.selection``) over the golden application, which
holds the owner's user agent and runs the conversation recorder.  Agent
selection and the login epoch are fixed fakes; the HTTP surface and the
identity registry are not under test here.

Before UA2 a reply to ``user:<owner>`` had no local recipient: it waited in
the outbox (``queued`` true) and the owner had no pending row.  Now it is
delivered to this node's ``user:<owner>`` actor (``queued`` false), pending
until the recorder records it and acknowledges it.  Confirmation reads the
retained durable row, so it holds both before and after that ack.

R2 reviewed this pin deliberately, I7a keeps it: ``replyPathUnavailable`` on
the owner's send means "no agent cell here names a chat" (a reply reaches
GUI and CLI only), no longer "the squire profile or its open id is
incomplete".  The golden node binds no adapter, so the pinned ``True``
stands; with the user agent cell naming a chat the flag is absent.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.onboarding.first_run.port import FirstRunAttemptPort
from mobe.core.app.application.onboarding.errors import OnboardingGatewayError
from mobe.core.edge.api.request_catalog.onboarding.state import CallContext, Surface
from mobe.core.app.application.onboarding.first_run.selection import (
    bound_request_sender,
    reply_reader,
    send_binding_reader,
)
from mobe.core.app.application.onboarding.first_run.service import (
    AgentSelection,
    FirstRunAttemptService,
    FirstRunAuthorityError,
)
from mobe.core.app.onboarding.first_run import (
    FIRST_RUN_REPLY_UNVERIFIED,
    FirstRunStore,
    FirstRunVerificationError,
)
from mobe.core.app.onboarding.first_run_attempt import (
    FirstRunAttemptStore,
    FirstRunCredentialBinding,
)
from mobe.core.domain.messaging.inbox import (
    DeliveryLifecycle,
    InboxMessage,
    InboxReadProjection,
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.identity import OnboardingSubject
from mobe.kernel import reply_message_id
from tests.daemon.acceptance.acceptance_support import session
from tests.daemon.conversations.bypass.bypass_support import settle
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, boot_with_bound_owner, boot_with_user_agent
from tests.support.golden.app import ADAPTER, ALPHA, OWNER_UID, OWNER_USER, golden_daemon as golden_daemon
from tests.support.identity.cell_push import bind_user_agent

SUBJECT = OnboardingSubject(
    issuer="https://issuer.example.test",
    user_id=OWNER_UID,
    device_uid="12345678123442348234123456789abc",
)
SELECTION = AgentSelection(
    agent_uri=ALPHA,
    agent_created_at_ms=1_760_000_000_000,
    provider="deepseek",
    model="deepseek-flash",
    harness="pi",
    config_revision=None,
    credential=FirstRunCredentialBinding(
        kind="key", grant_id="p3-probe", entry_id="p3-probe",
        entity_token="entity-1", revision=1, route_required=False,
    ),
)


def _service(inbox, root: Path) -> FirstRunAttemptService:
    onboarding = root / "onboarding"
    return FirstRunAttemptService(
        home=root,
        onboarding_root=onboarding,
        attempts=FirstRunAttemptStore(onboarding),
        receipts=FirstRunStore(onboarding),
        login_epoch=lambda _home: 1,
        select_agent=lambda uri: SELECTION if uri == ALPHA else None,
        send_binding=send_binding_reader(inbox),
        original_sender=lambda attempt: bound_request_sender(inbox, attempt),
        reply_for=reply_reader(inbox),
    )


def _pending(app, recipient) -> list[str]:
    listed = app.handle("message.pending.list", {"from": recipient})["messages"]
    return [str(item["messageId"]) for item in listed]


@pytest.mark.parametrize("recipient", [OWNER_USER, BOUND_TARGET])
def test_first_run_confirms_the_reply_delivered_to_the_owner(
    golden_daemon, monkeypatch, tmp_path, recipient
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=recipient == OWNER_USER)
    app = booted.app
    service = _service(app._inbox, tmp_path)
    attempt = service.begin(SUBJECT, operation_key="p3-http-probe-0123456789", agent_uri=ALPHA)
    assert attempt.state == "pending"

    sent = app.handle("message.send", {
        "from": recipient, "to": [ALPHA],
        "message": "P3 controlled request", "summary": "P3 controlled request",
        "idempotencyKey": attempt.send_key, "conversationId": "p3-probe-conversation",
    })
    attempt = service.bind(
        SUBJECT, trusted_sender=recipient, attempt_id=attempt.attempt_id,
        expected_revision=attempt.revision, operation_key=attempt.operation_key,
        conversation_id=sent["conversationId"], request_message_id=sent["messageId"],
    )

    def confirm(sender=recipient):
        return service.confirm(
            SUBJECT, trusted_sender=sender, attempt_id=attempt.attempt_id,
            expected_attempt_revision=attempt.revision, expected_receipt_revision=0,
            operation_key=attempt.operation_key,
        )

    with pytest.raises(FirstRunVerificationError) as premature:
        confirm()
    assert premature.value.code == FIRST_RUN_REPLY_UNVERIFIED

    replied = app.handle("message.reply", {
        **session(ALPHA), "messageId": sent["messageId"],
        "summary": "Controlled reply", "message": "Controlled reply",
    })
    if recipient == OWNER_USER:
        assert sent["replyPathUnavailable"] is True
    else:
        assert "replyPathUnavailable" not in sent
    assert replied["replied"] is True
    assert replied["queued"] is False
    assert _pending(app, recipient) == [replied["replyMessageId"]]

    service = _service(app._inbox, tmp_path)
    current_sender = f"user:u.{SUBJECT.user_id}"
    with pytest.raises(FirstRunAuthorityError) as unrelated:
        confirm("user:same-display-name")
    assert unrelated.value.code == FIRST_RUN_REPLY_UNVERIFIED

    def unavailable(*args, **kwargs):
        raise OSError("request index unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(type(app._inbox), "correlated_request", unavailable)
        with pytest.raises(FirstRunAuthorityError) as unavailable_request:
            confirm(current_sender)
    assert unavailable_request.value.code == FIRST_RUN_REPLY_UNVERIFIED
    assert service.read(SUBJECT).state == "bound"
    confirmed = confirm(current_sender)
    assert confirmed.reply_message_id == replied["replyMessageId"]
    assert confirmed.first_run.confirmed == ("configuration", "reply")
    assert confirmed.attempt.state == "confirmed"
    settle(booted)
    assert _pending(app, recipient) == []
    assert confirm(current_sender) == confirmed


@pytest.mark.parametrize("original_sender,can_recover", [
    ("user:owner-before-rename", True),
    ("user:u.ou_fedcba9876543210fedcba9876543210", False),
])
def test_reopen_bound_request_and_acknowledged_reply_with_verified_subject(tmp_path, original_sender, can_recover):
    database = tmp_path / "inbox.sqlite3"
    request_id = "m.first-run-legacy-request"
    conversation = "c.legacy-onboarding"
    reply_id = reply_message_id(request_id)
    with closing(InboxService(database, MemoryDeliveryTransport())) as inbox:
        old = _service(InboxReadProjection(database), tmp_path)
        attempt = old.begin(SUBJECT, operation_key="onboard-before-upgrade", agent_uri=ALPHA)
        request = InboxMessage(
            message_id=request_id, conversation_id=conversation, sender=original_sender, recipient=ALPHA,
            payload=b'{"message":"hello"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1000, idempotency_key=f"{attempt.send_key}:{ALPHA}:0",
        )
        assert inbox.submit(request, now_ms=1000, defer_direct=True).accepted
        bound = old.bind(
            SUBJECT, trusted_sender=original_sender, attempt_id=attempt.attempt_id,
            expected_revision=attempt.revision, operation_key=attempt.operation_key,
            conversation_id=conversation, request_message_id=request_id,
        )
        reply = InboxMessage(
            message_id=reply_id, conversation_id=conversation, sender=ALPHA, recipient=original_sender,
            payload=b'{"replyTo":"m.first-run-legacy-request","message":"answer"}',
            intent="reply", lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=1100,
            idempotency_key=f"reply:{request_id}",
        )
        assert inbox.receive(reply, now_ms=1100).accepted
        assert inbox.ack(original_sender, reply_id).acknowledged

    recovered = _service(InboxReadProjection(database), tmp_path)
    confirmation = dict(
        attempt_id=bound.attempt_id, expected_attempt_revision=bound.revision,
        expected_receipt_revision=0, operation_key=bound.operation_key,
    )
    with pytest.raises(FirstRunAuthorityError) as different_user:
        recovered.confirm(SUBJECT, trusted_sender="user:u.ou_0123456789abcdef0123456789abcdef", **confirmation)
    assert different_user.value.code == FIRST_RUN_REPLY_UNVERIFIED
    assert recovered.read(SUBJECT) == bound
    gateway = SimpleNamespace(first_run_trusted=lambda: ("renamed-owner", SUBJECT))
    port = FirstRunAttemptPort(gateway, recovered)
    context = CallContext(
        surface=Surface(
            home_binding=str(tmp_path), host_control_session_id="host",
            view_session_id="local-gui", transport_generation="1",
        ),
        phase="serving", caller="local-gui",
    )
    if can_recover:
        confirmed = port.confirm(context, **confirmation)
        assert confirmed["replyMessageId"] == reply_id
        assert port.confirm(context, **confirmation) == confirmed
    else:
        with pytest.raises(OnboardingGatewayError) as changed_uid:
            port.confirm(context, **confirmation)
        assert changed_uid.value.code == FIRST_RUN_REPLY_UNVERIFIED
        assert recovered.read(SUBJECT) == bound


@pytest.mark.parametrize(("sender", "permitted"), [
    (f"user:u.{SUBJECT.user_id}", True), ("user:current-owner", True),
    ("user:former-owner", False), ("user:u.ou_fedcba9876543210fedcba9876543210", False),
])
def test_bind_after_restart_requires_the_request_of_the_verified_operator(tmp_path, sender, permitted):
    database = tmp_path / "inbox.sqlite3"
    request_id, conversation = "m.pending-request", "c.pending-attempt"
    with closing(InboxService(database, MemoryDeliveryTransport())) as inbox:
        service = _service(InboxReadProjection(database), tmp_path)
        pending = service.begin(SUBJECT, operation_key="before-first-bind", agent_uri=ALPHA)
        sent = InboxMessage(
            message_id=request_id, conversation_id=conversation, sender=sender, recipient=ALPHA,
            payload=b'{"message":"hello"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            created_at_ms=1000, idempotency_key=f"{pending.send_key}:{ALPHA}:0",
        )
        assert inbox.submit(sent, now_ms=1000, defer_direct=True).accepted
    recovered = _service(InboxReadProjection(database), tmp_path)
    port = FirstRunAttemptPort(SimpleNamespace(first_run_trusted=lambda: ("current-owner", SUBJECT)), recovered)
    context = CallContext(
        surface=Surface(home_binding=str(tmp_path), host_control_session_id="host",
                        view_session_id="local-gui", transport_generation="1"),
        phase="serving", caller="local-gui",
    )
    bind = dict(attempt_id=pending.attempt_id, expected_revision=pending.revision, operation_key=pending.operation_key,
                request_message_id=request_id, conversation_id=conversation)
    if permitted:
        port.bind(context, **bind)
        assert recovered.read(SUBJECT).request_message_id == request_id
    else:
        with pytest.raises(OnboardingGatewayError) as denied:
            port.bind(context, **bind)
        assert denied.value.code == FIRST_RUN_REPLY_UNVERIFIED
        assert recovered.read(SUBJECT) == pending


def test_with_a_bound_user_agent_cell_the_owner_send_has_a_reply_path(
    golden_daemon, monkeypatch
) -> None:
    booted = boot_with_user_agent(golden_daemon, monkeypatch)
    bind_user_agent(booted.app, ADAPTER)

    sent = booted.app.handle("message.send", {
        "from": OWNER_USER, "to": [ALPHA],
        "message": "with a proxy", "summary": "with a proxy",
        "idempotencyKey": "p3-with-proxy-0123456789", "conversationId": "p3-proxy",
    })

    assert "replyPathUnavailable" not in sent
