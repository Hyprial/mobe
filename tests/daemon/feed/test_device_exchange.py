"""A signed read between paired homes never grants a receiver or sends unsealed recaps."""

from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cell_delivery.approval import local_device_state, owner_pairing
from mobe.core.runtime.ports.interface import HandoffError
from tests.daemon.cells.user.devices import test_receiver_operator as operator
from tests.daemon.cells.user.devices.test_receiver_operator import LAPTOP, PHONE, pair

approved_homes = operator.devices


class Wire:
    def __init__(self):
        self.handlers = {}
        self.requests = []
        self.replies = []
        self.transform = lambda pages: pages

    def declare_query_handler(self, key, handler):
        self.handlers[key] = handler
        return SimpleNamespace(close=lambda: self.handlers.pop(key))

    def query(self, key, payload, **options):
        self.requests.append((key, payload))
        handler = self.handlers.get(key)
        pages = [raw for path, raw in handler(key, payload) if path == key] if handler else []
        self.replies.extend(pages)
        return [SimpleNamespace(payload=raw) for raw in self.transform(pages)]


@pytest.fixture
def homes(request):
    devices = request.getfixturevalue("approved_homes")
    from mobe.core.app.composition.feed_recovery.channel import FeedChannel

    a, first = devices(PHONE)
    b, second = devices(LAPTOP)
    pairing = pair(a, first, second)
    owner_pairing(b, "join", {**pairing, "loginGeneration": 1})
    wire = Wire()
    keys = SimpleNamespace(prefix="unit", encode_identity=str)
    reads = []

    def read(peer):
        reads.append(peer)
        return [{"items": ["private-direct"]}, {"items": ["private-group"]}]

    server = FeedChannel(a, wire, keys, read)
    client = FeedChannel(b, wire, keys, lambda peer: [])
    server.register_feed_reader()
    yield server, client, wire, reads, b, second
    server.close()
    client.close()


def test_only_paired_device_can_read_multiple_pages_without_plaintext_or_replay(homes):
    server, client, wire, reads, _, _ = homes
    assert client.peers() == (PHONE,)
    assert client.pull(PHONE) == [{"items": ["private-direct"]}, {"items": ["private-group"]}]
    assert reads == [LAPTOP]
    key, raw = wire.requests[0]
    assert all(b"private-" not in value for value in [raw, *wire.replies])
    assert list(wire.handlers[key](key, raw)) == []
    assert list(wire.handlers[key](key, raw.replace(b"v1", b"v2"))) == []
    assert reads == [LAPTOP]
    server.close()
    with pytest.raises(HandoffError):
        client.pull(PHONE)


@pytest.mark.parametrize("case", ["missing", "replaced", "duplicate", "tampered", "delayed"])
def test_no_partial_or_replayed_page_is_accepted(homes, case):
    _, client, wire, _, _, _ = homes
    client.pull(PHONE)
    old = list(wire.replies)
    wire.transform = {
        "missing": lambda pages: pages[:-1],
        "replaced": lambda pages: [pages[0], old[1]],
        "duplicate": lambda pages: [pages[0], pages[0]],
        "tampered": lambda pages: [pages[0], pages[1][:-8]],
        "delayed": lambda pages: old,
    }[case]
    with pytest.raises(HandoffError):
        client.pull(PHONE)


def test_revocation_before_acceptance_drops_inflight_content(homes):
    _, client, wire, _, b, second = homes

    def revoke(pages):
        local_device_state(b, {
            "device": LAPTOP, "generation": 2, "state": "revoked", "keyId": second.key_id, "loginGeneration": 1,
        })
        return pages

    wire.transform = revoke
    with pytest.raises(HandoffError):
        client.pull(PHONE)
    with pytest.raises(HandoffError):
        client.peers()


def test_login_without_pairing_does_not_request_any_history(request):
    devices = request.getfixturevalue("approved_homes")
    from mobe.core.app.composition.feed_recovery.channel import FeedChannel

    app, _ = devices(PHONE)
    wire = Wire()
    channel = FeedChannel(app, wire, None, lambda peer: [])
    with pytest.raises(HandoffError):
        channel.pull(LAPTOP)
    assert not wire.requests
