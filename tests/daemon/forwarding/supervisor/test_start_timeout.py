"""Preserve the local launch timeout when the initial membership probe cannot run."""

import json
import queue
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.tailnet import start_before_transport
from mobe.core.edge.services.forwarding import ForwardingSidecarController, ForwardingSidecarError
from mobe.core.edge.services.forwarding.controller import CAPABILITIES, FORWARD_PROTOCOL_VERSION

from .test_forwarding_supervisor import _supervisor


@pytest.mark.parametrize("phase", ["hello", "running"])
def test_local_start_timeout_survives_initial_membership_probe(phase):
    events = []

    def launch(environ, on_exit):
        controller = object.__new__(ForwardingSidecarController)
        controller._timeout = 0.05
        controller._events = queue.Queue()
        controller._up = {"secret": "never-log-the-payload"}
        controller._send = lambda _: None
        if phase == "running":
            controller._events.put(json.dumps({
                "v": FORWARD_PROTOCOL_VERSION, "event": "hello",
                "sidecar": "test", "capabilities": sorted(CAPABILITIES),
            }))
        controller._start()

    supervisor, recorder = _supervisor(launch, events)
    app = SimpleNamespace(
        _start_forwarding_supervisor=supervisor.ensure_started,
        _tailnet_service=SimpleNamespace(
            read_device_identity=lambda: None,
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


def test_membership_failure_after_successful_launch_keeps_remote_code():
    def status(_):
        raise ForwardingSidecarError("Remote request failed", code="AUTHORITY_UNREACHABLE")

    app = SimpleNamespace(
        _start_forwarding_supervisor=lambda: None,
        _tailnet_service=SimpleNamespace(read_device_identity=lambda: None, status=status),
    )
    with pytest.raises(ForwardingSidecarError) as failure:
        start_before_transport(app, listen=(), connect=())
    assert failure.value.code == "AUTHORITY_UNREACHABLE"
