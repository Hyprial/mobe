"""Real pairing, isolation and participant checks for the daemon's feed endpoint."""

from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.approval import owner_pairing
from mobe.core.app.composition.owner_devices import ServingOwnerDevices
from mobe.core.runtime.ports.interface import HandoffError
from tests.daemon.cells.user.devices import test_receiver_operator as operator

from tests.daemon.feed.test_device_exchange import Wire

approved_homes = operator.devices


def test_listener_serves_confirmed_pair_without_a_push_receiver(request):
    devices = request.getfixturevalue("approved_homes")
    a, first = devices(operator.PHONE)
    b, second = devices(operator.LAPTOP)
    wire = Wire()
    keys = SimpleNamespace(prefix="test", encode_identity=str)
    initial = ServingOwnerDevices(a, wire, keys)
    joiner = ServingOwnerDevices(b, wire, keys)
    try:
        initial.restore_feed()
        assert not wire.handlers
        record = operator.pair(a, first, second)
        owner_pairing(b, "join", {**record, "loginGeneration": 1})
        initial.restore_feed()
        joiner.restore_feed()
        assert len(wire.handlers) == 2
        initial.feed_reads.channel.read = lambda peer: [{"items": []}]
        assert joiner.feed_reads.channel.pull(operator.PHONE) == [{"items": []}]
        assert initial.listener is None and joiner.listener is None
    finally:
        initial.close()
        joiner.close()
    assert wire.handlers == {}


def test_org_requires_current_roster_and_matching_device_keys():
    from mobe.core.app.composition.feed_recovery.admission import matches

    row = SimpleNamespace(owner="alice", device_uid="abc", device_id="other",
                          client_public="master", server_public="public")
    view = {"members": [{"deviceId": "other", "uid": "u.owner", "owner": "alice", "masterPublic": "master", "serverPublic": "public"}]}
    assert matches([row], view, "d.abc", "u.owner")
    assert not matches([row], view, "d.abc", "u.wrong")
    assert not matches([row], view, "d.other", "u.owner")
    row.server_public = "changed"
    assert not matches([row], view, "d.abc", "u.owner")
    with pytest.raises(HandoffError):
        matches([row, row], view, "d.abc", "u.owner")


def test_catalog_is_owner_only_and_does_not_change_list():
    from mobe.core.edge.api.request_catalog.feed.blocks import SPECS

    methods = {spec.name: spec for spec in SPECS}
    assert methods["feed.blocks.recover"].audience == ("local-operator",)
    assert not methods["feed.blocks.recover"].mutates
    assert "state" not in methods["feed.blocks.list"].result_schema["properties"]


def test_organization_read_reuses_daemon_quarantine(monkeypatch):
    from mobe.core.app.composition.feed_recovery import admission

    cache = object()
    fs = object()
    placement = SimpleNamespace(org_spaces=lambda: {"team": SimpleNamespace(space_id="team-space")},
                                read_fs=lambda: fs)
    app = SimpleNamespace(_conversation_placement=placement, mobe_home=None,
                          _bound_inbox_uid=lambda: "alice", _org_directory_quarantine=cache)
    seen = []

    def store(facade, *, invalid_devices=None):
        seen.append((facade, invalid_devices))
        return SimpleNamespace(scan_devices=lambda org: ([], {}))

    monkeypatch.setattr(admission, "OrgFsDirectoryStore", store)
    monkeypatch.setattr(admission, "verified_roster", lambda *_: {"members": []})
    monkeypatch.setattr(admission, "read_device_record", lambda _: SimpleNamespace(device_uid="local"))
    assert not admission.admitted(app, "team", "d.other")
    assert seen == [(fs, cache)]


@pytest.mark.parametrize("found,complete,asks,answer", [
    (True, False, 0, True), (False, True, 0, False), (False, False, 1, False),
])
def test_organization_read_asks_the_managing_device_only_for_unknown_devices(monkeypatch, found, complete, asks, answer):
    from mobe.core.app.composition.feed_recovery import admission

    def device(name):
        return SimpleNamespace(device_uid=name, device_id=name, owner="alice", client_public=name + "/m",
                               server_public=name + "/s")

    def member(name):
        return {"uid": "alice", "deviceId": name, "owner": "alice", "masterPublic": name + "/m", "serverPublic": name + "/s"}

    placement = SimpleNamespace(org_spaces=lambda: {"team": SimpleNamespace(space_id="team-space")}, read_fs=object)
    app = SimpleNamespace(_conversation_placement=placement, mobe_home=None, _bound_inbox_uid=lambda: "alice",
                          _org_directory_quarantine=None)
    fetched = []
    listed = {"members": [member("local"), *([member("other")] if found else [])], "complete": complete}
    monkeypatch.setattr(admission, "OrgFsDirectoryStore", lambda *_args, **_options: SimpleNamespace(
        scan_devices=lambda _org: ([device("local"), device("other")], {}),
    ))
    monkeypatch.setattr(admission, "listed_roster", lambda *_: listed)
    monkeypatch.setattr(admission, "verified_roster", lambda *_: fetched.append(1) or {"members": [member("local")]})
    monkeypatch.setattr(admission, "read_device_record", lambda _: SimpleNamespace(device_uid="local"))
    assert admission.admitted(app, "team", "d.other") is answer
    assert len(fetched) == asks
