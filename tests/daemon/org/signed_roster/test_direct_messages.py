# Decision record (direct messages by the signed device list, 2026-12-25, #2972):
# - ``World`` is one organization with the managing device "a" and members "b", "c" and
#   further ones. Each app runs the real reading of the local list, the real check of a
#   fetched roster and the real sealed exchange. Only the sidecar answers, the seats in
#   the directory and this device's own record are given.
# - ``asked`` counts the requests to the managing device. ``proven`` holds the pairs
#   (reader, other) in which the reader has the other's proof, as the sidecar reports it.
# - An old device has no reader for the list, so it only knows the fetched form.
# - ``partly`` is an organization in which "b" uses the list towards "a" and "c" and the
#   fetched roster towards "d".
"""Which roster a direct message relies on, and what it needs from the managing device."""

from contextlib import ExitStack, closing
from dataclasses import replace
from functools import partial
import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging import direct_users
from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups.remote.channel import GroupChannel
from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.reconciliation import dm_roster
from mobe.core.domain.cells.kinds.org.signed_roster import encode_row
from mobe.core.domain.messaging.inbox import InboxService, MemoryDeliveryTransport
from mobe.core.edge.adapters.transport.transport import KeySpace
from mobe.core.runtime.ports import MemberRecord, TailnetError, TailnetRow
from mobe.kernel import DaemonRequestError
from tests.daemon.transport.inbox.test_direct_peer import Box, Bus
from tests.daemon.transport.inbox.test_user_direct import question

from .roster_sidecar import public

SPACE = "space"
GROUP = "g." + "a" * 26


def node(label):
    return "nodekey:" + hashlib.sha256(b"direct/" + label.encode()).hexdigest()


def uid(name):
    return "u.ou_" + name * 32


class Service:
    """What the sidecar of one device answers."""

    def __init__(self, world, name):
        self.world, self.name = world, name

    def bind(self, scope):
        return scope

    def authority_pin(self, target):
        return "a"

    def status(self, target):
        world, name = self.world, self.name
        removed = {other for other, row in world.rows.items() if row["state"] != "active"}
        listed = [] if name in removed else sorted(
            other for reader, other in world.proven if reader == name and other not in removed and other in world.members
        )
        manages = name == "a"
        ready = (manages or world.lease) and name not in removed
        return SimpleNamespace(tailnets=(TailnetRow(
            tailnet_id="net", role="authority" if manages else "member", revision=world.revision,
            authority_device_id="a", member_ready=ready, closed=False,
            lease_remaining_seconds=None if manages else 200 if world.lease else 0,
            code=None if ready else "MEMBERSHIP_LEASE_EXPIRED",
            members=tuple(MemberRecord(
                owner=world.owner(other), device_id=other, master_public=node(other + "/m"), server_public=node(other + "/s"),
                address="", state="active", revision=1,
            ) for other in world.members),
            listed_device_ids=tuple(listed), removed_device_ids=tuple(sorted(removed)),
        ),))

    def read_signed_roster(self, target, deadline):
        return public("owner-1"), tuple(encode_row(row) for row in self.world.rows.values())

    def fetch_dm_roster(self, target):
        world = self.world
        world.asked.append(self.name)
        if not world.manager:
            raise TailnetError("the managing device is off", code="AUTHORITY_UNREACHABLE")
        revision = hashlib.sha256(json.dumps([world.revision, sorted(world.members)]).encode()).hexdigest()
        return {
            "tailnetId": "net", "spaceId": SPACE, "authorityDeviceId": "a", "tailnetRevision": world.revision,
            "scopeRevision": "0" * 64, "revision": revision,
            "members": [{
                "uid": uid(world.owner(name)), "deviceId": name, "owner": world.owner(name), "masterPublic": node(name + "/m"),
                "serverPublic": node(name + "/s"), "state": "active", "revision": revision,
                "addedAt": "seat-" + world.owner(name), "aclAddedAt": "acl-" + world.owner(name),
            } for name in sorted(world.members)],
        }


class World:
    def __init__(self, tmp_path, cleanup):
        self.tmp_path, self.cleanup = tmp_path, cleanup
        self.bus, self.box = Bus(), Box()
        self.members, self.rows, self.apps = [], {}, {}
        self.proven, self.asked = set(), []
        self.owners, self.seatless = {}, set()
        self.manager, self.lease, self.revision = True, True, 1

    def owner(self, name):
        return self.owners.get(name, name)

    def join(self, *names):
        for name in names:
            self.members.append(name)
            self.revision += 1
            self.sign(name)
            app = SimpleNamespace(
                node_id=name, _signed_roster=object(), mobe_home=self.tmp_path / name, _device_keys=self.box, _tailnet_service=Service(self, name),
                _bound_inbox_uid=lambda name=name: uid(self.owner(name)),
                _presence=SimpleNamespace(raw_online_actors=lambda: list(self.members)),
                _inbox=InboxService(self.tmp_path / name, MemoryDeliveryTransport()),
                _require_orgfs_runtime=lambda: SimpleNamespace(facade=SimpleNamespace(
                    spaces=lambda: [SimpleNamespace(name="group-team", space_id=SPACE)],
                )),
            )
            app._dm_roster = partial(_ForwardingOpsMixin._dm_roster, app)
            app._listed_dm_roster = partial(_ForwardingOpsMixin._listed_dm_roster, app)
            app._direct_messages = peer.DirectMessages(app, self.bus, KeySpace())
            app._direct_messages.bind_receiver(app._inbox.receive)
            app._direct_messages.registration = self.bus.declare_query_handler(
                app._direct_messages._key(name), app._direct_messages._answer,
            )
            self.cleanup.enter_context(closing(app._inbox))
            self.apps[name] = app
        return [self.apps[name] for name in names]

    def sign(self, name, **changes):
        old = self.rows.get(name) or {
            "v": 1, "org": "net", "device": name, "uid": uid(self.owner(name)), "deviceUid": None, "signingPublic": None,
            "masterPublic": node(name + "/m"), "serverPublic": node(name + "/s"), "spaces": [SPACE],
            "state": "active", "join": 1, "n": 0, "signer": public("owner-1"),
        }
        self.rows[name] = old | {"n": old["n"] + 1} | changes

    def meet(self, *names):
        self.proven |= {(one, other) for one in names for other in names if one != other}

    def off(self, *, lease=False):
        self.manager, self.lease = False, lease

    def go_back(self, name):
        """The device runs the old version again; nobody noticed yet."""
        del self.apps[name]._listed_dm_roster
        self.proven = {pair for pair in self.proven if pair[0] != name}

    def notice(self, name):
        self.proven = {pair for pair in self.proven if pair[1] != name}

    def write(self, sender, recipient, message_id="q"):
        to = "user:" + uid(recipient)
        return replace(
            question(), message_id=message_id, sender="user:" + uid(sender), recipient=to,
            reply_device=peer.recipient_pin(self.apps[sender], to), created_at_ms=time.time_ns() // 1_000_000,
        )

    def send(self, message):
        return self.apps[message.sender[-1]]._direct_messages.deliver(message)

    def received(self, name):
        return [message.message_id for message in self.apps[name]._inbox.pending_messages("user:" + uid(name))]


@pytest.fixture
def world(tmp_path, monkeypatch):
    def chain(app, _home, _tailnet, _space, **_options):
        rows = [SimpleNamespace(principal="user:" + name, mode="rw", added_at="seat-" + name, added_by="user:a",
                                removed_at=None) for name in sorted(set(map(made.owner, made.members)) - made.seatless)]
        acl = [SimpleNamespace(**{**vars(row), "added_at": row.added_at.replace("seat", "acl")}) for row in rows]
        return [dm_roster._Directory(
            SimpleNamespace(rows=rows, owner="user:a", space_id=SPACE),
            SimpleNamespace(rows=acl, owner="user:a", space_id="acl"),
        )]

    monkeypatch.setattr(direct_users, "_admission_scope", lambda _fs, space: (space, "net", None))
    monkeypatch.setattr(dm_roster, "_chain", chain)
    monkeypatch.setattr(dm_roster, "_local", lambda app, _home: (app._bound_inbox_uid(), {
        "deviceId": app.node_id, "owner": made.owner(app.node_id), "masterPublic": node(app.node_id + "/m"),
        "serverPublic": node(app.node_id + "/s"),
    }))
    with ExitStack() as cleanup:
        made = World(tmp_path, cleanup)
        made.join("a", "b", "c")
        yield made


def revisions(world):
    return [json.loads(frame)["revision"] for frame in world.bus.frames]


def test_listed_direct_message_asks_nobody(world):
    world.meet("a", "b", "c")
    world.off()
    assert world.send(world.write("b", "c"))
    assert world.send(world.write("c", "b", "back"))
    assert (world.received("c"), world.received("b")) == (["q"], ["back"])
    assert len(set(revisions(world))) == 1
    assert world.asked == []


def test_without_the_list_every_message_uses_the_fetched_roster(world):
    assert world.send(world.write("b", "c"))
    assert world.received("c") == ["q"]
    assert {"b", "c"} <= set(world.asked)
    world.off(lease=True)
    with pytest.raises(DaemonRequestError):
        world.write("b", "c")


def test_third_device_does_not_change_the_pair(world):
    world.meet("a", "b", "c")
    first, second = world.write("b", "c", "first"), world.write("b", "c", "second")
    assert world.send(first)
    world.off()
    world.join("d")
    world.sign("a")
    world.sign("c", spaces=["another", SPACE])
    assert world.send(second)
    assert world.received("c") == ["first", "second"]
    assert len(set(revisions(world))) == 1
    assert world.asked == []


def test_the_switch_off_leaves_only_the_fetched_roster(world):
    world.meet("a", "b", "c")
    del world.apps["b"]._signed_roster, world.apps["c"]._signed_roster
    assert world.send(world.write("b", "c"))
    assert world.received("c") == ["q"]
    assert {"b", "c"} <= set(world.asked)
    world.manager = False
    with pytest.raises(DaemonRequestError):
        world.write("b", "c")


def test_a_new_place_in_the_organization_changes_the_pair(world):
    world.meet("a", "b", "c")
    assert world.send(world.write("b", "c", "first"))
    world.sign("c", join=2)
    assert world.send(world.write("b", "c", "second"))
    assert len(set(revisions(world))) == 2


def test_receiver_without_the_proof_yet(world):
    world.meet("a", "b", "c")
    world.proven.discard(("c", "b"))
    message = world.write("b", "c")
    world.off(lease=True)
    assert world.send(message)
    assert world.received("c") == ["q"]
    assert world.asked == []


def test_sender_without_the_proof_yet(world):
    world.meet("a", "b", "c")
    world.proven.discard(("b", "c"))
    message = world.write("b", "c")
    world.off(lease=True)
    assert not world.send(message)
    assert world.received("c") == []
    world.manager = True
    world.asked.clear()
    assert world.send(message)
    assert world.received("c") == ["q"]
    assert {"b", "c"} <= set(world.asked)


@pytest.mark.parametrize("manager", [True, False])
def test_refused_device_is_no_recipient(world, manager):
    world.meet("a", "b", "c")
    message = world.write("b", "c")
    world.manager = manager
    world.sign("c", state="device-removed", spaces=[])
    with pytest.raises(DaemonRequestError):
        world.write("b", "c", "later")
    assert not world.send(message)
    assert world.received("c") == []


def test_removed_device_is_not_heard(world):
    world.meet("a", "b", "c")
    message = world.write("b", "c")
    kept = dict(world.rows)
    status = Service.status
    world.sign("b", state="device-removed", spaces=[])

    def late(service, target):
        """The sender has not seen its own removal."""
        if service.name != "b":
            return status(service, target)
        now, world.rows = world.rows, kept
        try:
            return status(service, target)
        finally:
            world.rows = now

    world.apps["b"]._tailnet_service.status = partial(late, world.apps["b"]._tailnet_service)
    world.apps["b"]._tailnet_service.read_signed_roster = lambda *_: (
        public("owner-1"), tuple(encode_row(row) for row in kept.values()),
    )
    assert not world.send(message)
    assert len(world.bus.frames) == 1
    assert world.received("c") == []


def test_message_to_a_peer_that_went_back(world):
    world.meet("a", "b", "c")
    message = world.write("b", "c")
    world.go_back("c")
    assert not world.send(message)
    assert world.received("c") == []
    world.notice("c")
    assert world.send(message)
    assert world.received("c") == ["q"]
    pair, fetched = map(json.loads, world.bus.frames)
    assert pair["revision"] != fetched["revision"] and pair["ciphertext"] != fetched["ciphertext"]


def test_message_from_a_peer_that_went_back(world):
    world.meet("a", "b", "c")
    world.go_back("c")
    message = world.write("c", "b")
    world.off(lease=True)
    assert not world.send(message)
    assert world.received("b") == []
    world.manager = True
    assert world.send(message)
    assert world.received("b") == ["q"]


@pytest.fixture
def partly(world):
    world.join("d")
    world.meet("a", "b", "c")
    forms = {route.peer["deviceId"]: "pair" if route.view.get("pair") else "fetched"
             for route in peer.routes_for(world.apps["b"])}
    assert forms == {"a": "pair", "c": "pair", "d": "fetched"}
    return world


def test_receipt_of_an_unlisted_device_counts_beside_listed_ones(partly):
    assert partly.send(partly.write("b", "d"))
    assert partly.send(partly.write("d", "b", "back"))
    assert (partly.received("d"), partly.received("b")) == (["q"], ["back"])
    assert len(partly.bus.frames) == 2


def test_receipt_after_a_change_of_the_fetched_roster_does_not_count(partly):
    message, query = partly.write("b", "d"), partly.bus.query

    def changed(*args, **options):
        answers = query(*args, **options)
        partly.join("e")
        return answers

    partly.bus.query = changed
    assert not partly.send(message)
    assert partly.received("d") == ["q"]
    partly.bus.query = query
    assert partly.send(message)
    assert partly.received("d") == ["q"]


@pytest.mark.parametrize("change", [False, True])
def test_group_receipt_of_an_unlisted_device_beside_listed_ones(partly, change):
    accepted = []

    def receive(_route, cid, action, data):
        accepted.append((cid, action, data))
        return True

    channels = {name: GroupChannel(partly.apps[name]._direct_messages, receive) for name in ("b", "d")}
    [route] = [item for item in peer.routes_for(partly.apps["b"]) if item.peer["deviceId"] == "d"]
    query = partly.bus.query

    def changed(*args, **options):
        answers = query(*args, **options)
        partly.join("e")
        return answers

    if change:
        partly.bus.query = changed
    assert channels["b"].send(route, GROUP, "withdraw", []) is not change
    assert accepted == [(GROUP, "withdraw", [])]
    assert len(partly.bus.frames) == 1


def test_unlisted_device_does_not_disturb_the_listed_ones(world):
    world.join("d")
    world.meet("a", "b", "c")
    world.off()
    assert world.send(world.write("b", "c"))
    assert world.asked == []
    with pytest.raises(DaemonRequestError):
        world.write("b", "d")


@pytest.mark.parametrize("change", [{"uid": uid("b")}, {"uid": None}, {"spaces": []}, "no seat"])
def test_a_row_that_does_not_fit_leaves_out_only_its_own_device(world, change):
    world.join("d")
    world.meet("a", "b", "c", "d")
    if change == "no seat":
        world.seatless.add("d")
    else:
        world.sign("d", **change)
    world.off()
    if change == {"uid": uid("b")}:
        listed = dm_roster.read_listed_roster(world.apps["c"], "net", SPACE)
        assert [row["deviceId"] for row in listed["members"]] == ["c", "a"]
    assert world.send(world.write("a", "c"))
    assert world.asked == []
    with pytest.raises(DaemonRequestError):
        world.write("c", "d")


def test_a_row_that_contradicts_a_device_out_of_reach_uses_the_fetched_roster(world):
    """The row of "d" names the account of "b", and "b" itself is not admitted now."""
    world.join("d")
    world.sign("d", uid=uid("b"))
    world.meet("a", "c")
    world.meet("c", "d")
    world.lease = False
    for receiving in (False, True):
        listed = dm_roster.read_listed_roster(world.apps["c"], "net", SPACE, receiving=receiving)
        assert ([row["deviceId"] for row in listed["members"]], listed["complete"]) == (["c", "a"], False)
    for recipient in ("b", "d"):
        world.asked.clear()
        with pytest.raises(DaemonRequestError):
            world.write("c", recipient)
        assert "c" in world.asked
    world.lease = True
    assert world.send(world.write("c", "d", "to"))
    assert world.send(world.write("d", "c", "back"))
    assert (world.received("d"), world.received("c")) == (["to"], ["back"])


UNKNOWN = {"uid": None, "spaces": []}


@pytest.mark.parametrize("unknown", ["b", "c"])
def test_a_row_without_account_and_spaces_uses_the_fetched_roster(world, unknown):
    """The list does not know the account, the managing device does: both ways, with receipts."""
    world.sign(unknown, **UNKNOWN)
    world.meet("a", "b", "c")
    forms = {route.peer["deviceId"]: "pair" if route.view.get("pair") else "fetched"
             for route in peer.routes_for(world.apps["b"])}
    assert forms == {"a": "fetched" if unknown == "b" else "pair", "c": "fetched"}
    for sender, recipient in (("b", "c"), ("c", "b")):
        world.asked.clear()
        assert world.send(world.write(sender, recipient, "from-" + sender))
        assert world.received(recipient) == ["from-" + sender]
        assert {"b", "c"} <= set(world.asked)
    assert set(revisions(world)) == {world.apps["b"]._tailnet_service.fetch_dm_roster(None)["revision"]}


def test_a_device_whose_own_row_is_unknown_reaches_every_other_device(world):
    world.sign("b", **UNKNOWN)
    world.meet("a", "b", "c")
    for recipient in ("a", "c"):
        assert world.send(world.write("b", recipient, "to-" + recipient))
        assert world.received(recipient) == ["to-" + recipient]
    world.asked.clear()
    assert world.send(world.write("a", "c", "others"))
    assert world.received("c") == ["to-c", "others"]
    assert world.asked == []


def test_a_removed_row_without_account_is_left_out_of_the_fetched_roster(world):
    world.sign("c", **UNKNOWN)
    world.meet("a", "b", "c")
    to, back = world.write("b", "c", "to"), world.write("c", "b", "back")
    world.sign("c", state="device-removed")
    fetched = world.apps["b"]._tailnet_service.fetch_dm_roster(None)
    assert "c" in [row["deviceId"] for row in fetched["members"]]
    with pytest.raises(DaemonRequestError):
        world.write("b", "c", "later")
    assert not world.send(to)
    status = world.apps["b"]._tailnet_service.status
    world.apps["c"]._tailnet_service.status = lambda target: SimpleNamespace(tailnets=tuple(
        replace(row, member_ready=True, code=None, removed_device_ids=()) for row in status(target).tailnets
    ))
    before = len(world.bus.frames)
    assert not world.send(back)
    assert len(world.bus.frames) == before + 1
    assert (world.received("b"), world.received("c")) == ([], [])


def test_complete_says_whether_somebody_else_has_a_seat(world):
    world.meet("a", "b", "c")
    read = partial(dm_roster.read_listed_roster, world.apps["b"], "net", SPACE)
    assert read()["complete"]
    world.join("d")
    assert not read()["complete"]
    world.seatless.add("d")
    assert read()["complete"]


def test_two_devices_of_one_account_see_each_other_without_the_managing_device(world):
    world.owners["d"] = "c"
    world.join("d")
    world.meet("a", "b", "c", "d")
    world.off()
    app = world.apps["c"]
    [route] = peer.routes_for(app, owner_devices=True)
    assert (route.peer["deviceId"], route.peer["uid"]) == ("d", uid("c"))
    assert route.view.get("pair")
    [other] = peer.routes_for(world.apps["d"], owner_devices=True)
    assert route.pin == other.pin
    assert direct_users.owner_device_status(app, uid("c")) is False
    assert direct_users.owner_device_status(world.apps["b"], uid("b")) is True
    assert world.asked == []
