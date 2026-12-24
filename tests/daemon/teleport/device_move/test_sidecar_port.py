"""The move key uses its own purpose and never reaches a sidecar that lacks it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.tailnet.sidecar.keys import DeviceKeys
from mobe.core.edge.adapters.teleport import DeviceMoves
from mobe.core.runtime.ports.interface import DeviceRosters, MoveRefusal, MoveRefused
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire

from .support import ALICE, DESKTOP, LAPTOP, OPERATION, KeyBox, device, roster


@pytest.mark.parametrize(("method", "op"), [("seal_move_key", "dm-seal"), ("open_move_key", "dm-open")])
def test_the_purpose_is_fixed(method, op) -> None:
    calls = []

    def membership_request(name, params, *, timeout=None):
        calls.append((name, params))
        return {"ok": True}

    keys = DeviceKeys(SimpleNamespace(), get_supervisor=lambda: SimpleNamespace(membership_request=membership_request))
    assert getattr(keys, method)({"tailnetId": "net", "purpose": "body"}, deadline=1.0) == {"ok": True}
    assert calls == [(op, {"tailnetId": "net", "purpose": "device-move"})]


@pytest.mark.parametrize("op", ["dm-seal", "dm-open"])
def test_an_old_sidecar_is_not_asked(monkeypatch, op) -> None:
    client = fake_wire(monkeypatch, [])
    sent = []
    send = client._send
    client._send = lambda request: (sent.append(request), send(request))
    with pytest.raises(ForwardingSidecarError) as caught:
        client.membership_request(op, {"tailnetId": "net", "purpose": "device-move"})
    assert caught.value.code == "PEER_UPGRADE_REQUIRED" and sent == []
    assert client.membership_request(op, {"tailnetId": "net", "purpose": "body"}) == {"ok": True}
    client._device_move_capable = True
    assert client.membership_request(op, {"tailnetId": "net", "purpose": "device-move"}) == {"ok": True}
    assert len(sent) == 2


def test_an_old_sidecar_is_named_as_the_reason(monkeypatch) -> None:
    client = fake_wire(monkeypatch, [])
    keys = DeviceKeys(SimpleNamespace(), get_supervisor=lambda: client)
    offer, _source = device(LAPTOP, KeyBox()).offer(OPERATION, DESKTOP)

    def moves(name):
        return DeviceMoves(lambda space_id=None: DeviceRosters(ALICE, name, True, True, (roster(),)), keys)

    for action in (lambda: moves(LAPTOP).offer(OPERATION, DESKTOP), lambda: moves(DESKTOP).accept(OPERATION, offer)):
        with pytest.raises(MoveRefused) as caught:
            action()
        assert caught.value.reason is MoveRefusal.UPGRADE_NEEDED
