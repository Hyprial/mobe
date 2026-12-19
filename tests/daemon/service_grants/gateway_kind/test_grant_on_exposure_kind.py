"""A grant reads the exposure it targets and records a model-gateway kind.

Decision (D4 slice 2, owner via t1rd 2026-12-07): the model gateway is
authorized by the mobe service grant, not by a Magpie key, so service.grant
issues a grant on a model-gateway exposure exactly as on any other and copies
the kind into service.kind. The document stays at schemaVersion 1: kind is an
optional field, absent for a general service, so a general grant is written
byte for byte as before. A reader refuses a kind it does not know, or an
explicit null, per document. The exposure is looked up before the org
directory is read.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
import json
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.service_grants import (
    ExposureRef,
    ServiceGrantService,
    load_org_service_grants,
)
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.domain.cells.service_grants import models as grant_models
from mobe.core.edge.api.request_catalog.service import schemas as grant_schemas
from mobe.core.edge.services.forwarding.store import ExposureStore
from mobe.identity import DirectoryDevice
from mobe.kernel import EXPOSURE_KINDS, DaemonRequestError, ipc_errors

from tests.daemon.service_grants.test_ipc_and_cli import _RouterApp
from tests.daemon.service_grants.test_service_grants_core import ORG, harness

_FIXTURES = (harness,)
GATEWAY_PORT = 8500
GATEWAY = {
    "port": GATEWAY_PORT,
    "target": "tcp:127.0.0.1:3425",
    "proxyProtocol": "none",
    "kind": "model-gateway",
}


def test_a_grant_on_a_model_gateway_exposure_records_the_kind(
    harness: dict[str, Any],
) -> None:
    """Every recipient form is granted, and the document and the view carry the kind."""

    service: ServiceGrantService = harness["service"]
    store: OrgFsDirectoryStore = harness["store"]
    harness["exposures"].set(GATEWAY)

    for device in ("bob/device-b", "@members"):
        created = service.grant(org=ORG, port=GATEWAY_PORT, device=device, name="models", protocol="http")
        raw = store.read_service_grant(ORG, "alice", created["grant"]["grantId"])
        assert raw is not None and raw["schemaVersion"] == 1
        assert raw["service"]["kind"] == "model-gateway"
        assert created["grant"]["service"]["kind"] == "model-gateway"

    loaded = load_org_service_grants(store, ORG)
    assert sorted(item.grant.service.kind for item in loaded) == ["model-gateway", "model-gateway"]
    assert sum(event[2] == "service.grant.created" for event in harness["events"]) == 2


def test_an_unexposed_port_is_refused_before_the_directory_is_read(harness: dict[str, Any]) -> None:
    with pytest.raises(DaemonRequestError) as refused:
        harness["service"].grant(org="group-nowhere", port=9999, device="bob/device-b")
    assert refused.value.code == ipc_errors.SERVICE_NOT_REGISTERED


@pytest.mark.parametrize("kind", ["other", None, 1])
def test_a_reader_refuses_an_unknown_or_null_service_kind(harness: dict[str, Any], kind: object) -> None:
    store: OrgFsDirectoryStore = harness["store"]
    created = harness["service"].grant(org=ORG, port=8447, device="bob/device-b")
    grant_id = created["grant"]["grantId"]
    raw = store.read_service_grant(ORG, "alice", grant_id)
    assert raw is not None
    raw["service"]["kind"] = kind
    store.put_service_grant(ORG, "alice", grant_id, raw)

    assert load_org_service_grants(store, ORG) == ()


def test_the_grant_kinds_are_the_exposure_kinds() -> None:
    assert grant_models.EXPOSURE_KINDS is EXPOSURE_KINDS
    declared = grant_schemas.GRANT_ENDPOINT["properties"]["kind"]
    assert declared == {"enum": sorted(EXPOSURE_KINDS)}
    assert "kind" not in grant_schemas.GRANT_ENDPOINT["required"]


def test_a_grant_on_a_general_exposure_writes_the_unchanged_v1_document(
    harness: dict[str, Any],
) -> None:
    """The stored document has schemaVersion 1 and the five service fields, nothing more."""

    service: ServiceGrantService = harness["service"]
    store: OrgFsDirectoryStore = harness["store"]

    created = service.grant(org=ORG, port=8447, device="bob/device-b", name="svc", protocol="http")
    grant_id = created["grant"]["grantId"]
    raw = store.read_service_grant(ORG, "alice", grant_id)

    assert raw is not None
    assert raw["schemaVersion"] == 1
    assert set(raw) == {
        "schemaVersion", "grantId", "service", "recipient", "grantedAtMs",
        "expiresAtMs", "revokedAtMs", "updatedAtMs", "credential",
    }
    assert raw["service"] == {
        "deviceId": "device-a", "port": 8447, "name": "svc", "protocol": "http", "note": None,
    }
    assert set(created["grant"]["service"]) == {"deviceId", "port", "name", "protocol", "note"}


def test_a_stored_exposure_with_an_unknown_kind_is_not_registered(
    harness: dict[str, Any], tmp_path: Path
) -> None:
    """An exposure the store rejected cannot be granted, under any kind it claims."""

    path = tmp_path / "network-exposures.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["exposures"].append(
        {"port": 8600, "target": "tcp:127.0.0.1:8600", "proxyProtocol": "none", "kind": "other"}
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(DaemonRequestError) as refused:
        harness["service"].grant(org=ORG, port=8600, device="bob/device-b")

    assert refused.value.code == ipc_errors.SERVICE_NOT_REGISTERED
    assert [item["exposure"]["port"] for item in harness["exposures"].rejected()] == [8600]


def test_exposure_ref_reads_the_port_and_the_kind_of_one_record() -> None:
    """A missing kind is a general exposure; a missing port has no reference."""

    items = (
        {"port": 8447, "target": "tcp:127.0.0.1:8447", "proxyProtocol": "none"},
        GATEWAY,
    )

    assert ExposureRef.find(items, 8447) == ExposureRef(port=8447, kind=None)
    assert ExposureRef.find(items, GATEWAY_PORT) == ExposureRef(port=GATEWAY_PORT, kind="model-gateway")
    assert ExposureRef.find(items, 9999) is None


class _BrokenExposures:
    def list(self) -> list[dict[str, object]]:
        raise OSError("/private/state/network-exposures.json")


def _router(tmp_path: Path, exposures: Any) -> tuple[_RouterApp, OrgFsRuntime]:
    runtime = OrgFsRuntime(tmp_path / "orgfs", node_id="device-a", author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    store = OrgFsDirectoryStore(runtime.facade)
    space = runtime.facade.create_space(ORG)
    runtime.facade.invite(space.space_id, "user:bob", "rw")
    store.ensure_org_directory_roots(ORG)
    store.put_device(
        ORG,
        DirectoryDevice(
            device_id="device-a",
            owner="alice",
            server_public="nodekey:server-device-a",
            client_public="nodekey:client-device-a",
            address="tcp://127.0.0.1:7447#a-psk",
            key_generation=1,
            updated_at="2026-11-26T00:00:00+00:00",
        ),
    )
    return _RouterApp(tmp_path, runtime, exposures), runtime


def test_the_router_grants_a_model_gateway_and_hides_a_broken_store(tmp_path: Path) -> None:
    """Through the IPC router: a gateway grant carries the kind; a broken store names no path."""

    exposures = ExposureStore(tmp_path / "exposures.json")
    exposures.set(GATEWAY)
    app, runtime = _router(tmp_path, exposures)
    try:
        gateway = app.handle("service.grant", {"org": ORG, "port": GATEWAY_PORT, "device": "@members"})
        assert gateway["grant"]["service"]["kind"] == "model-gateway"

        app._exposure_store = _BrokenExposures()
        with pytest.raises(DaemonRequestError) as broken:
            app.handle("service.grant", {"org": ORG, "port": GATEWAY_PORT, "device": "@members"})
        assert broken.value.code == ipc_errors.SERVICE_UNAVAILABLE
        assert "/private" not in str(broken.value)
        assert "OSError" in str(broken.value)
    finally:
        runtime.close()
