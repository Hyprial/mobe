"""Preserve the local launch timeout when the initial membership probe cannot run."""

from threading import Timer
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.tailnet import start_before_transport
from mobe.core.edge.services.forwarding import ForwardingSidecarController, ForwardingSidecarError
from mobe.core.edge.services.forwarding.controller import CAPABILITIES, FORWARD_PROTOCOL_VERSION
from mobe.core.edge.services.forwarding.replies import ReplyDispatcher

from .test_forwarding_supervisor import _supervisor


@pytest.mark.parametrize("phase", ["hello", "running"])
def test_local_start_timeout_survives_initial_membership_probe(phase):
    events = []

    def launch(environ, on_exit):
        controller = object.__new__(ForwardingSidecarController)
        controller._timeout = 0.05
        controller._replies = ReplyDispatcher()
        controller._up = {"secret": "never-log-the-payload"}
        controller._send = lambda _: None
        waiter = controller._register_reply(None, untagged="any")
        if phase == "running":
            waiter.mailbox.put({
                "v": FORWARD_PROTOCOL_VERSION, "event": "hello",
                "sidecar": "test", "capabilities": sorted(CAPABILITIES),
            })
        controller._start(waiter)

    supervisor, recorder = _supervisor(launch, events)
    app = SimpleNamespace(
        _start_forwarding_supervisor=supervisor.ensure_started,
        _device_keys=SimpleNamespace(read_device_identity=lambda: None),
        _tailnet_service=SimpleNamespace(
            status=lambda _: supervisor.membership_request("membership-status", {}),
        ),
    )
    try:
        with pytest.raises(ForwardingSidecarError) as failure:
            start_before_transport(app, listen=(), connect=())
        assert failure.value.code == "FORWARDING_UNAVAILABLE"
        assert phase in str(failure.value)
        assert "timed out" in str(failure.value)
        assert "never-log-the-payload" not in str(events)
        assert supervisor.state == "restarting"
        assert len(recorder.timers) == 1
    finally:
        supervisor.close()


def test_a_slow_hello_takes_nothing_from_the_wait_for_running():
    controller = object.__new__(ForwardingSidecarController)
    controller._timeout = 2.0
    controller._replies = ReplyDispatcher()
    controller._up = {}
    controller._validate_running_membership = lambda _: None
    waiter = controller._register_reply(None, untagged="any")

    def later(event):
        Timer(1.3, waiter.mailbox.put, args=({"v": FORWARD_PROTOCOL_VERSION, **event},)).start()

    controller._send = lambda _: later({
        "event": "state", "state": "Running", "serverPublic": "server", "clientPublic": "client", "peers": [],
    })
    later({"event": "hello", "sidecar": "test", "capabilities": sorted(CAPABILITIES)})
    controller._start(waiter)
    assert controller.server_public == "server"


def test_membership_failure_after_successful_launch_keeps_remote_code():
    def status(_):
        raise ForwardingSidecarError("Remote request failed", code="AUTHORITY_UNREACHABLE")

    app = SimpleNamespace(
        _start_forwarding_supervisor=lambda: None,
        _device_keys=SimpleNamespace(read_device_identity=lambda: None),
        _tailnet_service=SimpleNamespace(status=status),
    )
    with pytest.raises(ForwardingSidecarError) as failure:
        start_before_transport(app, listen=(), connect=())
    assert failure.value.code == "AUTHORITY_UNREACHABLE"
