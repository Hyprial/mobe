"""Only two independently confirmed homes can repair direct Agent history."""

from contextlib import contextmanager
from dataclasses import replace
import json

import pytest

from mobe.core.app.application.messaging.direct_users import owner
from mobe.core.app.composition.cell_delivery import approval
from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DevicePairing, DeviceRegistry
from mobe.core.domain.cells.kinds.user.user_key import crypto
from mobe.core.domain.cells.ports import CellIdentity
from tests.daemon.cells.user.devices.test_device_pairing import pins
from tests.daemon.transport.owner.test_history_records import AGENT, DOC, OWNER, USER, doc, entry, make_home, record
from tests.daemon.transport.owner.test_return import homes as homes


@pytest.fixture
def devices(homes, monkeypatch):
    a, b, bus = homes
    identity = CellIdentity(USER, a.user_issuer, OWNER, True)
    for app in a, b:
        app.keys = crypto.generate()
        app.home = make_home(app.state_dir)
        app._conversation_recorder = app.home.recorder
    events = [DeviceEvent.sign(identity, x.node_id, 1, "active", *x.keys) for x in (a, b)]
    proposal = DevicePairing.propose(identity, a.node_id, a.keys, events)
    a.pair = pins(a.state_dir / "pin", identity).confirm(
        proposal.wire(), proposal.fingerprint, local_device=a.node_id, keys=a.keys,
    )
    b.pair = pins(b.state_dir / "pin", identity).join(a.pair.wire(), a.pair.fingerprint)
    for app in a, b:
        app.events = list(events)

    @contextmanager
    def roster(app, generation):
        if app.pair is None or not app.auth or generation != app.generation:
            raise ValueError("unconfirmed device")
        yield app.pair, DeviceRegistry(identity, app.events, pairing=app.pair)

    monkeypatch.setattr(approval, "confirmed_roster", roster)
    monkeypatch.setattr(approval, "local_signing_identity", lambda app: (app.node_id, app.keys))
    try:
        yield a, b, bus
    finally:
        for app in a, b:
            app.home.recorder.close()
            assert app.home.fs.close_effects()


def test_four_messages_recovered_from_mixed_sources_once_and_without_dispatch(devices):
    a, b, bus = devices
    rows = [entry(1), entry(2, author=USER, recipient=AGENT, via="operator"), entry(3), entry(4)]
    for item in rows:
        record(a.home, item)
    for item in rows[1:3]:
        record(b.home, item)
    before = doc(b.home)
    a.exchange.sync()
    assert list(sorted(doc(b.home))) == [row.message_id for row in rows]
    assert all(doc(b.home)[mid] == item for mid, item in before.items())
    assert all(not b._inbox.has_received(row.message_id) for row in rows)
    assert not b._inbox.pending_messages(USER)
    assert not b._inbox.pending_messages(AGENT)
    assert not any(raw in frame for frame in bus.frames for raw in (USER.encode(), AGENT.encode(), b"original"))
    count = len(bus.frames)
    assert count > 0
    a.exchange.close()
    a.exchange = owner.OwnerExchange(a.dm)
    a.exchange.sync()
    b.exchange.sync()
    assert len(bus.frames) == count
    assert b.home.commits == [DOC] * 4


def test_offline_then_lost_receipt_retries_without_repeating_content(devices):
    a, b, bus = devices
    record(a.home, entry(1))
    bus.offline = True
    a.exchange.sync()
    assert not b.home.commits
    bus.offline = False
    bus.drop = True
    a.exchange.sync()
    assert b.home.commits == [DOC]
    bus.drop = False
    a.exchange.close()
    a.exchange = owner.OwnerExchange(a.dm)
    a.exchange.sync()
    assert len(bus.frames) == 4
    record(a.home, entry(2))
    a.exchange.sync()
    assert len(bus.frames) == 6
    assert b.home.commits == [DOC, DOC]
    assert sorted(doc(b.home)) == ["sample-1", "sample-2"]


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("change", ["unpaired", "withdrawn", "wrong-key", "logged-out", "not-in-org", "unpublished"])
def test_both_homes_must_currently_approve_the_sender_and_route(devices, side, change):
    a, b, bus = devices
    record(a.home, entry(1))
    target = devices[side]
    if change == "unpaired":
        target.pair = None
    elif change == "withdrawn":
        target.events.append(DeviceEvent.sign(
            CellIdentity(USER, a.user_issuer, OWNER, True), b.node_id, 2, "revoked", *b.keys,
        ))
    elif change == "wrong-key":
        target.keys = crypto.generate()
    elif change == "logged-out":
        target.auth = False
    elif change == "not-in-org":
        target.routes = ()
    else:
        target._published_chat_directory = lambda: {"targets": []}
    a.exchange.sync()
    assert not b.home.commits
    if side == 0 or change != "unpublished":
        assert len(bus.frames) < 2


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("change", ["unpaired", "relogin", "not-in-org", "unpublished"])
def test_stale_grant_never_authorizes_a_write(devices, side, change):
    a, b, bus = devices
    record(a.home, entry(1))
    target = devices[side]

    def remove(_):
        if change == "unpaired":
            target.pair = None
        elif change == "relogin":
            target.generation += 1
        elif change == "not-in-org":
            target.routes = ()
        else:
            target._published_chat_directory = lambda: {"targets": []}
        bus.on_response = None

    bus.on_response = remove
    a.exchange.sync()
    assert bus.frames
    assert not b.home.commits


@pytest.mark.parametrize("change", ["proof", "token", "payload", "replay", "purpose"])
def test_history_rejects_changed_or_repeated_proofs(devices, monkeypatch, change):
    a, b, _ = devices
    record(a.home, entry(1))
    original = a.exchange._ask
    sent = []

    def tamper(link, request):
        request = json.loads(json.dumps(request))
        if "body" in request:
            sent.append((link, request))
            if change == "payload":
                request["body"]["messageId"] = "replacement"
            if change == "token":
                request["grant"]["token"] = "x" * 64
        else:
            if change == "proof":
                request["proof"]["signature"] = ""
            if change == "purpose":
                request["offer"]["purpose"] = "return"
        return original(link, request)

    monkeypatch.setattr(a.exchange, "_ask", tamper)
    a.exchange.sync()
    if change == "replay":
        assert b.home.commits == [DOC]
        with pytest.raises(ValueError):
            original(*sent[0])
        assert b.home.commits == [DOC]
    else:
        assert not b.home.commits
        assert bool(sent) == (change in ("payload", "token"))


def test_invalid_record_does_not_hide_a_later_valid_record(devices):
    a, b, _ = devices
    record(a.home, entry(1))
    record(b.home, entry(1, text="conflict"))
    record(a.home, entry(2))
    before = doc(b.home)["sample-1"]
    a.exchange.sync()
    assert doc(b.home)["sample-1"] == before
    assert doc(b.home)["sample-2"]["source"] == "owner-history"


def test_unpublished_rows_are_reconsidered_on_publication_and_only_for_their_org(devices):
    a, b, bus = devices
    record(a.home, entry(1))
    previous = a._published_chat_directory
    a._published_chat_directory = lambda: {"targets": []}
    a.exchange.sync()
    assert not b.home.commits and not bus.frames
    a._published_chat_directory = previous
    a.routes = (replace(a.routes[0], org="unrelated"), a.routes[0])
    a.exchange.sync()
    assert b.home.commits == [DOC]


def test_long_recovery_skips_confirmed_rows_behind_a_conflict_after_restart(devices):
    a, b, bus = devices
    record(b.home, entry(1, text="conflict"))
    for pos in range(1, 21):
        record(a.home, entry(pos))
    a.exchange.sync()
    assert len(doc(b.home)) == 16
    a.exchange.sync()
    assert len(doc(b.home)) == 20
    a.exchange.close()
    a.exchange = owner.OwnerExchange(a.dm)
    before = len(bus.frames)
    a.exchange.sync()
    a.exchange.sync()
    assert len(bus.frames) == before + 2
    assert len(b.home.commits) == 20


def test_history_uses_a_single_directory_view_to_select_each_set(devices, monkeypatch):
    a, b, _ = devices
    record(a.home, entry(1))
    calls = []
    previous = a._published_chat_directory

    def load():
        calls.append(True)
        agent = previous()["targets"][0]
        others = [{**agent, "targetUri": f"agent:other:lost:{i}", "agentId": f"other-{i}"} for i in range(32)]
        return {"targets": [agent, *others]}

    monkeypatch.setattr(a, "_published_chat_directory", load)
    a.exchange.sync()
    assert len(calls) <= 2
    assert b.home.commits == [DOC]


def test_older_return_only_endpoint_cannot_get_a_history_body(devices, monkeypatch):
    a, b, _ = devices
    record(a.home, entry(1))
    seen = []

    def old(link, request):
        seen.append(set(request))
        return {"offer": request["offer"], "token": "b" * 64}

    monkeypatch.setattr(b.exchange, "_handle", old)
    a.exchange.sync()
    assert seen == [{"offer", "proof"}]
    assert not b.home.commits


def test_unconfirmed_grant_proof_never_releases_body(devices, monkeypatch):
    a, b, bus = devices
    record(a.home, entry(1))
    original = b.exchange._handle

    def tamper(link, request):
        result = original(link, request)
        result["proof"]["signature"] = ""
        return result

    monkeypatch.setattr(b.exchange, "_handle", tamper)
    a.exchange.sync()
    assert len(bus.frames) == 1
    assert not b.home.commits


def test_revoked_after_first_commit_stops_the_page(devices):
    a, b, bus = devices
    for i in (1, 2):
        record(a.home, entry(i))

    def revoke(network):
        if len(network.frames) == 2:
            b.events.append(DeviceEvent.sign(
                CellIdentity(USER, a.user_issuer, OWNER, True), a.node_id, 2, "revoked", *a.keys,
            ))

    bus.on_response = revoke
    a.exchange.sync()
    a.exchange.sync()
    assert list(doc(b.home)) == ["sample-1"]
    assert b.home.commits == [DOC]


def test_transient_failure_retried_while_unrelated_arrivals_keep_the_tail_nonempty(devices, monkeypatch):
    a, b, _ = devices
    record(a.home, entry(1))

    def unavailable(*args):
        raise owner.RecordUnavailable("temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(b.home.recorder, "recover_owner_message", unavailable)
        a.exchange.sync()
        assert not b.home.commits
    for pos in range(2, 6):
        record(a.home, replace(entry(pos), message_class="system"))
        a.exchange.sync()
    assert b.home.commits == [DOC]
    assert sorted(doc(b.home)) == ["sample-1"]


def test_budget_includes_receiver_membership_lookups(devices, monkeypatch):
    a, b, bus = devices
    record(a.home, entry(1))
    original, routes = bus.query, owner.routes_for
    elapsed = 0
    times = []

    def timed_routes(app, **kwargs):
        nonlocal elapsed
        if app is b:
            elapsed += 2.1
        return routes(app, **kwargs)

    def timed_query(*args, **kwargs):
        start = elapsed
        answers = original(*args, **kwargs)
        times.append(elapsed - start)
        return answers if times[-1] < kwargs["timeout"] else []

    monkeypatch.setattr(owner, "routes_for", timed_routes)
    monkeypatch.setattr(bus, "query", timed_query)
    a.exchange.sync()
    assert len(times) == 2 and min(times) > 4
    assert b.home.commits == [DOC]
    a.exchange.sync()
    assert len(times) == 2


@pytest.mark.parametrize("side", [0, 1])
def test_shutdown_during_last_publication_read_prevents_commit(devices, side, monkeypatch):
    a, b, bus = devices
    record(a.home, entry(1))
    current = devices[side]
    read = current._published_chat_directory

    def stop_on_second():
        if len(bus.frames) == side + 1:
            current.exchange.stop.set()
        return read()

    monkeypatch.setattr(current, "_published_chat_directory", stop_on_second)
    a.exchange.sync()
    assert current.exchange.stop.is_set()
    assert not b.home.commits
    assert len(bus.frames) == side + 1


def test_permanent_first_conflict_does_not_starve_later_hole_with_a_live_tail(devices, monkeypatch):
    a, b, _ = devices
    record(b.home, entry(1, text="conflict"))
    for pos in range(1, 33):
        item = entry(pos)
        record(a.home, item if pos in (1, 17) else replace(item, message_class="system"))

    def unavailable(*args):
        raise owner.RecordUnavailable("temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(b.home.recorder, "recover_owner_message", unavailable)
        a.exchange.sync()
        a.exchange.sync()
    assert list(doc(b.home)) == ["sample-1"]
    for pos in range(33, 39):
        record(a.home, replace(entry(pos), message_class="system"))
        a.exchange.sync()
    assert set(doc(b.home)) == {"sample-1", "sample-17"}
    assert len(b.home.commits) == 2


def shared_paths(app):
    route, = app.routes
    other = dict(route.view, spaceId="alternate-space", tailnetId="alternate-network")
    app.routes = (route, replace(route, org="other", view=other))
    directory = app._published_chat_directory()
    directory["targets"][0]["orgs"].append("other")
    app._published_chat_directory = lambda: directory


def test_same_approved_peer_and_publication_advance_once_across_two_organizations(devices):
    a, b, bus = devices
    shared_paths(a)
    shared_paths(b)
    for i in range(1, 5):
        record(a.home, entry(i))
    a.exchange.sync()
    assert len(b.home.commits) == 4
    assert len(bus.frames) == 8
    a.exchange.close()
    a.exchange = owner.OwnerExchange(a.dm)
    a.routes = a.routes[1:]
    b.routes = b.routes[1:]
    record(a.home, entry(5))
    a.exchange.sync()
    assert len(bus.frames) == 10
    assert len(b.home.commits) == 5


def test_unconfirmed_route_cannot_suppress_a_second_published_path(devices):
    a, b, bus = devices
    shared_paths(a)
    shared_paths(b)
    b._published_chat_directory()["targets"][0]["orgs"] = ["other"]
    record(a.home, entry(1))
    a.exchange.sync()
    assert len(bus.frames) == 3
    assert b.home.commits == [DOC]
    a.exchange.sync()
    assert len(bus.frames) == 3


def test_repeat_packet_rereads_only_matched_space_and_rejects_disappearing_membership(devices, monkeypatch):
    a, b, _ = devices
    shared_paths(a)
    shared_paths(b)
    b.routes = tuple(reversed(b.routes))
    looked_up = []

    def routes(app, *, owner_devices, space_id=None, form="send"):
        if app is b:
            looked_up.append(space_id)
        return (r for r in app.routes if space_id is None or r.view["spaceId"] == space_id)

    monkeypatch.setattr(owner, "routes_for", routes)
    a.routes = a.routes[:1]
    record(a.home, entry(1))
    a.exchange.sync()
    assert b.home.commits == [DOC]
    assert looked_up.count(None) == 1
    looked_up.clear()
    b.routes = b.routes[:1]
    record(a.home, entry(2))
    a.exchange.sync()
    assert looked_up == ["space"]
    assert b.home.commits == [DOC]


def test_incomplete_first_directory_does_not_mask_the_requested_route(devices, monkeypatch):
    a, b, bus = devices
    shared_paths(b)
    b.routes = tuple(reversed(b.routes))

    def available_devices(app, org):
        return () if org == "other" else tuple(app.directory)

    monkeypatch.setattr(owner, "owner_devices", available_devices)
    record(a.home, entry(1))
    a.exchange.sync()
    assert len(bus.frames) == 2
    assert b.home.commits == [DOC]
    b.routes = b.routes[:1]
    record(a.home, entry(2))
    a.exchange.sync()
    assert b.home.commits == [DOC]
