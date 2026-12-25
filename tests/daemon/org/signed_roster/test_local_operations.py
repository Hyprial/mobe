"""The two local operations agree with the examples beside the sidecar contract."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.tailnet.sidecar import SidecarRpc, put_signed_roster, read_signed_roster
from tests.daemon.forwarding.membership.budgets.test_timeouts import fake_wire

GOLDEN = Path(__file__).resolve().parents[4] / "contract/sidecar-tailcat/golden/signed-roster.jsonl"
FRAMES = [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines()]


def _requests(op):
    return [frame["params"] for frame in FRAMES if frame["op"] == op and "params" in frame]


def _answers(op):
    return [frame["data"] for frame in FRAMES if frame["op"] == op and "data" in frame]


def _rpc(*answers):
    calls, replies = [], list(answers)

    def call(op, params, *, timeout=None):
        calls.append((op, params))
        return replies.pop(0)

    return SidecarRpc(rpc=call), calls


def test_requests_have_the_form_of_the_examples():
    done = {"tailnetId": "root", "digest": "0" * 64, "refused": []}
    rpc, calls = _rpc(done, done)
    put_signed_roster(rpc, "root", 1.0, signer=None, rows=())
    [signed] = [item for item in _requests("signed-roster-put") if item["rows"]]
    rows = [tuple(base64.b64decode(row[name]) for name in ("raw", "signature")) for row in signed["rows"]]
    put_signed_roster(rpc, "root", 1.0, signer=signed["signer"], rows=rows)
    assert [params for _, params in calls] == [{"tailnetId": "root", "rows": []}, signed]
    assert calls[0][1] in _requests("signed-roster-put")

    [begun] = [item for item in _requests("signed-roster-put") if "first" in item]
    changes = [tuple(base64.b64decode(item[name]) for name in ("raw", "signature")) for item in begun["changes"]]
    rpc, calls = _rpc(done)
    put_signed_roster(rpc, "root", 1.0, signer=begun["signer"], rows=(), changes=changes, first=True)
    assert calls[0][1] == begun


def test_answers_are_read_as_in_the_examples():
    for answer in _answers("signed-roster-get"):
        rows = [base64.b64decode(row["raw"]) for row in answer["rows"]]
        rpc, calls = _rpc(answer, answer | {"rows": [], "next": ""})
        view = read_signed_roster(rpc, "root", 1.0)
        assert (view.signer, view.rows, view.source) == (answer["signer"], tuple(rows), answer.get("source", ""))
        assert (view.waiting, view.voided) == (answer.get("waiting", False), tuple(answer.get("voided", ())))
        assert view.held == tuple((item["deviceId"], item["signedBy"]) for item in answer.get("held", ()))
        assert [raw for raw, _ in view.changes] == [base64.b64decode(item["raw"]) for item in answer.get("changes", ())]
        assert calls[0][1] in _requests("signed-roster-get")
    [refused] = _answers("signed-roster-put")
    with pytest.raises(ForwardingSidecarError):
        put_signed_roster(_rpc(refused)[0], "root", 1.0, signer="x", rows=())


@pytest.mark.parametrize("op", ["signed-roster-get", "signed-roster-put"])
def test_the_wire_sends_them_only_to_a_sidecar_that_announced_them(monkeypatch, op):
    client = fake_wire(monkeypatch, [])
    with pytest.raises(ForwardingSidecarError) as caught:
        client.membership_request(op, {"tailnetId": "root"})
    assert caught.value.code == "PEER_UPGRADE_REQUIRED"
    client._signed_roster_capable = True
    assert client.membership_request(op, {"tailnetId": "root"}) == {"ok": True}
