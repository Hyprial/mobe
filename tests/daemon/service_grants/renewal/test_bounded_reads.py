"""Both ends read a grantor's documents within the same bounds.

Decision (service grant integration fix, 2026-11-27): the exposing side's
read of its own grants uses the recipient's bounded scan. A grantor directory
over a limit is unreadable: it contributes no key and is reported once as
``service.grant.directory_unavailable`` with step ``grants-limited``. On the
recipient's side ``service.grants`` reads with the same bounds, leaves an
over-limit grantor's grants out of ``received`` and names that grantor in
``limitedGrantors``, so the listing never claims "no grant" for what the
daemon could not read.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from mobe.core.domain.cells.service_grants.enforcement import reader
from tests.daemon.service_grants.enforcement._support import Device
from tests.daemon.service_grants.renewal._world import (
    BOB_NODE,
    MEMBERS,
    ORG,
    PORT,
    World,
)

LIMIT = 256


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    for member in MEMBERS:
        made.publish(member)
    try:
        yield made
    finally:
        made.close()


def test_the_exposing_side_treats_an_over_limit_own_directory_as_unreadable(world: World) -> None:
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    named: list[tuple[str, str]] = []

    within = reader.own_grants(world.store, [ORG], owner="alice", unreadable=lambda *pair: named.append(pair))
    assert len(within[ORG]) == 1 and named == []

    world.fill("alice", LIMIT, revoked_at_ms=world.clock[0])
    over = reader.own_grants(world.store, [ORG], owner="alice", unreadable=lambda *pair: named.append(pair))

    assert over == {}
    assert named == [(ORG, "grants-limited")]
    assert reader.GRANTS_LIMITED == "grants-limited"


def test_received_names_an_over_limit_grantor_instead_of_listing_nothing(world: World) -> None:
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    assert len(world.grants(BOB_NODE).grants(org=ORG)["received"]) == 1
    assert world.grants(BOB_NODE).grants(org=ORG)["limitedGrantors"] == []

    world.fill("alice", LIMIT, revoked_at_ms=world.clock[0])
    listed = world.grants(BOB_NODE).grants(org=ORG)

    assert listed["received"] == []
    assert listed["limitedGrantors"] == [{"org": ORG, "grantor": "alice", "reason": "documents"}]


def test_the_grantor_still_lists_its_own_documents_over_the_limit(world: World) -> None:
    made = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    world.fill("alice", LIMIT, revoked_at_ms=world.clock[0])

    listed = world.grants().grants(org=ORG)

    assert [item["grantId"] for item in listed["granted"]] == [made["grant"]["grantId"]]
    assert listed["documentCount"] == {ORG: LIMIT + 1}


def test_another_device_of_the_grantor_discovers_and_connects_to_the_members_service(world: World, actor_host) -> None:
    sibling = Device("alice", "device-a2")
    grantor = world.grants()
    grant = grantor.grant(org=ORG, port=PORT, device="@members", name="magpie")["grant"]
    assert grantor.grants(org=ORG, include_revoked=True)["received"] == []
    reader = world.grants(sibling)
    source = world.consumer(sibling)
    source.refresh()
    manager, _controller = world.manager(source, actor_host, sibling)
    try:
        reader._status = manager.grant_status
        manager.handle("service.guide", {"name": "magpie"})
        for connected in (False, True):
            if connected:
                manager.handle("service.connect", {"name": "magpie"})
            for include_revoked in (False, True):
                listed = reader.grants(org=ORG, include_revoked=include_revoked, port=PORT)
                assert listed["granted"] == [grant]
                assert listed["received"] == [
                    dict(grant, serviceName="magpie", connected=connected, keyStored=False, entryId=None)
                ]
                assert listed["documentCount"] == {ORG: 1}
                assert listed["limitedGrantors"] == []
        assert reader.grants(org=ORG, port=PORT + 1)["received"] == []
        assert grantor.revoke(org=ORG, grant_id=grant["grantId"])["revoked"]
        source.refresh()
        manager.reconcile()
        assert reader.grants(org=ORG)["received"] == []
        revoked, = reader.grants(org=ORG, include_revoked=True)["received"]
        assert revoked["grantId"] == grant["grantId"]
        assert revoked["effective"] is False and revoked["connected"] is False
        assert revoked["serviceName"] is None
        assert grantor.grants(org=ORG, include_revoked=True)["received"] == []
    finally:
        manager.close(2.0)


def test_a_sibling_device_cannot_receive_another_recipients_grant(world: World) -> None:
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    sibling = world.grants(Device("alice", "device-a2"))
    for include_revoked in (False, True):
        listed = sibling.grants(org=ORG, include_revoked=include_revoked)
        assert len(listed["granted"]) == 1
        assert listed["received"] == []


def test_a_sibling_never_uses_the_unbounded_management_read_as_its_received_list(world: World) -> None:
    grant = world.grants().grant(org=ORG, port=PORT, device="@members", name="magpie")["grant"]
    world.fill("alice", LIMIT, revoked_at_ms=world.clock[0])
    sibling = world.grants(Device("alice", "device-a2"))
    listed = sibling.grants(org=ORG)

    assert listed["granted"] == [grant]
    assert listed["documentCount"] == {ORG: LIMIT + 1}
    assert listed["received"] == []
    assert listed["limitedGrantors"] == [{"org": ORG, "grantor": "alice", "reason": "documents"}]
