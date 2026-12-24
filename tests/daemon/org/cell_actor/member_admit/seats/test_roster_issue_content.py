"""From the managing device's own records to rows that verify."""

from types import SimpleNamespace

from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_UID
from tests.daemon.org.signed_roster.roster_sidecar import RosterSidecar, public, signed_rosters, table

from ..test_member_admit_callback import BOB_UID
from . import test_roster_content as content_tests

authority = content_tests.authority


def _signing(device):
    return {"deviceId": device, "deviceUid": device.encode().hex().rjust(32, "0"), "publicKey": public(device)}


def test_the_real_content_becomes_verifiable_rows(authority):
    app, root, _, query = authority
    sidecar, state = RosterSidecar(root), SimpleNamespace(removed=())

    def request(op, params, *, deadline=None):
        if op != "org-roster-evidence":
            return sidecar(op, params)
        signing = [name for name in (app.node_id, "node-b") if name not in state.removed]
        reply = content_tests._evidence(app, root, query, removed=state.removed, signing=())
        return reply | {"signingKeys": [_signing(name) for name in signing]}

    app._tailnet_service._rpc.request = request
    app._tailnet_service.status = lambda *_a, **_k: SimpleNamespace(tailnets=(table(root),))
    rosters = signed_rosters(app)
    rosters.run(now=100.0)
    rows = sidecar.read()
    assert {name: (row["uid"], row["state"], row["spaces"]) for name, row in rows.items()} == {
        app.node_id: (f"u.{ALICE_UID}", "active", [root]), "node-b": (BOB_UID, "active", [root]),
    }
    assert rows["node-b"]["signingPublic"] == public("node-b")
    rosters.run(now=200.0)
    assert len(sidecar.puts) == 1

    query["grants"].clear()
    state.removed = ("node-b",)
    rosters.run(now=300.0)
    after = sidecar.read()["node-b"]
    assert (after["state"], after["uid"], after["n"]) == ("device-removed", BOB_UID, 2)
    assert after["masterPublic"] == rows["node-b"]["masterPublic"]
