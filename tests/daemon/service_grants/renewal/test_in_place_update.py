"""Renewing a grant, or changing its Key, updates the effective grant in place.

Decision (service grant integration fix, 2026-11-27): when ``service.grant``
finds an effective grant for the same (local device, port, recipient), it
rewrites that document under the same ``grantId``. Omitted credential and
note fields keep their values. ``grantedAtMs`` keeps its first value and
``updatedAtMs`` is the time of the rewrite. A new ``grantId`` is issued only
when there is no effective grant. The reply is ``{grant, updated}``. A first
grant emits ``service.grant.created`` and an update ``service.grant.updated``
with the same fields.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from tests.daemon.service_grants.consumer.support import write_user_provider
from tests.daemon.service_grants.fixes.test_ipc_hardening import (
    _publish_local_device,
    routed as routed,
)
from tests.daemon.service_grants.test_service_grants_core import (
    ORG as IPC_ORG,
    SYNTHETIC_SECRET,
    _make_key_store,
    _write_user_provider,
)
from tests.daemon.service_grants.renewal._world import (
    BOB_NODE,
    CAROL_NODE,
    DAY_MS,
    MEMBERS,
    ORG,
    PORT,
    ROTATED,
    World,
)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    for member in MEMBERS:
        made.publish(member)
    try:
        yield made
    finally:
        made.close()


def test_a_second_grant_to_the_same_recipient_rewrites_the_first_in_place(world: World) -> None:
    first = world.grants().grant(
        org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie", note="first"
    )
    granted_at = world.clock[0]
    world.clock[0] += 1000
    second = world.grants().grant(
        org=ORG,
        port=PORT,
        device=BOB_NODE.slug,
        name="magpie-two",
        protocol="http",
        note="second",
        expires_at_ms=world.clock[0] + DAY_MS,
    )

    assert first["updated"] is False
    assert first["grant"]["updatedAtMs"] is None
    assert "superseded" not in first and "superseded" not in second
    assert second["updated"] is True
    view = second["grant"]
    assert view["grantId"] == first["grant"]["grantId"]
    assert view["grantedAtMs"] == granted_at
    assert view["updatedAtMs"] == world.clock[0]
    assert view["expiresAtMs"] == world.clock[0] + DAY_MS
    assert view["service"]["name"] == "magpie-two"
    assert view["service"]["protocol"] == "http"
    assert view["service"]["note"] == "second"
    [doc] = world.grant_docs()
    assert doc["grantId"] == view["grantId"]
    assert doc["grantedAtMs"] == granted_at
    assert doc["updatedAtMs"] == world.clock[0]
    assert doc["revokedAtMs"] is None


def test_an_update_emits_updated_with_the_fields_of_created(world: World) -> None:
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    world.clock[0] += 1
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")

    [created] = world.events_of("service.grant.created")
    [updated] = world.events_of("service.grant.updated")
    assert "superseded" not in created
    assert set(updated) == set(created)
    assert updated["grantId"] == created["grantId"]
    assert world.events_of("service.grant.revoked") == []


def test_a_new_key_is_sealed_into_the_same_grant(world: World) -> None:
    first = world.grants().grant(
        org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie",
        credential={"entryId": "gateway", "fieldName": "API_KEY"},
    )
    [before] = world.grant_docs()
    write_user_provider(world.homes["alice"], "gateway", {"API_KEY": ROTATED})
    world.clock[0] += 1
    second = world.grants().grant(
        org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie",
        credential={"entryId": "gateway", "fieldName": "API_KEY"},
    )

    assert second["updated"] is True
    assert second["grant"]["grantId"] == first["grant"]["grantId"]
    assert second["grant"]["hasCredential"] is True
    [after] = world.grant_docs()
    assert after["credential"]["payload"] != before["credential"]["payload"]
    assert after["credential"]["header"]["grantId"] == first["grant"]["grantId"]


@pytest.mark.parametrize("change", [pytest.param({}, id="omit"), pytest.param({"credential": None}, id="clear")])
def test_update_preserves_the_key_unless_explicitly_cleared(world: World, change: dict) -> None:
    target = dict(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    first = world.grants().grant(**target, credential={"entryId": "gateway", "fieldName": "API_KEY"})
    [before] = world.grant_docs()
    assert before["credential"] is not None
    world.clock[0] += 1
    second = world.grants().grant(**target, **change)

    assert second["updated"] is True
    assert second["grant"]["grantId"] == first["grant"]["grantId"]
    assert second["grant"]["hasCredential"] is ("credential" not in change)
    [doc] = world.grant_docs()
    assert doc["credential"] == (None if change else before["credential"])


@pytest.mark.parametrize("note", ["omit", "replace", "clear"])
@pytest.mark.parametrize("credential", ["omit", "replace", "clear"])
def test_ipc_renews_note_and_credential_independently(
    routed: dict[str, Any], note: str, credential: str,
) -> None:
    _publish_local_device(routed)
    app, store = routed["app"], routed["store"]
    _write_user_provider(app.mobe_home, "gateway", {"API_KEY": SYNTHETIC_SECRET})
    _write_user_provider(app.mobe_home, "rotated", {"API_KEY": ROTATED})
    target = {"org": IPC_ORG, "port": 8447, "device": "bob/device-b", "name": "magpie"}
    first = app.handle("service.grant", {
        **target, "note": "original", "credential": {"entryId": "gateway", "fieldName": "API_KEY"},
    })
    grant_id = first["grant"]["grantId"]
    before = store.read_service_grant(IPC_ORG, "alice", grant_id)
    assert before["credential"] is not None
    assert before["service"]["note"] == "original"

    params: dict[str, Any] = dict(target)
    if note != "omit":
        params["note"] = "replacement" if note == "replace" else None
    if credential != "omit":
        params["credential"] = {"entryId": "rotated", "fieldName": "API_KEY"} if credential == "replace" else None
    result = app.handle("service.grant", params)
    assert result["updated"] is True
    assert result["grant"]["grantId"] == grant_id
    assert "credential" not in result["grant"]
    assert SYNTHETIC_SECRET not in str(result) and ROTATED not in str(result)
    after = store.read_service_grant(IPC_ORG, "alice", grant_id)
    assert after["service"]["note"] == params.get("note", "original")
    assert result["grant"]["hasCredential"] is (credential != "clear")
    if credential == "omit":
        assert after["credential"] == before["credential"]
    elif credential == "clear":
        assert after["credential"] is None
    else:
        assert after["credential"]["payload"] != before["credential"]["payload"]
        keys = _make_key_store(routed["tmp"] / "bob-state", sub="bob", device_uid="device-b")
        opened = keys.open_service_grant(
            after["credential"],
            org=IPC_ORG,
            grant_id=grant_id,
            grantor="alice",
            service_device="device-a",
            port=8447,
            recipient_owner="bob",
            recipient_device="device-b",
        )
        assert opened == ROTATED.encode()


def test_other_recipients_keep_their_own_grants(world: World) -> None:
    to_bob = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    to_carol = world.grants().grant(org=ORG, port=PORT, device=CAROL_NODE.slug, name="magpie")
    to_members = world.grants().grant(org=ORG, port=PORT, device="@members", name="magpie")

    assert {to_bob["updated"], to_carol["updated"], to_members["updated"]} == {False}
    assert len({to_bob["grant"]["grantId"], to_carol["grant"]["grantId"], to_members["grant"]["grantId"]}) == 3
    again = world.grants().grant(org=ORG, port=PORT, device="@members", name="magpie")
    assert again["updated"] is True
    assert again["grant"]["grantId"] == to_members["grant"]["grantId"]


def test_a_revoked_grant_is_not_updated(world: World) -> None:
    first = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    world.grants().revoke(org=ORG, grant_id=first["grant"]["grantId"])
    world.clock[0] += 1
    second = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")

    assert second["updated"] is False
    assert second["grant"]["grantId"] != first["grant"]["grantId"]
    assert second["grant"]["updatedAtMs"] is None


def test_an_expired_grant_is_not_updated(world: World) -> None:
    first = world.grants().grant(
        org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie",
        expires_at_ms=world.clock[0] + 10,
    )
    world.clock[0] += 10
    second = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")

    assert second["updated"] is False
    assert second["grant"]["grantId"] != first["grant"]["grantId"]
    expired = next(doc for doc in world.grant_docs() if doc["grantId"] == first["grant"]["grantId"])
    assert expired["revokedAtMs"] is None
    assert expired["updatedAtMs"] is None


def test_the_listing_shows_updated_at(world: World) -> None:
    first = world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")
    world.clock[0] += 5
    world.grants().grant(org=ORG, port=PORT, device=BOB_NODE.slug, name="magpie")

    [granted] = world.grants().grants(org=ORG)["granted"]
    assert granted["grantId"] == first["grant"]["grantId"]
    assert granted["updatedAtMs"] == world.clock[0]
    [received] = world.grants(BOB_NODE).grants(org=ORG)["received"]
    assert received["updatedAtMs"] == world.clock[0]


def test_a_document_written_without_updated_at_reads_as_never_updated() -> None:
    from mobe.core.domain.cells.service_grants.models import ServiceGrant

    record = {
        "schemaVersion": 1,
        "grantId": "sg." + "a" * 26,
        "service": {"deviceId": "device-a", "port": PORT, "name": None, "protocol": "tcp", "note": None},
        "recipient": "@members",
        "grantedAtMs": 1,
        "expiresAtMs": None,
        "revokedAtMs": None,
        "credential": None,
    }

    assert ServiceGrant.from_record(record).updated_at_ms is None
    assert ServiceGrant.from_record({**record, "updatedAtMs": 5}).updated_at_ms == 5
    with pytest.raises(ValueError):
        ServiceGrant.from_record({**record, "extra": 1})
