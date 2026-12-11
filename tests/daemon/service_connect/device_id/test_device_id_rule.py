"""Shared device-id validation rule across kernel, request catalog, and service layers.

Decision (service device-id rule, 2026-12-11): service-layer device ids follow
the one shared rule defined in the kernel next to ``mint_node_id``
(``^[A-Za-z0-9][A-Za-z0-9._:-]*$``, length 1..200 in the service layer), while
service names retain ``SERVICE_NAME_PATTERN`` (``[a-z0-9][a-z0-9_-]{0,62}``).
Both Python and Go read ``contract/service-connect/device-id-samples.json`` so
their validation tables stay identical row for row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import pytest

from mobe import kernel
from mobe.core.edge.api.request_catalog.onboarding.schemas import DEVICE_ID
from mobe.core.edge.services.forwarding.services import (
    ServiceControlError,
    map_service_request,
    unmap_service_request,
    validate_service_mapping,
)
from mobe.core.edge.services.service_connect.models import (
    CatalogEntry,
    ProtectedDevice,
    ServiceConnectError,
)
from mobe.core.runtime.agent.desired_state.services import ServiceRegistryEntry
from mobe.kernel import DesiredStateError
from mobe.kernel.impl.primitives.node_identity import mint_node_id

ROOT = Path(__file__).resolve().parents[4]
SAMPLES_PATH = ROOT / "contract" / "service-connect" / "device-id-samples.json"
SAMPLES_DOC = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
SAMPLES: tuple[tuple[str, bool, str], ...] = tuple(
    (row["id"], row["valid"], row["label"]) for row in SAMPLES_DOC["samples"]
)
SERVER_PUBLIC = "nodekey:" + "0123456789abcdef" * 4
ADDRESS = "tcPlaceholderAddressForDeviceIdTests"


def _protected_payload(device_id: object) -> dict[str, Any]:
    return {
        "deviceId": device_id,
        "serverPublic": SERVER_PUBLIC,
        "address": ADDRESS,
        "generation": 1,
        "ports": [8080],
        "enabled": True,
    }


def _catalog_payload(*, name: object = "api", device_id: object = "sub2api") -> dict[str, Any]:
    return {
        "name": name,
        "deviceId": device_id,
        "remotePort": 8080,
        "protocol": "tcp",
        "localPort": None,
        "usage": None,
        "env": {},
        "auth": "none",
        "guide": "connect over tcp",
    }


def _mapping_payload(*, name: object = "api", device_id: object = "sub2api") -> dict[str, Any]:
    return {
        "name": name,
        "deviceId": device_id,
        "remotePort": 8080,
        "recordGeneration": 1,
        "localPort": 18080,
        "activeConnections": 0,
        "path": "unknown",
        "pathDetail": None,
        "observedAtMs": None,
        "lastDialState": "unknown",
        "lastDialMs": None,
        "lastError": None,
        "lastErrorAtMs": None,
    }


def test_shared_device_id_constants_drive_catalog_schema_and_match_minted_id(tmp_path: Path) -> None:
    pattern = kernel.DEVICE_ID_PATTERN
    max_length = kernel.DEVICE_ID_MAX_LENGTH
    validator_fn = kernel.is_valid_device_id

    assert DEVICE_ID["pattern"] is pattern or DEVICE_ID["pattern"] == pattern
    assert DEVICE_ID["maxLength"] == max_length == 200
    assert DEVICE_ID["minLength"] == 8
    assert SAMPLES_DOC["pattern"] == pattern
    assert SAMPLES_DOC["maxLength"] == max_length

    minted = mint_node_id(tmp_path)
    assert validator_fn(minted) is True
    assert list(Draft202012Validator(DEVICE_ID).iter_errors(minted)) == []


@pytest.mark.parametrize(
    ("device_id", "expected", "label"),
    SAMPLES,
    ids=[row[2] for row in SAMPLES],
)
def test_cross_language_device_id_samples(device_id: str, expected: bool, label: str) -> None:
    if expected:
        assert ProtectedDevice.from_json(_protected_payload(device_id)).device_id == device_id
        assert CatalogEntry.from_json(_catalog_payload(device_id=device_id)).device_id == device_id
        assert ServiceRegistryEntry.from_json(_catalog_payload(device_id=device_id)).device_id == device_id
        mapped_req = map_service_request(
            "req-1", "api", device_id, ADDRESS, SERVER_PUBLIC, 8080, 1, 0
        )
        assert mapped_req["deviceId"] == device_id
        mapped_obs = validate_service_mapping(_mapping_payload(device_id=device_id))
        assert mapped_obs["deviceId"] == device_id
    else:
        with pytest.raises(ServiceConnectError):
            ProtectedDevice.from_json(_protected_payload(device_id))
        with pytest.raises(ServiceConnectError):
            CatalogEntry.from_json(_catalog_payload(device_id=device_id))
        with pytest.raises(DesiredStateError):
            ServiceRegistryEntry.from_json(_catalog_payload(device_id=device_id))
        with pytest.raises(ServiceControlError):
            map_service_request("req-1", "api", device_id, ADDRESS, SERVER_PUBLIC, 8080, 1, 0)
        with pytest.raises(ServiceControlError):
            validate_service_mapping(_mapping_payload(device_id=device_id))
    assert kernel.is_valid_device_id(device_id) is expected, label


@pytest.mark.parametrize("bad_value", [None, 123, True, ["d.0123456789abcdef0123456789abcdef"], {"id": "a"}])
def test_non_string_device_id_is_rejected(bad_value: Any) -> None:
    with pytest.raises(ServiceConnectError):
        ProtectedDevice.from_json(_protected_payload(bad_value))
    with pytest.raises(ServiceConnectError):
        CatalogEntry.from_json(_catalog_payload(device_id=bad_value))
    with pytest.raises(DesiredStateError):
        ServiceRegistryEntry.from_json(_catalog_payload(device_id=bad_value))
    with pytest.raises(ServiceControlError):
        map_service_request("req-1", "api", bad_value, ADDRESS, SERVER_PUBLIC, 8080, 1, 0)
    with pytest.raises(ServiceControlError):
        validate_service_mapping(_mapping_payload(device_id=bad_value))
    assert kernel.is_valid_device_id(bad_value) is False


@pytest.mark.parametrize("bad_name", ["svc.dot", "API", "svc:colon", "a" * 64, ".svc", ""])
def test_service_name_still_rejects_dots_colons_uppercase_and_overlong(bad_name: str) -> None:
    minted = "d." + "0123456789abcdef" * 2
    with pytest.raises(ServiceConnectError):
        CatalogEntry.from_json(_catalog_payload(name=bad_name, device_id=minted))
    with pytest.raises(DesiredStateError):
        ServiceRegistryEntry.from_json(_catalog_payload(name=bad_name, device_id=minted))
    with pytest.raises(ServiceControlError):
        map_service_request("req-1", bad_name, minted, ADDRESS, SERVER_PUBLIC, 8080, 1, 0)
    with pytest.raises(ServiceControlError):
        unmap_service_request("req-1", bad_name)
    with pytest.raises(ServiceControlError):
        validate_service_mapping(_mapping_payload(name=bad_name, device_id=minted))
