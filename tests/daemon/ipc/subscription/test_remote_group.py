"""Remote group snapshots notify a reader only while its membership is current."""

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.subscription import _SubscriptionMixin
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.core.app.application.messaging.inbox_surface.groups.requests import group_log
from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.conversations.groups import log as group_log_module
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_messages.group_message_support import send
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.support.golden.app import golden_daemon as golden_daemon


def test_remote_group_refreshes_after_projection_and_closes_after_withdrawal(golden_daemon, monkeypatch):
    boot, document = _setup(golden_daemon, monkeypatch)
    source, receiver, _, _ = _pair(boot, monkeypatch)
    fs = LocalOrgFs(author="user:guest", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    guest = receiver.app
    guest._conversation_placement = OwnerHomePlacement(guest, fs=fs)
    guest._direct_messages = SimpleNamespace(groups=receiver)
    guest._history_caller = lambda *args: SimpleNamespace(subject="user:guest")
    guest._subscription_state = lambda: ("guest-epoch", "serving")
    guest._subscriptions = SubscriptionHub()
    guest.stop_event = threading.Event()
    guest._restore_done = threading.Event()
    guest._restore_done.set()
    guest._inbox = object()
    params = {"from": "user:guest", "conversationId": document}
    try:
        boot.call(ADD, conversationId=document, member="org/support/user:guest", idempotencyKey="add")
        source.sync()
        with _SubscriptionMixin.open_subscription(guest, params, authorize=lambda: True) as stream:
            assert stream.next_frame(lambda: False)["result"]["reason"] == "open"
            boot.advance()
            message = send(boot, document, "replicated entry", "alpha", key="snapshot")
            source.sync()
            assert stream.next_frame(lambda: False)["result"]["reason"] == "resync"
            projection = receiver.current()[document][2]
            assert message["messageId"] in {entry.entry_id for entry in projection.entries}
            boot.advance()
            boot.call("conversations.members.remove", conversationId=document, memberId="user:guest",
                      idempotencyKey="remove")
            source.sync()
            assert stream.next_frame(lambda: False) is None
        with pytest.raises(DaemonRequestError) as denied:
            _SubscriptionMixin.open_subscription(guest, params, authorize=lambda: True)
        assert denied.value.code == "CONVERSATION_NOT_MEMBER"
    finally:
        receiver.close()
        source.close()
        fs.close_effects(timeout=5)


@pytest.mark.parametrize("legacy", [False, True])
def test_local_group_append_compares_the_actual_commit_order(golden_daemon, monkeypatch, legacy):
    boot, document = _setup(golden_daemon, monkeypatch)
    sent = send(boot, document, "existing entry", "alpha", key="existing")
    log = group_log(boot.app)
    entry = next(row for row in log.read(document) if row.entry_id == sent["messageId"])
    assert entry.sender_join
    if legacy:
        entry = replace(entry, sender_join=None)
    late = replace(entry, entry_id="backfilled-entry", created_at_ms=entry.created_at_ms + 1)
    newer = replace(entry, entry_id="racing-entry", created_at_ms=entry.created_at_ms + 2)
    hook = "append_blocks" if legacy else "update_blocks"
    write = getattr(group_log_module, hook)
    append = group_log_module.append_blocks

    def racing_append(fs, space, group, change):
        append(fs, space, group, {newer.entry_id: newer.to_line().rstrip()})
        assert log.read(group)[-1].entry_id == newer.entry_id
        return write(fs, space, group, change)

    monkeypatch.setattr(group_log_module, hook, racing_append)
    params = {"from": f"user:{boot.app.owner}", "conversationId": document}
    with boot.app.open_subscription(params, authorize=lambda: True) as stream:
        assert stream.next_frame(lambda: False)["result"]["reason"] == "open"
        log.append(document, [late])
        assert stream.next_frame(lambda: False)["result"]["reason"] == "resync"
