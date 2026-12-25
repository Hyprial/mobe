"""The existing user relay correlates every admission receipt with its sender and message.

Decision record (S6 slice A3, 2026-12-22):
- ``named_relay`` opens a real loopback session and runs on both python and
  rust through ``open_transport_session``.
- The remaining Mock/unit tests never open a transport session and stay
  unchanged.
"""

from dataclasses import replace
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.app.application.messaging import direct_users
from mobe.core.app.application.messaging.inbox_surface.send_targets.incoming import (
    status_owns_user_delivery,
)
from mobe.core.domain.messaging.user_delivery.actor import UserDeliveryActor
from mobe.core.domain.messaging.user_delivery.receiver import ReceiverUserDelivery
from mobe.core.edge.adapters.storage.user_delivery.ledger import UserDeliveryLedger
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.edge.adapters.transport.user_delivery.frames import decode_user_result, encode_user_result
from mobe.core.edge.adapters.transport.user_delivery.transport import (
    ZenohUserDeliveryEndpoint, ZenohUserDeliveryTransport,
)
from mobe.core.runtime.ports.interface import (
    LEGACY_USER_DELIVERY_ABSENT, UserDeliveryRequest, UserDeliveryResult,
)
from mobe.kernel import AdmissionResult, ipc_errors
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    free_endpoint,
    open_transport_session,
    require_transport_impl,
)


REQUEST = UserDeliveryRequest("first-message", "first-key", "bob", "alice/one", "first body", "first-dc", "attempt")


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture(autouse=True)
def _implementation_comes_only_from_the_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOBE_TRANSPORT_IMPL", raising=False)


@pytest.fixture(params=IMPLEMENTATIONS)
def named_relay(tmp_path, actor_host, request):
    impl = require_transport_impl(request.param)
    posts = []

    def push(request):
        posts.append(request.message)
        return UserDeliveryResult(request.message_id, True, native_message_id="platform-" + request.message_id)

    receiver = ReceiverUserDelivery(
        node_id="receiver", owns=lambda owner: owner == "bob",
        ledger=UserDeliveryLedger(tmp_path / "deliveries.json"), owner_push=push,
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    session = open_transport_session(impl, listen=(free_endpoint(),))
    keys = KeySpace()
    endpoint = ZenohUserDeliveryEndpoint(session, actor, keys=keys)

    def receipts(sender, attempt):
        samples = session.get(keys.user_receipt(sender, attempt), timeout=1)
        return [decode_user_result(sample.payload) for sample in samples]

    try:
        yield actor, posts, receipts
    finally:
        try:
            endpoint.close()
        finally:
            session.close()


def test_named_relay_separates_senders_using_the_same_attempt(named_relay):
    actor, posts, receipts = named_relay
    second = replace(REQUEST, sender="carol", message_id="second-message", idempotency_key="second-key",
                     message="second body", conversation_id="second-dc")
    assert actor.admit(REQUEST) is AdmissionResult.ACCEPTED
    assert actor.admit(second) is AdmissionResult.ACCEPTED
    assert actor.close(5)
    assert receipts("unrelated", REQUEST.attempt_id) == []
    assert receipts(REQUEST.sender, REQUEST.attempt_id) == [
        UserDeliveryResult("first-message", True, native_message_id="platform-first-message")
    ]
    assert receipts(second.sender, second.attempt_id) == [
        UserDeliveryResult("second-message", True, native_message_id="platform-second-message")
    ]
    assert sorted(posts) == ["first body", "second body"]


def test_same_sender_reusing_an_attempt_with_changed_content_receives_no_receipt(named_relay):
    actor, posts, receipts = named_relay
    assert actor.admit(REQUEST) is AdmissionResult.ACCEPTED
    assert actor.admit(replace(REQUEST, message="changed")) is AdmissionResult.ACCEPTED
    assert actor.close(5)
    assert receipts(REQUEST.sender, REQUEST.attempt_id) == []
    assert posts == [REQUEST.message]


def test_replayed_old_ledger_key_never_returns_another_message_receipt(named_relay):
    actor, posts, receipts = named_relay
    assert actor.admit(REQUEST) is AdmissionResult.ACCEPTED
    deadline = monotonic() + 3
    while not receipts(REQUEST.sender, REQUEST.attempt_id):
        assert monotonic() < deadline
    second = replace(REQUEST, message_id="second-message", sender="carol", attempt_id="other")
    assert actor.admit(second) is AdmissionResult.ACCEPTED
    assert actor.close(5)
    reply, = receipts(second.sender, second.attempt_id)
    assert reply == UserDeliveryResult(second.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
    assert posts == [REQUEST.message]


def test_sender_uses_only_a_result_for_the_requested_message():
    session = Mock()
    original = UserDeliveryResult(REQUEST.message_id, True, native_message_id="platform-first")
    unrelated = replace(original, message_id="another", native_message_id="platform-second")
    session.get.return_value = [
        SimpleNamespace(payload=encode_user_result(result)) for result in (unrelated, original)
    ]
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace())
    assert transport.deliver(REQUEST) == original


def test_sender_reads_a_legacy_user_delivery_receipt_by_operation_key():
    session = Mock()
    result = UserDeliveryResult(REQUEST.message_id, True, native_message_id="platform-old")
    session.get.return_value = [SimpleNamespace(payload=encode_user_result(result))]
    keys = KeySpace()
    transport = ZenohUserDeliveryTransport(session, keys=keys)
    assert transport.legacy_receipt(REQUEST) == result
    session.get.assert_called_once_with(
        keys.user_status(REQUEST.owner, REQUEST.sender, REQUEST.idempotency_key),
        timeout=3.0,
    )


def test_sender_prefers_owned_legacy_receipt_over_non_owner_absent():
    session = Mock()
    result = UserDeliveryResult(REQUEST.message_id, True, native_message_id="platform-old")
    absent = UserDeliveryResult(
        REQUEST.message_id, False, code=LEGACY_USER_DELIVERY_ABSENT,
        definitely_not_sent=True,
    )
    session.get.return_value = [
        SimpleNamespace(payload=encode_user_result(absent)),
        SimpleNamespace(payload=encode_user_result(result)),
    ]
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace())
    assert transport.legacy_receipt(REQUEST) == result


def test_sender_fails_closed_when_legacy_status_has_no_reply():
    session = Mock()
    session.get.return_value = []
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace(), receipt_timeout=0.01)
    result = transport.legacy_receipt(REQUEST)
    assert result == UserDeliveryResult(
        REQUEST.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        message="legacy user delivery status unavailable",
    )


def test_receiver_reports_absent_legacy_status_without_waiting(actor_host, tmp_path):
    receiver = ReceiverUserDelivery(
        node_id="receiver", owns=lambda owner: owner == REQUEST.owner,
        ledger=UserDeliveryLedger(tmp_path / "deliveries.json"),
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    session = Mock()
    endpoint = ZenohUserDeliveryEndpoint(session, actor, keys=KeySpace())
    status = session.declare_queryable.call_args_list[0].args[1]
    try:
        payload = status(KeySpace().user_status(REQUEST.owner, REQUEST.sender, REQUEST.idempotency_key))
        assert decode_user_result(payload).code == LEGACY_USER_DELIVERY_ABSENT
    finally:
        endpoint.close()


def test_non_owner_does_not_report_absent_legacy_status(actor_host, tmp_path):
    receiver = ReceiverUserDelivery(
        node_id="receiver", owns=lambda owner: owner == "other",
        ledger=UserDeliveryLedger(tmp_path / "deliveries.json"),
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    session = Mock()
    endpoint = ZenohUserDeliveryEndpoint(session, actor, keys=KeySpace())
    status = session.declare_queryable.call_args_list[0].args[1]
    try:
        assert status(KeySpace().user_status(REQUEST.owner, REQUEST.sender, REQUEST.idempotency_key)) is None
    finally:
        endpoint.close()


def test_bound_owner_without_push_selection_reports_absent_status(actor_host, tmp_path):
    receiver = ReceiverUserDelivery(
        node_id="receiver", owns=lambda _owner: False,
        status_owns=lambda owner: owner == REQUEST.owner,
        ledger=UserDeliveryLedger(tmp_path / "deliveries.json"),
    )
    actor = UserDeliveryActor(receiver, actor_host=actor_host)
    session = Mock()
    endpoint = ZenohUserDeliveryEndpoint(session, actor, keys=KeySpace())
    status = session.declare_queryable.call_args_list[0].args[1]
    try:
        payload = status(KeySpace().user_status(REQUEST.owner, REQUEST.sender, REQUEST.idempotency_key))
        assert decode_user_result(payload).code == LEGACY_USER_DELIVERY_ABSENT
    finally:
        endpoint.close()


class _Space:
    def __init__(self, space_id):
        self.name = "org/test"
        self.space_id = space_id


class _Facade:
    def __init__(self, spaces):
        self._spaces = spaces

    def spaces(self):
        return self._spaces


class _OrgRuntime:
    def __init__(self, spaces):
        self.facade = _Facade(spaces)


class _StatusApp:
    node_id = "device-a"
    owner = "u.ou_aaaaaaaaaaaaaaaa"

    def __init__(self, members, spaces=None):
        self._members = members
        self._spaces = spaces or [_Space("space-a")]

    def _bound_inbox_uid(self):
        return self.owner

    def _dm_roster(self, _network, _space):
        return self._members

    def _require_orgfs_runtime(self):
        return _OrgRuntime(self._spaces)

    def _owner_copy_policy(self, _target):
        return None


def test_status_ownership_requires_single_verified_uid_device(monkeypatch):
    owner = _StatusApp.owner
    view = {
        "spaceId": "space-a", "tailnetId": "tailnet-a", "revision": "a" * 64,
        "tailnetRevision": 1, "members": [
            {"state": "active", "revision": "a" * 64, "uid": owner,
             "deviceId": "device-a", "addedAt": "seat-a"},
        ],
    }
    monkeypatch.setattr(direct_users, "org_from_space_name", lambda *_args, **_kwargs: "org/test")
    monkeypatch.setattr(direct_users, "verified_roster", lambda *_args, **_kwargs: view)
    app = _StatusApp(view)
    assert status_owns_user_delivery(app, owner)

    view["members"].append({
        "state": "active", "revision": "a" * 64, "uid": owner,
        "deviceId": "device-b", "addedAt": "seat-b",
    })
    assert not status_owns_user_delivery(app, owner)


def test_status_ownership_fails_closed_when_roster_is_unknown(monkeypatch):
    app = _StatusApp({})
    monkeypatch.setattr(direct_users, "org_from_space_name", lambda *_args, **_kwargs: "org/test")
    monkeypatch.setattr(direct_users, "verified_roster", lambda *_args, **_kwargs: None)
    assert not status_owns_user_delivery(app, app.owner)


def test_status_ownership_rejects_same_uid_device_in_another_org(monkeypatch):
    owner = _StatusApp.owner
    revision = "a" * 64
    views = {
        "space-a": {
            "spaceId": "space-a", "tailnetId": "tailnet-a", "revision": revision,
            "tailnetRevision": 1, "members": [{
                "state": "active", "revision": revision, "uid": owner,
                "deviceId": "device-a", "addedAt": "seat-a",
            }],
        },
        "space-b": {
            "spaceId": "space-b", "tailnetId": "tailnet-b", "revision": revision,
            "tailnetRevision": 1, "members": [{
                "state": "active", "revision": revision, "uid": owner,
                "deviceId": "device-b", "addedAt": "seat-b",
            }],
        },
    }
    app = _StatusApp(views["space-a"], spaces=[_Space("space-a"), _Space("space-b")])
    monkeypatch.setattr(direct_users, "org_from_space_name", lambda *_args, **_kwargs: "org/test")
    monkeypatch.setattr(
        direct_users, "verified_roster", lambda _app, _fs, space: views[space]
    )
    assert not status_owns_user_delivery(app, owner)


@pytest.mark.parametrize("put_cut", [False, True], ids=["sent", "put-cut"])
@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "refused"])
def test_sender_reads_the_receipt_after_a_cut_send_or_poll(put_cut, accepted):
    session = Mock()
    result = UserDeliveryResult(REQUEST.message_id, accepted, code=None if accepted else ipc_errors.TARGET_UNRESOLVED)
    if put_cut:
        session.put.side_effect = TimeoutError("transport session was replaced")
    session.get.side_effect = [
        TimeoutError("transport session was replaced"), [],
        [SimpleNamespace(payload=encode_user_result(result))],
    ]
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace())
    assert transport.deliver(REQUEST) == result
    session.put.assert_called_once()


def test_sender_without_a_receipt_reports_its_own_timeout_code():
    session = Mock()
    session.put.side_effect = session.get.side_effect = TimeoutError("transport session was replaced")
    transport = ZenohUserDeliveryTransport(session, keys=KeySpace(), receipt_timeout=0.1)
    result = transport.deliver(REQUEST)
    assert (result.accepted, result.code) == (False, ipc_errors.USER_DELIVERY_TIMEOUT)
    assert result.definitely_not_sent is False
    session.put.assert_called_once()
