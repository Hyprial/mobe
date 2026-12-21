"""One real daemon application over a synthetic, signed-in home and a recorded sidecar."""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.tailnet.sidecar.rpc import SidecarRpc
from mobe.identity import DeviceRecord, UserKey, machine_fingerprint, write_device_record
from mobe.kernel import ProcessFileLock, atomic_json_write

OWNER = "alice@test.invalid"
SUBJECT = "test-sub"
UID = UUID("12345678-1234-4234-8234-123456789abc").hex


class Sidecar:
    """Record each key command; ``failure`` is raised instead of an answer."""

    def __init__(self) -> None:
        self.failure: Exception | None = None
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, op, params, *, timeout=None):
        if op != "signing-key-set":
            raise ForwardingSidecarError("not in this test", code="MEMBERSHIP_NOT_INITIALIZED")
        self.calls.append((op, params))
        if self.failure is not None:
            raise self.failure
        return dict(params)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_PEER_DISCOVERY", "0")
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    atomic_json_write(home / "settings.json", {
        "owner": OWNER, "identityMode": "oidc", "identityIssuer": "https://issuer.example.test",
        "userId": SUBJECT,
    })
    write_device_record(home, DeviceRecord(
        "test-node", OWNER, "nodekey:server", "nodekey:client", device_uid=UID, name="synthetic-device",
    ))
    app = DaemonApplication(
        state_dir=tmp_path / "state", socket_path=tmp_path / "state/daemon.sock", node_id="test-node",
        mobe_home=home, owner=OWNER, user_id=SUBJECT, **daemon_dependencies(),
    )
    sidecar, log = Sidecar(), []
    app._tailnet_service._rpc = SidecarRpc(rpc=sidecar)
    monkeypatch.setattr(app, "_log", lambda level, component, event, **fields: log.append(event))
    store = UserKey.Store(state_dir=app.state_dir, owner=OWNER, subject=SUBJECT, device_uid=UID,
                          fingerprint=machine_fingerprint())
    lock = ProcessFileLock(store.root / ".lock")
    path = store.root / "key.json"
    try:
        yield SimpleNamespace(
            app=app, home=home, sidecar=sidecar, log=log, store=store, lock=lock, path=path,
            record=lambda: json.loads(path.read_text()),
        )
    finally:
        lock.release()
        app._close()
