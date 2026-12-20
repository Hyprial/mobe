"""Red tests for the recipient side of service grants: discovery, connect, withdrawal.

Decision (service grant recipient side, 2026-11-26): an effective grant whose recipient
is this device or ``@members`` becomes a second source for service-connect:
name, port, protocol and note come from the grant document, the server public
key and address from the grantor's device row. The result equals a hand-placed
catalog entry plus a protected record. Nothing derived is persisted by this
slice; only a connect intent is, by service-connect itself. A grant whose
``service.deviceId`` has no row under the grantor is discarded.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.services.service_connect import ServiceConnectError, ServiceManager
from mobe.core.domain.cells.service_grants import ServiceGrantService
from mobe.core.domain.cells.service_grants.consumer import GrantConsumer, entry_id_for_grant
from mobe.cli.commands.service.presentation import render_connect, render_guide
from mobe.kernel import ipc_errors
from tests.daemon.service_connect.support import FakeController, FakeStatePort
from tests.daemon.service_grants.consumer.support import (
    ORG,
    PORT,
    SECRET,
    Clock,
    Recorder,
    as_author,
    build_directory,
    device_row,
    grantor,
    hand_placed,
    leave_org,
    provider_ids,
    service_manager,
)


@pytest.fixture
def world(tmp_path: Path, actor_host) -> dict[str, Any]:
    directory = build_directory(tmp_path)
    clock = Clock()
    events = Recorder()
    state = FakeStatePort()
    controller = FakeController()
    access = tmp_path / "recipient-home" / "state" / "tailcat" / "service-access.json"
    world = {
        **directory,
        "tmp": tmp_path,
        "clock": clock,
        "events": events,
        "state": state,
        "controller": controller,
        "access": access,
        "actor_host": actor_host,
        "managers": [],
    }
    yield world
    for manager in world["managers"]:
        manager.close(2.0)
    directory["runtime"].close()


def alice(world: dict[str, Any]) -> ServiceGrantService:
    return grantor(world, world["clock"])


def consumer(world: dict[str, Any], **overrides: Any) -> GrantConsumer:
    arguments = {
        "orgfs": world["runtime"].facade,
        "home": world["bob_home"],
        "state_dir": world["bob_state"],
        "owner": "bob",
        "device_id": "device-b",
        "now_ms": world["clock"],
        "logger": world["events"],
    }
    arguments.update(overrides)
    return GrantConsumer(**arguments)


def manager(world: dict[str, Any], source: Any) -> ServiceManager:
    created = service_manager(world, source)
    world["managers"].append(created)
    return created


def tick(world: dict[str, Any], source: GrantConsumer, service: ServiceManager) -> None:
    source.refresh()
    service.reconcile()


def test_effective_grant_is_listed_and_connects_like_a_hand_placed_entry(world: dict[str, Any]) -> None:
    made = alice(world).grant(
        org=ORG, port=PORT, device="bob/device-b", name="magpie", protocol="http", note="Internal gateway"
    )
    source = consumer(world)
    source.refresh()
    service = manager(world, source)

    guide = service.handle("service.guide", {"name": "magpie"})["entry"]

    assert {key: guide[key] for key in ("name", "deviceId", "remotePort", "protocol", "localPort", "usage", "env")} == {
        "name": "magpie",
        "deviceId": "device-a",
        "remotePort": PORT,
        "protocol": "http",
        "localPort": None,
        "usage": "Internal gateway",
        "env": {},
    }
    assert "alice" in guide["guide"] and made["grant"]["grantId"] in guide["guide"]
    assert guide["auth"] and "nodekey" not in guide["auth"] + guide["guide"]
    assert service.handle("service.list", {})["services"] == []

    connected = service.handle("service.connect", {"name": "magpie"})

    assert connected["service"]["state"] == "listening"
    local_port = connected["service"]["localPort"]
    [mapped] = world["controller"].calls
    assert mapped == (
        "map",
        ("magpie", "device-a", "tcdeviceaPrivateAddressForTests", "nodekey:" + "61" * 32, PORT, 1, 0),
    )
    listed = service.handle("service.list", {})["services"]
    assert [(row["name"], row["state"], row["localPort"]) for row in listed] == [
        ("magpie", "listening", local_port)
    ]


def test_derived_entry_follows_the_grantor_device_row(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="@members", name="magpie")
    source = consumer(world)
    source.refresh()
    service = manager(world, source)
    service.handle("service.connect", {"name": "magpie"})
    world["controller"].calls.clear()
    store = world["store"]
    with as_author(world["runtime"], "alice"):
        store.put_device(ORG, device_row("device-a", "alice", generation=2))

    tick(world, source, service)

    assert service.handle("service.list", {})["services"][0]["state"] == "listening"
    assert [call[0] for call in world["controller"].calls] == ["unmap", "map"]


def test_revoked_or_expired_grant_removes_the_entry_and_tears_the_mapping_down(world: dict[str, Any]) -> None:
    service_grant = alice(world)
    made = service_grant.grant(org=ORG, port=PORT, device="bob/device-b", name="magpie")
    grant_id = made["grant"]["grantId"]
    source = consumer(world)
    service = manager(world, source)
    tick(world, source, service)
    service.handle("service.connect", {"name": "magpie"})
    assert service.handle("service.guide", {"name": "magpie"})["entry"]["name"] == "magpie"

    service_grant.revoke(org=ORG, grant_id=grant_id)
    tick(world, source, service)

    with pytest.raises(ServiceConnectError) as unknown:
        service.handle("service.guide", {"name": "magpie"})
    assert unknown.value.code == ipc_errors.SERVICE_NOT_REGISTERED
    assert service.handle("service.list", {})["services"] == []
    assert world["controller"].services == {}
    assert [call for call in world["state"].calls if call[0] == "remove"] == [("remove", "magpie")]

    expiring = alice(world).grant(
        org=ORG, port=PORT, device="bob/device-b", name="magpie",
        expires_at_ms=world["clock"].value + 60_000,
    )
    tick(world, source, service)
    service.handle("service.connect", {"name": "magpie"})
    world["clock"].value += 61_000
    tick(world, source, service)

    assert service.handle("service.list", {})["services"] == []
    assert world["controller"].services == {}
    assert expiring["grant"]["grantId"] != grant_id


def test_removed_grantor_device_row_withdraws_the_derived_entry(world: dict[str, Any]) -> None:
    alice(world).grant(
        org=ORG, port=PORT, device="bob/device-b", name="magpie",
        credential={"entryId": "gateway", "fieldName": "API_KEY"},
    )
    source = consumer(world)
    service = manager(world, source)
    tick(world, source, service)
    service.handle("service.connect", {"name": "magpie"})
    assert source.entries()

    world["store"].remove_device(ORG, "device-a", owner="alice")
    tick(world, source, service)

    assert source.entries() == ()
    assert service.handle("service.list", {})["services"] == []
    assert world["controller"].services == {}


def test_grant_for_a_device_absent_from_the_grantor_is_discarded(world: dict[str, Any]) -> None:
    grant_id = alice(world).grant(org=ORG, port=PORT, device="bob/device-b", name="magpie")["grant"]["grantId"]
    raw = world["store"].read_service_grant(ORG, "alice", grant_id)
    assert raw is not None
    with as_author(world["runtime"], "alice"):
        world["store"].put_service_grant(
            ORG, "alice", grant_id, {**raw, "service": {**raw["service"], "deviceId": "device-ghost"}}
        )
    source = consumer(world)

    source.refresh()

    assert source.entries() == ()
    assert source.devices() == ()
    assert world["events"].of("service.grant.rejected") == [
        {"org": ORG, "grantId": grant_id, "grantor": "alice", "reason": "service-device-unknown"}
    ]


def test_members_grant_connects_without_a_key(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="@members", name="magpie")
    source = consumer(world)
    service = manager(world, source)
    tick(world, source, service)

    service.handle("service.connect", {"name": "magpie"})

    assert service.handle("service.list", {})["services"][0]["state"] == "listening"
    assert list((world["bob_home"] / "secrets" / "providers").glob("*.json")) == []


def test_a_credential_readdressed_to_members_never_reaches_the_opener(world: dict[str, Any]) -> None:
    """service.grant forbids a credential on "@members"; a document edited around that is dropped whole."""

    made = alice(world).grant(
        org=ORG, port=PORT, device="bob/device-b", name="magpie", credential={"entryId": "gateway"}
    )
    raw = world["store"].read_service_grant(ORG, "alice", made["grant"]["grantId"])
    assert raw is not None
    with as_author(world["runtime"], "alice"):
        world["store"].put_service_grant(
            ORG, "alice", made["grant"]["grantId"], {**raw, "recipient": "@members"}
        )
    opened: list[object] = []

    def counting_opener(stored: object) -> bytes:
        opened.append(stored)
        return b""

    source = consumer(world, open_credential=counting_opener)
    service = manager(world, source)

    tick(world, source, service)

    assert source.entries() == ()
    assert opened == []
    assert provider_ids(world["bob_home"]) == []
    assert world["events"].names() == []


def test_the_cli_shows_where_a_granted_key_is_and_how_to_bind_it(world: dict[str, Any]) -> None:
    """What the recipient reads off the real renderers: a command that runs as printed."""

    made = alice(world).grant(
        org=ORG, port=PORT, device="bob/device-b", name="magpie",
        credential={"entryId": "gateway", "fieldName": "API_KEY"},
    )
    entry_id = entry_id_for_grant(ORG, "alice", made["grant"]["grantId"])
    source = consumer(world)
    service = manager(world, source)
    tick(world, source, service)

    guide = render_guide(service.handle("service.guide", {"name": "magpie"}), full=True)
    connected = render_connect(service.handle("service.connect", {"name": "magpie"}))

    binding = (
        f"mobe agent secret grant <agent> --source user-provider --entry-id {entry_id} "
        f"--field-name KEY --environment-name <ENV> --grant-id <grant-id> --revision 1"
    )
    for text in (guide, connected):
        assert binding in text
        assert "Key as" not in text and "Key:  Key" not in text
    assert f"auth: granted, stored as user-provider entry {entry_id} (field KEY)" in guide
    assert f"Key:  granted, stored as user-provider entry {entry_id} (field KEY)" in connected
    assert SECRET not in guide + connected


def test_hand_placed_sources_win_and_a_colliding_derived_name_is_renamed(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="@members", name="magpie")
    hand_placed(world, name="magpie")
    source = consumer(world)
    service = manager(world, source)

    tick(world, source, service)

    guide = service.handle("service.guide", {"name": "magpie-alice"})["entry"]
    assert (guide["deviceId"], guide["remotePort"], guide["protocol"]) == ("device-a", PORT, "tcp")
    assert service.handle("service.guide", {"name": "magpie"})["entry"]["deviceId"] == "sub2api"
    service.handle("service.connect", {"name": "magpie-alice"})
    service.handle("service.connect", {"name": "magpie"})
    assert sorted(row["name"] for row in service.handle("service.list", {})["services"]) == ["magpie", "magpie-alice"]


def test_hand_placed_record_and_catalog_are_unchanged_by_an_empty_grant_set(world: dict[str, Any]) -> None:
    hand_placed(world)
    before = world["access"].read_bytes()
    source = consumer(world)
    service = manager(world, source)

    tick(world, source, service)
    result = service.handle("service.connect", {"name": "api"})

    assert result["service"]["state"] == "listening"
    assert world["access"].read_bytes() == before
    assert [row["name"] for row in service.handle("service.list", {})["services"]] == ["api"]


def test_grant_of_another_recipient_is_not_derived(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="carol/device-c", name="magpie")
    source = consumer(world)
    source.refresh()

    assert source.entries() == ()


def test_leaving_the_org_withdraws_the_entry(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="@members", name="magpie")
    source = consumer(world)
    service = manager(world, source)
    tick(world, source, service)
    service.handle("service.connect", {"name": "magpie"})

    leave_org(world["bob_home"])
    tick(world, source, service)

    assert source.entries() == ()
    assert service.handle("service.list", {})["services"] == []


def test_unnamed_grant_has_no_connectable_entry(world: dict[str, Any]) -> None:
    alice(world).grant(org=ORG, port=PORT, device="@members")
    source = consumer(world)

    source.refresh()

    assert source.entries() == ()
    assert world["events"].names().count("service.grant.rejected") == 1


def test_minted_node_id_grant_round_trips_through_derive_guide_and_connect(
    tmp_path: Path, actor_host
) -> None:
    from mobe.core.domain.cells.kinds.org.network.device_key import ensure_encryption_key
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
    from mobe.core.domain.cells.service_grants import ExposureRef
    from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
    from mobe.core.edge.services.forwarding.services import (
        map_service_request,
        validate_service_mapping,
    )
    from mobe.core.runtime.agent.desired_state.services import ServiceRegistryEntry
    from mobe.identity import DeviceRecord, DirectoryDevice, write_device_record
    from mobe.kernel.impl.primitives.node_identity import mint_node_id
    from tests.daemon.service_grants.binding import bound_grantor, pin_account
    from tests.daemon.service_grants.consumer.support import (
        device_uid,
        write_user_provider,
    )

    alice_home = tmp_path / "alice-mint-home"
    bob_home = tmp_path / "bob-mint-home"
    alice_home.mkdir(mode=0o700)
    bob_home.mkdir(mode=0o700)
    grantor_id = mint_node_id(alice_home)
    recipient_id = mint_node_id(bob_home)
    assert grantor_id.startswith("d.") and len(grantor_id) == 34
    assert recipient_id.startswith("d.") and len(recipient_id) == 34

    def _provision_home(home: Path, *, owner: str, device_id: str, label: str) -> Path:
        home.mkdir(mode=0o700)
        pin_account(home, owner)
        write_device_record(
            home,
            DeviceRecord(
                device_id=device_id,
                owner=owner,
                server_public="nodekey:" + "a" * 64,
                client_public="nodekey:" + "b" * 64,
                device_uid=device_uid(owner, device_id),
                name=label,
            ),
        )
        (home / "secrets" / "providers").mkdir(mode=0o700)
        return home

    alice_acct = _provision_home(
        tmp_path / "alice-acct", owner="alice", device_id=grantor_id, label="alice-laptop"
    )
    bob_acct = _provision_home(
        tmp_path / "bob-acct", owner="bob", device_id=recipient_id, label="bob-laptop"
    )
    alice_state = tmp_path / "alice-state"
    bob_state = tmp_path / "bob-state"
    alice_keys = ensure_encryption_key(alice_acct, alice_state)
    bob_keys = ensure_encryption_key(bob_acct, bob_state)
    assert alice_keys is not None and bob_keys is not None

    runtime = OrgFsRuntime(tmp_path / "orgfs-mint", node_id=grantor_id, author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    controller = FakeController()
    state = FakeStatePort()
    events = Recorder()
    clock = Clock()
    service: ServiceManager | None = None
    try:
        store = OrgFsDirectoryStore(runtime.facade)
        space = runtime.facade.create_space(ORG)
        runtime.facade.invite(space.space_id, "user:bob", "rw")
        store.ensure_org_directory_roots(ORG)
        store.put_device(
            ORG,
            DirectoryDevice(
                device_id=grantor_id,
                owner="alice",
                server_public="nodekey:" + "61" * 32,
                client_public="nodekey:" + "c5" * 32,
                address=f"tc{grantor_id.replace('.', '')}PrivateAddressForTests",
                key_generation=1,
                updated_at="2026-12-11T00:00:00+00:00",
                encryption_key_id=alice_keys["keyId"],
                encryption_public_key=alice_keys["publicKey"],
            ),
        )
        with as_author(runtime, "bob"):
            store.put_device(
                ORG,
                DirectoryDevice(
                    device_id=recipient_id,
                    owner="bob",
                    server_public="nodekey:" + "62" * 32,
                    client_public="nodekey:" + "c6" * 32,
                    address=f"tc{recipient_id.replace('.', '')}PrivateAddressForTests",
                    key_generation=1,
                    updated_at="2026-12-11T00:00:00+00:00",
                    encryption_key_id=bob_keys["keyId"],
                    encryption_public_key=bob_keys["publicKey"],
                ),
            )
        write_user_provider(alice_acct, "gateway", {"API_KEY": SECRET})

        grantor_service = ServiceGrantService(
            store=store,
            home=alice_acct,
            owner="alice",
            bound_grantor=bound_grantor(alice_acct, "alice"),
            local_device_id=grantor_id,
            lookup_exposure=lambda port: ExposureRef(port) if port == PORT else None,
            now_ms=clock,
        )
        made = grantor_service.grant(
            org=ORG,
            port=PORT,
            device=f"bob/{recipient_id}",
            name="echo",
            protocol="tcp",
            note="Echo service on minted device id",
            credential={"entryId": "gateway", "fieldName": "API_KEY"},
        )
        assert made["grant"]["service"]["deviceId"] == grantor_id

        source = GrantConsumer(
            orgfs=runtime.facade,
            home=bob_acct,
            state_dir=bob_state,
            owner="bob",
            device_id=recipient_id,
            now_ms=clock,
            logger=events,
        )
        source.refresh()

        assert events.of("service.grant.rejected") == []
        assert len(source.entries()) == 1
        assert source.entries()[0].entry.device_id == grantor_id

        world_view = {
            "runtime": runtime,
            "state": state,
            "controller": controller,
            "access": tmp_path / "bob-acct" / "state" / "tailcat" / "service-access.json",
            "actor_host": actor_host,
        }
        service = service_manager(world_view, source)

        guide = service.handle("service.guide", {"name": "echo"})["entry"]
        assert guide["deviceId"] == grantor_id
        assert guide["remotePort"] == PORT
        assert ServiceRegistryEntry.from_json(guide).device_id == grantor_id

        connected = service.handle("service.connect", {"name": "echo"})
        assert connected["service"]["state"] == "listening"
        assert connected["service"]["deviceId"] == grantor_id
        [(_op, map_args)] = controller.calls
        wire_request = map_service_request("req-minted", *map_args)
        assert wire_request["deviceId"] == grantor_id
        wire_observation = {
            key: value
            for key, value in connected["service"].items()
            if key not in {"state", "errorCode"}
        }
        assert validate_service_mapping(wire_observation)["deviceId"] == grantor_id
    finally:
        if service is not None:
            service.close(2.0)
        runtime.close()
