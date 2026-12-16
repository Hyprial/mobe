"""UID delivery reconciles the original operation before admitting a new push."""

from dataclasses import asdict, replace
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.domain.cells.kinds.user.interface import OutboundAttempts, operation_identity
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.interface import SqliteDeliveryRows
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.edge.adapters.transport.transport.keys import KeySpace
from mobe.core.edge.adapters.transport.user_delivery.frames import decode_user_result, encode_user_delivery, encode_user_result
from mobe.core.edge.adapters.transport.user_delivery.transport import ZenohUserDeliveryEndpoint, ZenohUserDeliveryTransport
from mobe.core.runtime.ports.interface import UserDeliveryRequest, UserDeliveryResult
from mobe.kernel import AdmissionResult, ipc_errors

from .test_user_delivery_actor import _wait_receipt

UID = "u.ou_" + "1" * 32
REQUEST = UserDeliveryRequest("first", "reused-key", UID, "agent:peer:one:sender", "text", "conversation", "attempt")


@pytest.mark.parametrize("sender", ["user:u.ou_" + "2" * 32, "user:alice", "user:" + UID, UID])
def test_legacy_relay_never_publishes_user_frames(sender):
    session = Mock()
    session.get.return_value = [SimpleNamespace(payload=encode_user_result(UserDeliveryResult("first", True)))]
    result = ZenohUserDeliveryTransport(session, keys=KeySpace()).deliver(replace(REQUEST, sender=sender))
    assert not result.accepted and result.definitely_not_sent and result.code == ipc_errors.TARGET_UNRESOLVED
    session.put.assert_not_called()
    session.get.assert_not_called()


@pytest.mark.parametrize("sender", ["user:u.ou_" + "2" * 32, "user:alice", "user:" + UID, UID])
def test_legacy_relay_rejects_user_frames_and_receipt_queries(sender):
    session, authority, keys = Mock(), Mock(), KeySpace()
    authority.admit.return_value = AdmissionResult.ACCEPTED
    authority.receipt.return_value = UserDeliveryResult("first", True)
    endpoint = ZenohUserDeliveryEndpoint(session, authority, keys=keys)
    try:
        receive = session.subscribe.call_args.args[1]
        receipt = session.declare_queryable.call_args.args[1]
        receive(SimpleNamespace(payload=encode_user_delivery(replace(REQUEST, sender=sender))))
        assert receipt(keys.user_receipt(sender, REQUEST.attempt_id)) is None
        authority.admit.assert_not_called()
        authority.receipt.assert_not_called()
    finally:
        endpoint.close()


class SelectedOwner:
    def __init__(self, path):
        self.path = path
        self.scope = "issued-here"
        self.selected = True
        self.posts = []
        self.queries = []
        self.block = None

    def attempts(self):
        return OutboundAttempts(SqliteDeliveryRows(self.path / self.scope, OutboundAttempts.tables))

    def receipt(self, request):
        self.queries.append(request)
        original, outcome = self.attempts().lookup(*operation_identity(request))
        if original is None:
            return None
        if outcome is not None:
            return UserDeliveryResult(**outcome)
        return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)

    def settle(self, request):
        result = UserDeliveryResult(request.message_id, True, native_message_id=f"native-{request.message_id}")
        self.attempts().settle(*operation_identity(request), asdict(result))
        return result

    def push(self, request):
        first, _, _ = self.attempts().reserve(*operation_identity(request), {"device": "original"})
        assert first
        self.posts.append(request)
        if self.block:
            entered, release = self.block
            entered.set()
            assert release.wait(5)
            return self.settle(request)
        return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)

    def receiver(self):
        return ReceiverUserDelivery(
            node_id="receiver", ledger=UserDeliveryLedger(self.path / "legacy.json"),
            owns=lambda owner: self.selected and owner == UID, owner_push=self.push, owner_receipt=self.receipt,
        )


def test_unknown_uid_receipt_reopens_only_its_original_operation(tmp_path):
    owner = SelectedOwner(tmp_path)
    initial = owner.receiver().handle(REQUEST)
    assert initial.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    owner.selected = False
    repeated = replace(REQUEST, attempt_id="second")
    assert owner.receiver().handle(repeated).code == initial.code
    committed = owner.settle(REQUEST)
    replay = owner.receiver().handle(repeated)
    assert replay == replace(committed, duplicate=True)
    assert owner.posts == [REQUEST]
    assert repeated in owner.queries
    assert owner.receiver().ledger.get(REQUEST.idempotency_key) is None


def test_old_unscoped_receipt_cannot_satisfy_or_resubmit_a_uid_operation(tmp_path):
    owner = SelectedOwner(tmp_path)
    receiver = owner.receiver()
    stored = UserDeliveryResult("pre-upgrade", True, native_message_id="pre-upgrade-native")
    receiver.ledger.record(REQUEST.idempotency_key, stored)
    for request in (REQUEST, replace(REQUEST, sender="another", message_id="different")):
        replay = owner.receiver().handle(request)
        assert not replay.accepted and replay.native_message_id is None
        assert (replay.code, replay.message_id, replay.definitely_not_sent) == (
            ipc_errors.SUBMIT_OUTCOME_UNKNOWN, request.message_id, False,
        )
    assert not owner.posts
    assert receiver.ledger.get(REQUEST.idempotency_key) == stored


def test_uid_current_scope_and_content_belong_to_the_original_operation(tmp_path):
    owner = SelectedOwner(tmp_path)
    receiver = owner.receiver()
    receiver.handle(REQUEST)
    owner.settle(REQUEST)
    assert receiver.handle(REQUEST).accepted
    for change in ({"message": "other"}, {"conversation_id": "other"}, {"message_id": "other"}):
        conflict = receiver.handle(replace(REQUEST, **change))
        assert not conflict.accepted and conflict.native_message_id is None
    other = replace(REQUEST, sender="another-sender", message_id="other")
    assert receiver.handle(other).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    owner.scope = "different-issuer"
    assert receiver.handle(REQUEST).code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
    assert owner.posts == [REQUEST, other, REQUEST]


def test_uid_endpoint_separates_senders_and_joins_only_the_exact_request(tmp_path, actor_host):
    owner = SelectedOwner(tmp_path)
    entered, release = owner.block = Event(), Event()
    authority = UserDeliveryActor(owner.receiver(), actor_host=actor_host)
    session, keys = Mock(), KeySpace()
    endpoint = ZenohUserDeliveryEndpoint(session, authority, keys=keys)
    receive = session.subscribe.call_args.args[1]
    read_receipt = session.declare_queryable.call_args.args[1]
    other = replace(REQUEST, sender="other/sender", message_id="other")
    retry = replace(REQUEST, attempt_id="retry")
    changed = replace(REQUEST, conversation_id="different", attempt_id="changed")
    try:
        receive(SimpleNamespace(payload=encode_user_delivery(REQUEST)))
        assert entered.wait(2)
        for request in (other, retry, changed):
            receive(SimpleNamespace(payload=encode_user_delivery(request)))
        deadline = monotonic() + 2
        while not authority._followers and monotonic() < deadline:
            sleep(0.005)
        assert authority._followers
        release.set()
        for request in (REQUEST, other, retry):
            receipt = _wait_receipt(authority, request.attempt_id, sender=request.sender)
            assert receipt.accepted and receipt.native_message_id == f"native-{request.message_id}"
            assert decode_user_result(read_receipt(keys.user_receipt(request.sender, request.attempt_id))) == receipt
        conflict = _wait_receipt(authority, changed.attempt_id, sender=changed.sender)
        assert not conflict.accepted and conflict.native_message_id is None
        assert read_receipt(keys.user_receipt("unrelated", REQUEST.attempt_id)) is None
        assert read_receipt(keys.user_receipt(other.sender, retry.attempt_id)) is None
        assert {r.sender for r in owner.posts} == {REQUEST.sender, other.sender} and len(owner.posts) == 2
    finally:
        release.set()
        endpoint.close()


def test_old_selected_device_answers_only_requests_with_a_known_original(tmp_path, actor_host):
    owner = SelectedOwner(tmp_path)
    owner.receiver().handle(REQUEST)
    saved = owner.settle(REQUEST)
    owner.selected = False
    actor = UserDeliveryActor(owner.receiver(), actor_host=actor_host)
    unrelated = replace(REQUEST, sender="elsewhere", attempt_id="new")
    try:
        actor.admit(REQUEST)
        actor.admit(unrelated)
        assert _wait_receipt(actor, REQUEST.attempt_id, sender=REQUEST.sender) == replace(saved, duplicate=True)
    finally:
        assert actor.close(2)
    assert actor.receipt(unrelated.attempt_id, sender=unrelated.sender) is None
    assert owner.posts == [REQUEST]


@pytest.mark.parametrize("replay_after_completion", [False, True])
def test_reused_attempt_with_different_content_cannot_return_the_original_result(tmp_path, actor_host, replay_after_completion):
    owner = SelectedOwner(tmp_path)
    entered, release = owner.block = Event(), Event()
    actor = UserDeliveryActor(owner.receiver(), actor_host=actor_host)
    try:
        assert actor.admit(REQUEST) is AdmissionResult.ACCEPTED and entered.wait(2)
        if replay_after_completion:
            release.set()
            assert _wait_receipt(actor, REQUEST.attempt_id, sender=REQUEST.sender).accepted
        assert actor.admit(replace(REQUEST, message="different content")) is AdmissionResult.ACCEPTED
    finally:
        release.set()
        assert actor.close(2)
    assert actor.receipt(REQUEST.attempt_id, sender=REQUEST.sender) is None
    assert owner.posts == [REQUEST]


def test_sender_accepts_only_a_receipt_for_its_requested_message():
    session = Mock()
    original = UserDeliveryResult(REQUEST.message_id, True, native_message_id="original")
    unrelated = replace(original, message_id="another", native_message_id="unrelated")
    session.get.return_value = [
        SimpleNamespace(payload=encode_user_result(result)) for result in (unrelated, original)
    ]
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace())
    assert transport.deliver(REQUEST) == original


def test_existing_handoff_journal_uses_the_same_operation_and_fingerprint():
    assert operation_identity(replace(REQUEST, attempt_id="new-attempt")) == (
        "b476cb5ae529189b4936bb9cda9e201b64d04eda8c224e23b844069f6a8e60dd",
        "2195c03b3252f01388f277437e5001bb3ed77ad24f5c47576fff1ae7d16b030c",
    )
