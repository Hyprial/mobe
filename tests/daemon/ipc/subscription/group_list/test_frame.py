"""The opt-in ``groups`` frame (design group-list-notice-2026-12-23 §3)."""

from contextlib import ExitStack

import pytest

from mobe.core.app.application.messaging.subscription import subscription_params
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.gui.request.request_http.streams.watch import open_frames
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import OWNER, group_daemon
from tests.daemon.ipc.subscription.group_list.support import kinds, within
from tests.daemon.ipc.subscription.test_subscription import serving
from tests.support.golden.app import golden_daemon as golden_daemon

DOCUMENT = "c.conversationoneaaaaaaaaaaa"


def opened(hub, stack, **extra):
    subscription = stack.enter_context(hub.open(
        document=extra.pop("document", None), root=None, state=lambda: ("epoch", "serving"),
        authorize=lambda: None, **extra,
    ))
    assert subscription.next_frame(within(1))["result"]["reason"] == "open"
    return subscription


def test_group_list_changes_coalesce_into_one_frame_of_exactly_four_fields():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        asked = opened(hub, stack, groups=True)
        for _ in range(5):
            hub.groups_changed()
        assert asked.next_frame(within(1))["result"] == {
            "type": "groups", "seq": 2, "epoch": "epoch", "phase": "serving",
        }
        assert asked.next_frame(within(0.3)) is None
        hub.groups_changed()
        assert asked.next_frame(within(1))["result"]["seq"] == 3


def test_agents_and_groups_are_asked_for_and_delivered_separately():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        agents, groups, both, silent = (
            opened(hub, stack, agents=True), opened(hub, stack, groups=True),
            opened(hub, stack, agents=True, groups=True), opened(hub, stack, document=DOCUMENT),
        )
        hub.agents_changed()
        hub.groups_changed()
        assert kinds(agents) == ["agents"]
        assert kinds(groups) == ["groups"]
        assert sorted(kinds(both)) == ["agents", "groups"]
        hub.history(DOCUMENT)
        frame = silent.next_frame(within(1))["result"]
        assert (frame["type"], frame["seq"]) == ("history", 2)


@pytest.mark.parametrize("list_first", [True, False])
def test_a_resync_of_the_open_conversation_keeps_a_pending_groups_frame(list_first):
    hub = SubscriptionHub()
    with ExitStack() as stack:
        stream = opened(hub, stack, document=DOCUMENT, agents=True, groups=True)
        hub.agents_changed()
        for change in (hub.groups_changed, lambda: hub.history(DOCUMENT, reset=True))[::1 if list_first else -1]:
            change()
        assert stream.next_frame(within(1))["result"]["reason"] == "resync"
        assert kinds(stream) == ["groups"]


def test_a_reader_far_behind_still_gets_the_groups_frame():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        stream = opened(hub, stack, document=DOCUMENT, groups=True)
        hub.groups_changed()
        for _ in range(5000):
            hub.history(DOCUMENT, reset=True)
        assert kinds(stream) == ["reset", "groups"]


@pytest.mark.parametrize("value", [True, False])
def test_groups_is_an_optional_boolean_parameter(value):
    assert subscription_params({"from": OWNER, "groups": value}) == (OWNER, None, None)


@pytest.mark.parametrize("params", [{"from": OWNER, "groups": "yes"}, {"from": OWNER, "groups": 1}, {"groups": True}])
def test_groups_must_be_a_boolean_and_bootstrap_has_no_group_list(params):
    with pytest.raises(DaemonRequestError) as refused:
        subscription_params(params, bootstrap="from" not in params)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT


def test_local_ipc_sends_groups_only_to_the_subscription_that_asked(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    with serving(app):
        streams = [open_frames(app.socket_path, params, 2) for params in (
            {"from": OWNER, "groups": True}, {"from": OWNER}, {"from": OWNER, "groups": False}, {"from": OWNER, "agents": True},
        )]
        try:
            assert [stream.read(2)["result"]["reason"] for stream in streams] == ["open"] * 4
            app._subscriptions.groups_changed()
            assert streams[0].read(2)["result"] == {
                "type": "groups", "seq": 2, "epoch": app.epoch, "phase": "serving",
            }
            assert [item._groups_dirty for item in app._subscriptions._active] == [False] * 4
            app._readiness_first_round.set()
            app._subscriptions.catalog_changed()
            assert [stream.read(2)["result"]["seq"] for stream in streams] == [3, 2, 2, 2]
        finally:
            for stream in streams:
                stream.close()


def test_a_transport_that_cannot_list_as_the_owner_cannot_opt_in(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    with app.open_subscription({"from": OWNER, "groups": True}, authorize=lambda: True) as subscription:
        assert subscription.groups is False
