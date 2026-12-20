"""The host's internal subscription class and pushed readiness (#1545, design §A.5)."""

from contextlib import ExitStack, contextmanager
import json
import time

import pytest

from mobe.core.app.application.messaging.subscription import notify_readiness, subscription_params
from mobe.core.app.application.messaging.subscription.hub import SubscriptionHub
from mobe.core.edge.api.ipc.subscription import serve_subscription
from mobe.gui.request.request_http.streams.watch import open_frames
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import OWNER as MEMBER, group_daemon
from tests.daemon.ipc.subscription.test_subscription import serving
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, ServedWire
from mobe.core.app.application.onboarding.bootstrap import wire as bootstrap_wire
from tests.support.golden.app import golden_daemon as golden_daemon

OWNER = "user:u.ou_" + "b" * 32


def opened(hub, stack, **extra):
    return stack.enter_context(hub.open(
        document=None, root=None, state=lambda: ("epoch", "serving"), authorize=lambda: None, **extra,
    ))


def within(seconds):
    deadline = time.monotonic() + seconds
    return lambda: time.monotonic() >= deadline


def test_internal_slots_are_four_and_separate_from_the_public_pool():
    hub = SubscriptionHub(capacity=2)
    with ExitStack() as stack:
        for _ in range(2):
            opened(hub, stack)
        with pytest.raises(ipc_errors.DaemonUnavailableError):
            opened(hub, stack)
        for _ in range(4):
            opened(hub, stack, internal=True)
        with pytest.raises(ipc_errors.DaemonUnavailableError):
            opened(hub, stack, internal=True)
    with ExitStack() as stack:
        for _ in range(4):
            opened(hub, stack, internal=True)
        for _ in range(2):
            opened(hub, stack)


def test_pushed_readiness_change_ends_every_stream_with_one_catalog_frame():
    value = {"lark-service": False}
    reads = []

    def readiness():
        reads.append(dict(value))
        return dict(value)

    hub = SubscriptionHub(readiness=readiness)
    with ExitStack() as stack:
        public = opened(hub, stack)
        internal = opened(hub, stack, internal=True)
        for subscription in (public, internal):
            assert subscription.next_frame(within(1))["result"]["reason"] == "open"
        hub.readiness_changed()
        assert public.next_frame(within(0.3)) is None
        value["lark-service"] = True
        hub.readiness_changed()
        for subscription in (public, internal):
            assert subscription.next_frame(within(1))["result"] == {
                "type": "catalog", "seq": 2, "epoch": "epoch", "phase": "serving",
            }
            assert subscription.next_frame(within(0.2)) is None
    assert len(reads) == 3


def test_readiness_is_not_read_on_wakes_without_a_push():
    reads = []
    hub = SubscriptionHub(readiness=lambda: reads.append(1) or {"onboarding": True})
    with ExitStack() as stack:
        subscription = opened(hub, stack)
        assert subscription.next_frame(within(1))["result"]["reason"] == "open"
        assert subscription.next_frame(within(0.5)) is None
    assert len(reads) == 1


def test_readiness_push_without_a_reader_is_inert():
    hub = SubscriptionHub()
    with ExitStack() as stack:
        subscription = opened(hub, stack)
        assert subscription.next_frame(within(1))["result"]["reason"] == "open"
        hub.readiness_changed()
        assert subscription.next_frame(within(0.3)) is None


class _Wire:
    def __init__(self):
        self.frames = []

    def __call__(self, frame, stopped):
        self.frames.append(json.loads(frame))
        return True


def _serve(extra):
    seen = []

    @contextmanager
    def open_subscription(params, *, internal=False):
        seen.append(internal)

        class Done:
            def next_frame(self, cancelled):
                return None

            def should_abort_write(self):
                return False

        yield Done()

    request = {"version": 1, "id": "host-1", "method": "daemon.subscribe", "params": {}, "serverStream": True, **extra}
    wire = _Wire()
    serve_subscription(json.dumps(request).encode(), pipelined=False, open_subscription=open_subscription,
                       write=wire, cancelled=lambda: False)
    return seen, wire.frames


def test_only_the_envelope_flag_selects_the_internal_class():
    assert _serve({}) == ([False], [])
    assert _serve({"internal": True}) == ([True], [])
    for bad in (False, "yes", 1):
        seen, frames = _serve({"internal": bad})
        assert seen == []
        assert frames[0]["error"]["code"] == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize("bootstrap", [False, True])
def test_internal_is_never_a_subscription_parameter(bootstrap):
    params = {"internal": True} if bootstrap else {"from": OWNER, "internal": True}
    with pytest.raises(DaemonRequestError) as refused:
        subscription_params(params, bootstrap=bootstrap)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT


def test_host_stream_opens_internal_over_real_ipc_and_ends_on_a_readiness_push(golden_daemon, monkeypatch):
    app = group_daemon(golden_daemon, monkeypatch).app
    monkeypatch.setattr(app, "_is_local_operator", lambda *_, **_desktop: True)
    hub = app._subscriptions
    monkeypatch.setattr(hub, "_capacity", 0)
    with serving(app):
        frames = open_frames(app.socket_path, {"from": MEMBER}, 2)
        try:
            opening = frames.read(2)["result"]
            assert (opening["reason"], opening["seq"], opening["epoch"]) == ("open", 1, app.epoch)
            assert [item.internal for item in hub._active] == [True]
            monkeypatch.setattr(app, "_onboarding_http_ready", not getattr(app, "_onboarding_http_ready", False), raising=False)
            notify_readiness(app)
            assert frames.read(2)["result"]["type"] == "catalog"
            with pytest.raises(EOFError):
                frames.read(2)
        finally:
            frames.close()


def test_onboarding_registration_pushes_readiness_to_open_streams(golden_daemon, monkeypatch):
    from types import SimpleNamespace

    app = group_daemon(golden_daemon, monkeypatch).app
    if app._onboarding_port is not None:
        monkeypatch.setattr(app, "_onboarding_port", None)
    monkeypatch.setattr(app, "_onboarding_http_ready", False, raising=False)
    port = SimpleNamespace(**{name: lambda *_a, **_k: None for name in (
        "status", "begin_auth", "get", "cancel", "ensure_device", "initialize", "take_post_reply",
    )})
    with ExitStack() as stack:
        subscription = stack.enter_context(app._subscriptions.open(
            document=None, root=None, state=app._subscription_state, authorize=lambda: None, internal=True,
        ))
        assert subscription.next_frame(within(1))["result"]["reason"] == "open"
        app.install_onboarding(port)
        assert subscription.next_frame(within(1))["result"]["type"] == "catalog"


def test_bootstrap_wire_admits_the_host_stream_as_internal(monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
    home = OwnerlessHome()
    monkeypatch.setattr(bootstrap_wire._WireApplication, "_is_local_operator", lambda *_, **_desktop: True)
    try:
        with bootstrap_wire.BootstrapWireHost.open(home.home) as host:
            running = ServedWire(host)
            monkeypatch.setattr(host._subscriptions, "_capacity", 0)
            frames = open_frames(host.socket_path, {}, 2)
            try:
                assert frames.read(2)["result"]["phase"] == "bootstrap"
                assert [item.internal for item in host._subscriptions._active] == [True]
            finally:
                frames.close()
                running.stop()
    finally:
        home.cleanup()


def test_owner_selector_reads_are_rechecked_by_the_daemon_on_every_call(golden_daemon, monkeypatch):
    from mobe.kernel import canonical_user_uri

    app = group_daemon(golden_daemon, monkeypatch).app
    monkeypatch.setattr(app, "_is_local_operator", lambda *_, **_desktop: True)
    selector = {"from": canonical_user_uri(app.owner)}
    assert app.handle("conversations.list", dict(selector), _trusted_message_origin="ipc")["ok"] is True
    monkeypatch.setattr(app, "owner", "another-account")
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("conversations.list", dict(selector), _trusted_message_origin="ipc")
    assert refused.value.code == ipc_errors.SENDER_NOT_AUTHENTICATED
