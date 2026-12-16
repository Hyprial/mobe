"""The recipient side of a model-gateway grant (D4 slice 3).

Decision (owner, relayed by t1rd, 2026-12-07): the service grant is the
authorization for a model gateway; no Key material is needed on the recipient.
A model-gateway grant therefore never becomes a user-provider Key entry, even
when the grantor attached a credential. It is still offered to service-connect
like any grant, and ``active_mapping`` tells a later slice where the gateway
listens on this device, or that it does not yet.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.service_grants import ServiceGrantService
from mobe.core.domain.cells.service_grants.consumer import GrantConsumer, entry_id_for_grant
from mobe.core.domain.cells.service_grants.models import ExposureRef
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.services.service_connect import ServiceConnectError, ServiceManager
from mobe.core.edge.services.service_connect import manager as manager_module
from mobe.core.runtime.agent.desired_state import ServiceGrantOrigin
from mobe.cli.commands.service.grants import _render_grant_row, _render_received_grant_row
from mobe.kernel import MODEL_GATEWAY_KIND
from tests.daemon.service_connect.support import FakeController, FakeStatePort
from tests.daemon.service_grants.binding import bound_grantor
from tests.daemon.service_grants.consumer.support import (
    ORG,
    OTHER_PORT,
    PORT,
    SECRET,
    Clock,
    Recorder,
    as_author,
    build_directory,
    provider_ids,
    service_manager,
)

CREDENTIAL = {"entryId": "gateway", "fieldName": "API_KEY"}


@pytest.fixture
def world(tmp_path: Path, actor_host) -> dict[str, Any]:
    directory = build_directory(tmp_path)
    world = {
        **directory,
        "tmp": tmp_path,
        "clock": Clock(),
        "events": Recorder(),
        "state": FakeStatePort(),
        "controller": FakeController(),
        "access": tmp_path / "recipient-home" / "state" / "tailcat" / "service-access.json",
        "actor_host": actor_host,
        "managers": [],
    }
    yield world
    for manager in world["managers"]:
        manager.close(2.0)
    directory["runtime"].close()


def alice(world: dict[str, Any]) -> ServiceGrantService:
    kinds = {PORT: MODEL_GATEWAY_KIND, OTHER_PORT: None}
    return ServiceGrantService(
        store=world["store"],
        home=world["alice_home"],
        owner="alice",
        local_device_id="device-a",
        bound_grantor=bound_grantor(world["alice_home"], "alice"),
        lookup_exposure=lambda port: ExposureRef(port, kinds[port]) if port in kinds else None,
        now_ms=world["clock"],
    )


def consumer(world: dict[str, Any]) -> GrantConsumer:
    return GrantConsumer(
        orgfs=world["runtime"].facade,
        home=world["bob_home"],
        state_dir=world["bob_state"],
        owner="bob",
        device_id="device-b",
        now_ms=world["clock"],
        logger=world["events"],
    )


def manager(world: dict[str, Any], source: Any) -> ServiceManager:
    created = service_manager(world, source)
    world["managers"].append(created)
    return created


def gateway_grant(world: dict[str, Any], **extra: Any) -> ServiceGrantOrigin:
    made = alice(world).grant(org=ORG, port=PORT, device="bob/device-b", name="models", protocol="http", **extra)
    assert made["grant"]["service"]["kind"] == MODEL_GATEWAY_KIND
    return ServiceGrantOrigin(ORG, "alice", made["grant"]["grantId"])


def test_a_model_gateway_credential_never_becomes_a_key_entry(world: dict[str, Any]) -> None:
    gateway = gateway_grant(world, credential=CREDENTIAL)
    general = alice(world).grant(
        org=ORG, port=OTHER_PORT, device="bob/device-b", name="api", credential=CREDENTIAL,
    )["grant"]["grantId"]
    source = consumer(world)

    source.refresh()

    assert provider_ids(world["bob_home"]) == [entry_id_for_grant(ORG, "alice", general)]
    assert [event["grantId"] for event in world["events"].of("service.grant.received")] == [general]
    assert world["events"].of("service.grant.rejected") == []
    offered = {entry.origin: entry.entry for entry in source.entries()}
    assert set(offered) == {gateway, ServiceGrantOrigin(ORG, "alice", general)}
    assert "model gateway" in offered[gateway].auth and "agent secret grant" not in offered[gateway].auth
    assert SECRET not in world["events"].text()


def test_a_key_entry_left_for_a_grant_that_became_a_gateway_is_withdrawn(world: dict[str, Any]) -> None:
    made = alice(world).grant(
        org=ORG, port=OTHER_PORT, device="bob/device-b", name="models", credential=CREDENTIAL,
    )["grant"]
    source = consumer(world)
    source.refresh()
    assert provider_ids(world["bob_home"]) == [entry_id_for_grant(ORG, "alice", made["grantId"])]
    raw = world["store"].read_service_grant(ORG, "alice", made["grantId"])
    raw["service"] = {**raw["service"], "kind": MODEL_GATEWAY_KIND}
    with as_author(world["runtime"], "alice"):
        world["store"].put_service_grant(ORG, "alice", made["grantId"], raw)

    recipient = ServiceGrantService(
        store=world["store"], home=world["bob_home"], owner="bob", local_device_id="device-b",
        lookup_exposure=lambda port: None, now_ms=world["clock"],
    )
    [received] = recipient.grants(org=ORG)["received"]
    assert received["entryId"] is None
    assert received["keyStored"] is False
    assert provider_ids(world["bob_home"]) == [entry_id_for_grant(ORG, "alice", made["grantId"])]

    source.refresh()

    assert provider_ids(world["bob_home"]) == []
    [withdrawn] = world["events"].of("service.grant.withdrawn")
    assert (withdrawn["grantId"], withdrawn["reason"]) == (made["grantId"], "credential-cleared")
    assert [entry.origin.grant_id for entry in source.entries()] == [made["grantId"]]


def test_a_grant_that_became_a_gateway_while_its_device_is_pending_keeps_no_key(world: dict[str, Any]) -> None:
    made = alice(world).grant(
        org=ORG, port=OTHER_PORT, device="bob/device-b", name="models", credential=CREDENTIAL,
    )["grant"]
    source = consumer(world)
    source.refresh()
    assert provider_ids(world["bob_home"]) == [entry_id_for_grant(ORG, "alice", made["grantId"])]
    raw = world["store"].read_service_grant(ORG, "alice", made["grantId"])
    raw["service"] = {**raw["service"], "kind": MODEL_GATEWAY_KIND}
    with as_author(world["runtime"], "alice"):
        world["store"].put_service_grant(ORG, "alice", made["grantId"], raw)
    facade = world["runtime"].facade
    space_id = world["store"]._space_id(ORG)
    device_node = f"id:{facade.stat(space_id, 'directory/devices/alice/device-a.json').node_id}"
    original = facade.read_text
    stalled: list[str] = []

    def content_pending(space: str, node: str, *args: Any, **kwargs: Any) -> Any:
        if node == device_node:
            stalled.append(node)
            raise OrgFsError("content-pending")
        return original(space, node, *args, **kwargs)

    object.__setattr__(facade, "read_text", content_pending)
    try:
        source.refresh()
    finally:
        object.__setattr__(facade, "read_text", original)

    assert stalled
    assert provider_ids(world["bob_home"]) == []


def test_active_mapping_follows_the_connection_of_the_grant(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    service = manager(world, source)

    assert service.active_mapping(origin) == "pending"
    assert service.active_mapping(ServiceGrantOrigin(ORG, "alice", "g-unknown")) == "pending"

    port = service.handle("service.connect", {"name": "models"})["service"]["localPort"]
    first = service.active_mapping(origin)
    assert first == {"loopbackHost": "127.0.0.1", "actualPort": port, "generation": first["generation"]}
    service.reconcile()
    assert service.active_mapping(origin) == first

    world["controller"] = FakeController()
    service.reconcile()
    second = service.active_mapping(origin)
    assert second["actualPort"] == port and second["generation"] > first["generation"]

    service.handle("service.disconnect", {"name": "models"})
    assert service.active_mapping(origin) == "pending"


class _StuckUnmap(FakeController):
    def unmap_service(self, name: str) -> bool:
        raise OSError("unmap refused")


def test_a_revoked_gateway_whose_teardown_failed_is_pending(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    service = manager(world, source)
    world["controller"] = _StuckUnmap()
    service.handle("service.connect", {"name": "models"})
    assert service.active_mapping(origin) != "pending"

    alice(world).revoke(org=ORG, grant_id=origin.grant_id)
    source.refresh()
    service.reconcile()

    assert service.active_mapping(origin) == "pending"


class _GatedState(FakeStatePort):
    def __init__(self) -> None:
        super().__init__()
        self.gates = {"set": threading.Event(), "remove": threading.Event()}
        for gate in self.gates.values():
            gate.set()

    def set_service_connection(self, *args: Any, **kwargs: Any) -> Any:
        assert self.gates["set"].wait(5.0)
        return super().set_service_connection(*args, **kwargs)

    def remove_service_connection(self, name: str) -> Any:
        assert self.gates["remove"].wait(5.0)
        return super().remove_service_connection(name)

    def names(self) -> set[str]:
        return {item.name for item in self.snapshot.service_connections}

    def settle(self, name: str, *, present: bool) -> None:
        deadline = time.monotonic() + 5.0
        while (name in self.names()) != present and time.monotonic() < deadline:
            time.sleep(0.005)
        assert (name in self.names()) == present


class _UnmapFailsAfter(FakeController):
    def __init__(self, allowed: int) -> None:
        super().__init__()
        self.allowed = allowed

    def unmap_service(self, name: str) -> bool:
        if self.allowed <= 0:
            raise OSError("unmap refused")
        self.allowed -= 1
        return super().unmap_service(name)


def test_a_wanted_connection_with_an_outstanding_teardown_is_pending(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = world["state"] = _GatedState()
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    service = manager(world, source)
    service.reconcile()
    service.handle("service.connect", {"name": "models"})
    monkeypatch.setattr(manager_module, "SERVICE_CONTROL_TIMEOUT_SECONDS", 0.05)
    try:
        state.gates["remove"].clear()
        state.gates["set"].clear()
        with pytest.raises(ServiceConnectError, match="remains unsettled"):
            service.handle("service.disconnect", {"name": "models"})
        world["controller"] = _UnmapFailsAfter(allowed=1)
        with pytest.raises(ServiceConnectError):
            service.handle("service.connect", {"name": "models"})

        state.gates["remove"].set()
        state.settle("models", present=False)
        service.reconcile()
        state.gates["set"].set()
        state.settle("models", present=True)
        service.reconcile()
    finally:
        for gate in state.gates.values():
            gate.set()

    [row] = service.handle("service.list", {})["services"]
    assert row["state"] == "listening"
    assert service.active_mapping(origin) == "pending"


def test_a_connection_closed_while_its_unmap_failed_is_pending(world: dict[str, Any]) -> None:
    origin = gateway_grant(world)
    source = consumer(world)
    source.refresh()
    service = manager(world, source)
    service.handle("service.connect", {"name": "models"})
    assert service.active_mapping(origin) != "pending"

    world["controller"] = _StuckUnmap(supported=False)
    service.reconcile()

    [row] = service.handle("service.list", {})["services"]
    assert row["state"] != "listening"
    assert service.active_mapping(origin) == "pending"


def test_a_grant_row_shows_its_kind_only_when_it_has_one() -> None:
    general = {"grantId": "g-1", "org": ORG, "grantor": "alice", "recipient": "@members",
               "service": {"deviceId": "device-a", "port": PORT, "name": "api"}, "effective": True}
    gateway = {**general, "service": {**general["service"], "kind": MODEL_GATEWAY_KIND}}

    assert "kind=" not in _render_grant_row(general)
    assert _render_grant_row(gateway).endswith("\tkind=model-gateway")
    received = {**gateway, "keyStored": False, "entryId": None, "connected": True, "serviceName": "models"}
    assert _render_received_grant_row(received).endswith("\tservice=models\tkind=model-gateway")


@pytest.mark.parametrize("cause", ["expiry", "revoke"])
def test_stale_gateway_guide_cannot_authorize_connect(world, cause):
    clock = world["clock"]
    origin = gateway_grant(world, expires_at_ms=clock() + 1000)
    service = manager(world, consumer(world))
    assert service.handle("service.guide", {"name": "models"})["entry"]["name"] == "models"
    if cause == "expiry":
        clock.value += 1000
    else:
        assert alice(world).revoke(org=ORG, grant_id=origin.grant_id)["revoked"] is True
        assert alice(world).revoke(org=ORG, grant_id=origin.grant_id)["revoked"] is False
    with pytest.raises(ServiceConnectError) as denied:
        service.handle("service.connect", {"name": "models"})
    assert denied.value.code == "SERVICE_NOT_REGISTERED"
    assert world["controller"].calls == []
    assert world["state"].calls == []
