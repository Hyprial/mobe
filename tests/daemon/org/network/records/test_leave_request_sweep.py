"""Authority sweep behaviour for root-org and sub-org leave requests."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceDiagnostics,
    OrgFsDirectoryStore,
    leave_request_admitted,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService
from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime

from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

OWNER = "owner@example"
BOB = "bob@example"
ROOT_ORG = "group-acme"
SUB_ORG = "group-acme-eng"


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[OrgFsRuntime]:
    """Provide an isolated local OrgFS runtime owned by the authority user."""
    orgfs = OrgFsRuntime(tmp_path / "state", node_id="node-a", author=f"user:{OWNER}")
    yield orgfs
    orgfs.close()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Provision the authority device record under an isolated home."""
    write_device_record(
        tmp_path,
        DeviceRecord(
            device_id="node-a",
            owner=OWNER,
            server_public=key("server-node-a"),
            client_public=key("client-node-a"),
        ),
    )
    return tmp_path


def _service(
    runtime: OrgFsRuntime, home: Path, sidecar: FakeMembershipSidecar
) -> OrgNetworkService:
    """Build an authority OrgNetworkService backed by the fake Tailcat sidecar."""
    return OrgNetworkService(
        fs=runtime.facade,
        home=home,
        node_id="node-a",
        owner=OWNER,
        membership_request=sidecar.membership_request,
        invalid_devices=InvalidDeviceDiagnostics(),
        read_own_address=lambda: "tcp://10.0.0.2:7447#own-psk",
        now=lambda: datetime(2026, 10, 3, 12, 0, 0, tzinfo=UTC),
    )


@contextmanager
def _as_user(runtime: OrgFsRuntime, user: str) -> Iterator[None]:
    """Temporarily set the OrgFS facade author to ``user``."""
    previous = runtime.facade.author
    runtime.facade.author = f"user:{user}"
    try:
        yield
    finally:
        runtime.facade.author = previous


def _member_users(runtime: OrgFsRuntime, space_id: str) -> set[str]:
    """Return the set of member principal URIs in ``space_id``."""
    return {row.user for row in runtime.facade.members(space_id)}


def _member_added_at(runtime: OrgFsRuntime, space_id: str, user: str) -> str:
    """Return ``added_at`` for ``user`` in ``space_id``."""
    return next(
        row.added_at
        for row in runtime.facade.members(space_id)
        if row.user == f"user:{user}"
    )


def _write_admitted_leave_request(
    runtime: OrgFsRuntime,
    store: OrgFsDirectoryStore,
    org: str,
    space_id: str,
    user: str,
) -> None:
    """Write a self-authored leave record covering ``user``'s current add."""
    record = {
        "org": org,
        "user": user,
        "deviceId": "node-b",
        "requestedAt": "2026-10-03T12:00:00Z",
        "memberAddedAt": _member_added_at(runtime, space_id, user),
    }
    with _as_user(runtime, user):
        store.put_leave_request(org, user, record)
    assert leave_request_admitted(store, lambda *_a, **_k: None, org, user) is True


def test_authority_sweep_completes_root_org_leave_request(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Authority sweep completes an admitted root-org leave and revokes the device."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    result = service.process_leave_requests(ROOT_ORG)

    assert [entry["user"] for entry in result["processed"]] == [BOB], (
        f"root-org leave was not completed: {result!r}"
    )
    assert result["skipped"] == []
    assert f"user:{BOB}" not in _member_users(runtime, space_id)
    assert f"user:{BOB}" not in _member_users(runtime, acl_space_id)
    assert BOB not in store.list_leave_requests(ROOT_ORG)

    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["tailnetId"] == space_id
    assert revoke_calls[0]["deviceIds"] == ["node-b"]
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"


def test_authority_sweep_processes_sub_org_leave_request_upper_only(
    runtime: OrgFsRuntime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authority sweep handles a sub-org leave upper-only without revoking the tailnet."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    root = service.create(ROOT_ORG)
    root_space_id = root["spaceId"]
    sub = service.create(SUB_ORG, parent=ROOT_ORG)
    sub_space_id = sub["spaceId"]
    sub_acl_space_id = sub["aclSpaceId"]

    runtime.facade.invite(root_space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(root["aclSpaceId"], f"user:{BOB}", "ro")
    runtime.facade.invite(sub_space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(sub_acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[root_space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, SUB_ORG, sub_space_id, BOB)

    operations: list[dict[str, Any]] = []
    original_removal = service._removal

    def record_removal(*args: Any, **kwargs: Any) -> dict[str, Any]:
        operation = original_removal(*args, **kwargs)
        operations.append(operation)
        return operation

    monkeypatch.setattr(service, "_removal", record_removal)

    result = service.process_leave_requests(SUB_ORG)

    assert [entry["user"] for entry in result["processed"]] == [BOB]
    assert result["processed"][0]["removedDevices"] == []
    assert result["skipped"] == []
    assert len(operations) == 1
    assert operations[0]["tailnetUnchanged"] is True
    assert f"user:{BOB}" not in _member_users(runtime, sub_space_id)
    assert f"user:{BOB}" not in _member_users(runtime, sub_acl_space_id)
    assert f"user:{BOB}" in _member_users(runtime, root_space_id)
    assert [params for op, params in sidecar.calls if op == "member-revoke"] == []
    assert sidecar.tailnets[root_space_id]["members"]["node-b"]["state"] == "active"
