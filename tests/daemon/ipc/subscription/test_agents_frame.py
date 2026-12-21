"""The opt-in ``agents`` frame (#1543, design §A.3).

A subscription receives ``agents`` frames only when it asked with ``params.agents``
and arrived on a transport that can call ``agent.list`` (local IPC).  A subscriber
that never asks (an older GUI decoder, the mobile stream) sees no such frame and its
``seq`` stays contiguous.  Frames are coalesced: one per wake, like ``history``.
"""

from contextlib import ExitStack
import time

import pytest

from mobe.core.app.application.messaging.subscription import subscription_params
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.gui.request.request_http.streams.watch import open_frames
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import OWNER as MEMBER, group_daemon
from tests.daemon.ipc.subscription.test_subscription import serving
from tests.support.golden.app import golden_daemon as golden_daemon

OWNER = "user:u.ou_" + "b" * 32
DOCUMENT = "c.conversationoneaaaaaaaaaaa"


def opened(hub, stack, **extra):
    return stack.enter_context(hub.open(
        document=extra.pop("document", None), root=None, state=lambda: ("epoch", "serving"),
        authorize=lambda: None, **extra,
    ))


def within(seconds):
    deadline = time.monotonic() + seconds
    return lambda: time.monotonic() >= deadline


def test_agent_changes_coalesce_into_one_frame_for_subscribers_that_asked():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        asked = opened(hub, stack, agents=True)
        assert asked.next_frame(within(1))["result"]["reason"] == "open"
        for _ in range(5):
            hub.agents_changed()
        assert asked.next_frame(within(1))["result"] == {"type": "agents", "seq": 2, "epoch": "epoch", "phase": "serving"}
        assert asked.next_frame(within(0.3)) is None
        hub.agents_changed()
        assert asked.next_frame(within(1))["result"]["seq"] == 3


def test_a_subscriber_that_never_asked_sees_no_agents_frame_and_keeps_seq_contiguous():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        silent = opened(hub, stack, document=DOCUMENT)
        assert silent.next_frame(within(1))["result"]["seq"] == 1
        for _ in range(3):
            hub.agents_changed()
            assert silent.next_frame(within(0.2)) is None
        hub.history(DOCUMENT)
        follow = silent.next_frame(within(1))["result"]
        assert (follow["type"], follow["seq"]) == ("history", 2)


def test_history_and_agents_each_take_their_own_frame_and_a_reset_absorbs_agents():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        both = opened(hub, stack, document=DOCUMENT, agents=True)
        assert both.next_frame(within(1))["result"]["seq"] == 1
        hub.history(DOCUMENT)
        hub.agents_changed()
        kinds = [both.next_frame(within(1))["result"]["type"] for _ in range(2)]
        assert sorted(kinds) == ["agents", "history"]
        assert both.next_frame(within(0.3)) is None
        hub.agents_changed()
        hub.history(DOCUMENT, reset=True)
        assert both.next_frame(within(1))["result"]["type"] == "reset"
        assert both.next_frame(within(0.3)) is None


@pytest.mark.parametrize("value", [True, False])
def test_agents_is_an_optional_boolean_parameter(value):
    assert subscription_params({"from": OWNER, "agents": value}) == (OWNER, None, None)


@pytest.mark.parametrize("params", [{"from": OWNER, "agents": "yes"}, {"from": OWNER, "agents": 1}, {"agents": True}])
def test_agents_must_be_a_boolean_and_bootstrap_has_no_agent_source(params):
    with pytest.raises(DaemonRequestError) as refused:
        subscription_params(params, bootstrap="from" not in params)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT


def _ipc_frames(app, params):
    frames = open_frames(app.socket_path, params, 2)
    assert frames.read(2)["result"]["reason"] == "open"
    return frames


def test_local_ipc_honours_the_opt_in_and_never_sends_agents_unasked(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    monkeypatch.setattr(app, "_is_local_operator", lambda *_, **_desktop: True)
    with serving(app):
        asked = _ipc_frames(app, {"from": MEMBER, "agents": True})
        silent = _ipc_frames(app, {"from": MEMBER})
        try:
            app._subscriptions.agents_changed()
            assert asked.read(2)["result"]["type"] == "agents"
            assert [item.agents for item in app._subscriptions._active].count(True) == 1
        finally:
            asked.close()
            silent.close()


def test_an_in_process_open_cannot_opt_in_without_the_transport(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    monkeypatch.setattr(app, "_is_local_operator", lambda *_, **_desktop: True)
    with app.open_subscription({"from": MEMBER, "agents": True}, authorize=lambda: True) as subscription:
        assert subscription.agents is False
