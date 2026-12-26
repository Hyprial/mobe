"""The device list is signed through one narrow function and only when a test turns the list on."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.core.app.composition.cell_delivery.owner import roster_signer, sign_roster_rows
from mobe.core.app.composition.tailnet import build_tailnet_service
from mobe.core.domain.cells.kinds.org.signed_roster import SignedRosterError, encode_row, verify_row
from mobe.core.edge.services.tailnet.sidecar.rpc import SidecarRpc
from mobe.identity import UserKey

SHARED = json.loads(
    (Path(__file__).resolve().parents[4] / "contract/fixtures/signed-roster/rows.json").read_text(encoding="utf-8")
)
ROW = SHARED["rows"]["first"]["row"]


def test_a_row_for_this_device_verifies(daemon):
    daemon.store.ensure()
    signer = roster_signer(daemon.app)
    assert signer == daemon.record()["public_key"]
    raw = encode_row(ROW | {"signer": signer})
    [signature] = sign_roster_rows(daemon.app, [raw])
    assert verify_row(raw, signature, [signer], ROW["org"])["device"] == ROW["device"]


@pytest.mark.parametrize("raw", [b"", b"{}", b"mobe-group-entry-v1\0x", SHARED["rows"]["first"]["raw"].encode()])
def test_nothing_but_a_row_that_names_this_key_is_signed(daemon, raw):
    daemon.store.ensure()
    with pytest.raises(SignedRosterError):
        sign_roster_rows(daemon.app, [raw])


def test_a_held_lock_answers_try_again(daemon):
    daemon.store.ensure()
    daemon.lock.acquire(0.0)
    with pytest.raises(UserKey.Busy):
        roster_signer(daemon.app)


def test_the_list_is_off_and_only_the_parameter_turns_it_on(daemon, monkeypatch):
    calls = []
    request = SidecarRpc.request
    monkeypatch.setattr(
        SidecarRpc, "request", lambda self, op, *args, **kwargs: calls.append(op) or request(self, op, *args, **kwargs),
    )
    daemon.app._require_tailnet_service()
    daemon.app._run_org_maintenance()
    assert getattr(daemon.app, "_signed_roster", None) is None
    assert not [op for op in calls if op.startswith("signed-roster")]

    build_tailnet_service(daemon.app, signed_roster=True)
    ran = []
    monkeypatch.setattr(daemon.app._signed_roster, "run", lambda: ran.append(True))
    daemon.app._run_org_maintenance()
    assert ran == [True]
