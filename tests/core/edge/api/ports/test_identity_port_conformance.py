"""Runtime conformance tests for the edge.api identity port (#1357, #1414)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.messaging.status.views import _StatusViewsMixin
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import IdentityPort
from mobe.core.edge.api.request_catalog.identity.binding import whoami
from mobe.core.edge.api.request_catalog.identity.binding import device
from tests.support.application_port import FakeIdentityPort

_OWNERS = {
    "identity_whoami": (_StatusViewsMixin, "_ipc_identity_whoami"),
    "admit_owner_device": (_WiringServicesMixin, "_admit_owner_device"),
    "local_owner_device_state": (_WiringServicesMixin, "_local_owner_device_state"),
    "owner_device_pairing": (_WiringServicesMixin, "_owner_pairing"),
    "owner_device_receiver": (_WiringServicesMixin, "_owner_receiver"),
}


def test_daemon_application_satisfies_the_identity_port(tmp_path: Path) -> None:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-port-check",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )
    try:
        assert isinstance(app, IdentityPort)
    finally:
        app._close()
        app._close_home_lease()


@pytest.mark.parametrize("name", sorted(_OWNERS))
def test_the_port_member_is_the_existing_producer(name: str) -> None:
    owner, old_name = _OWNERS[name]
    assert getattr(DaemonApplication, name) is getattr(owner, name)
    assert not hasattr(DaemonApplication, old_name)


def test_fake_base_satisfies_the_port_and_names_the_missing_method() -> None:
    fake = FakeIdentityPort()
    assert isinstance(fake, IdentityPort)
    for name, args, kwargs in (
        ("identity_whoami", ({},), {}),
        ("admit_owner_device", ({}, "ipc"), {}),
        ("local_owner_device_state", ({},), {"refresh_after_write": True}),
        ("owner_device_pairing", ("propose", {}), {}),
        ("owner_device_receiver", ("vote", {}), {}),
    ):
        with pytest.raises(NotImplementedError, match=name):
            getattr(fake, name)(*args, **kwargs)


class _Recorder(FakeIdentityPort):
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def identity_whoami(self, params):
        self.calls.append(("identity_whoami", params))
        return "whoami"

    def admit_owner_device(self, params, origin):
        self.calls.append(("admit_owner_device", params, origin))

    def local_owner_device_state(self, params, *, refresh_after_write):
        self.calls.append(("local_owner_device_state", params, refresh_after_write))
        return "state"

    def owner_device_pairing(self, action, params):
        self.calls.append(("owner_device_pairing", action, params))
        return "pairing"

    def owner_device_receiver(self, action, params):
        self.calls.append(("owner_device_receiver", action, params))
        return "receiver"


def test_whoami_passes_a_copy_of_the_params() -> None:
    port, params = _Recorder(), {"a": 1}
    assert whoami(port, params) == "whoami"
    ((name, passed),) = port.calls
    assert name == "identity_whoami" and passed == params and passed is not params


def test_device_handlers_only_call_the_port() -> None:
    port, params = _Recorder(), {"device": "d." + "0" * 32}
    assert device.admit(port, params, trusted_message_origin="ipc") is None
    assert device.handle(port, params, mutates=True) == "state"
    assert device.handle(port, params, mutates=False) == "state"
    for spec, handler in (*device.PAIRING_BINDINGS, *device.RECEIVER_BINDINGS):
        expected = "pairing" if ".pairing." in spec.name else "receiver"
        assert handler(port, params) == expected
    assert [call[:-1] if call[0] == "admit_owner_device" else call for call in port.calls] == [
        ("admit_owner_device", params),
        ("local_owner_device_state", params, True),
        ("local_owner_device_state", params, False),
        ("owner_device_pairing", "propose", params),
        ("owner_device_pairing", "confirm", params),
        ("owner_device_pairing", "join", params),
        ("owner_device_receiver", "vote", params),
        ("owner_device_receiver", "select", params),
    ]
    assert port.calls[0][2] == "ipc"
    assert all(call[-1] is params for call in port.calls[3:])
