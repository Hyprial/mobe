# Decisions (org-network-membership slice 4, 2026-12-11):
# - Covers authority sweep completion of admitted root-org leave requests
#   with reason 'self-leave', RemovalJournal resume after a member-revoke
#   interruption, completion despite a pre-existing stale pending-confirmation
#   preview journal, idempotent second sweep, preserved SELF_REVOKE_REFUSED /
#   LAST_AUTHORITY_REFUSED / admission / operator org.remove behaviour,
#   REVISION_CONFLICT refresh/advance vs operator no-auto-retry and
#   identity/replacement guards, and stale operator preview rejection after
#   sweep completion.
"""Authority sweep behaviour for root-org and sub-org leave requests."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from contextlib import contextmanager
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceDiagnostics,
    OrgFsDirectoryStore,
    leave_request_admitted,
)
from mobe.core.domain.cells.kinds.org.network.service import (
    OrgNetworkError,
    OrgNetworkService,
)
from tests.support.org_keys.service import make_org_network_service
from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime

from tests.support.tailnet_membership import (
    FakeMembershipSidecar,
    key,
    make_tailnet_service,
    member,
)

OWNER = "owner@example"
BOB = "bob@example"
ROOT_ORG = "group-acme"
SUB_ORG = "group-acme-eng"


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[OrgFsRuntime]:
    """Provide an isolated local OrgFS runtime owned by the authority user."""
    orgfs = OrgFsRuntime(tmp_path / "state", node_id="node-a", author=f"user:{OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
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
    runtime: OrgFsRuntime,
    home: Path,
    sidecar: FakeMembershipSidecar,
    *,
    logger: Any | None = None,
) -> OrgNetworkService:
    """Build an authority OrgNetworkService backed by the fake Tailcat sidecar."""
    return make_org_network_service(
        fs=runtime.facade,
        home=home,
        node_id="node-a",
        owner=OWNER,
        tailnet=make_tailnet_service(
            home,
            rpc=sidecar.membership_request,
            own_address=lambda: sidecar.local["address"],
        ),
        invalid_devices=InvalidDeviceDiagnostics(),
        read_own_address=lambda: "tcp://10.0.0.2:7447#own-psk",
        now=lambda: datetime(2026, 10, 3, 12, 0, 0, tzinfo=UTC),
        logger=logger,
    )


def _removal_journals(home: Path) -> list[dict[str, Any]]:
    """Read all persisted RemovalJournal JSON entries under ``home``."""
    root = home / "tailnet" / "removals"
    if not root.exists():
        return []
    return [json.loads(path.read_text()) for path in sorted(root.glob("*.json"))]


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
    assert revoke_calls[0]["reason"] == "self-leave"
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    journals = _removal_journals(home)
    assert len(journals) == 1
    assert journals[0]["phase"] == "complete"
    assert journals[0]["reason"] == "self-leave"


def test_authority_sweep_resumes_interrupted_revoke_from_removal_journal(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Next sweep finishes member-revoke via RemovalJournal when first revoke fails."""
    sidecar = FakeMembershipSidecar()
    events: list[tuple[str, dict[str, Any]]] = []
    service = _service(
        runtime,
        home,
        sidecar,
        logger=lambda _level, _domain, event, **fields: events.append((event, fields)),
    )
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    sidecar.failures["member-revoke"] = "AUTHORITY_UNREACHABLE"
    first = service.process_leave_requests(ROOT_ORG)

    assert first == {"processed": [], "skipped": [], "unbound": []}
    assert f"user:{BOB}" not in _member_users(runtime, space_id)
    assert f"user:{BOB}" not in _member_users(runtime, acl_space_id)
    assert BOB not in store.list_leave_requests(ROOT_ORG)
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "AUTHORITY_UNREACHABLE"
        for event, fields in events
    )
    mid_journals = _removal_journals(home)
    assert len(mid_journals) == 1
    assert mid_journals[0]["phase"] == "tailnet-pending"
    assert mid_journals[0]["reason"] == "self-leave"
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"

    sidecar.failures.pop("member-revoke")
    second = service.process_leave_requests(ROOT_ORG)

    assert [entry["user"] for entry in second["processed"]] == [BOB]
    assert second["processed"][0]["removedDevices"] == ["node-b"]
    assert second["skipped"] == []
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 2
    assert revoke_calls[0]["operationId"] == revoke_calls[1]["operationId"]
    assert revoke_calls[1]["reason"] == "self-leave"
    final_journals = _removal_journals(home)
    assert len(final_journals) == 1
    assert final_journals[0]["phase"] == "complete"
    assert final_journals[0]["reason"] == "self-leave"

    third = service.process_leave_requests(ROOT_ORG)
    assert third == {"processed": [], "skipped": [], "unbound": []}
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 2


def test_authority_sweep_resumes_after_unhandled_revoke_exception(
    runtime: OrgFsRuntime, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Next sweep completes member-revoke even if the first attempt raises unexpectedly."""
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

    orig_request = sidecar.membership_request
    attempts = 0

    def fail_once_on_revoke(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        nonlocal attempts
        if op == "member-revoke":
            attempts += 1
            if attempts == 1:
                raise TimeoutError("lost reply")
        return orig_request(op, params, timeout=timeout)

    monkeypatch.setattr(service._tailnet._rpc, "_rpc", fail_once_on_revoke)

    with pytest.raises(TimeoutError, match="lost reply"):
        service.process_leave_requests(ROOT_ORG)

    assert f"user:{BOB}" not in _member_users(runtime, space_id)
    assert BOB not in store.list_leave_requests(ROOT_ORG)
    mid_journals = _removal_journals(home)
    assert len(mid_journals) == 1
    assert mid_journals[0]["phase"] == "tailnet-pending"
    assert mid_journals[0]["reason"] == "self-leave"

    resumed = service.process_leave_requests(ROOT_ORG)
    assert [entry["user"] for entry in resumed["processed"]] == [BOB]
    assert resumed["processed"][0]["removedDevices"] == ["node-b"]
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["operationId"] == mid_journals[0]["operationId"]
    assert revoke_calls[0]["reason"] == "self-leave"


@pytest.mark.parametrize("stop_at", ["directory-write", "device-revoke"])
def test_interrupted_root_leave_keeps_an_invitation_issued_before_the_retry(
    runtime: OrgFsRuntime, home: Path, monkeypatch: pytest.MonkeyPatch, stop_at: str
) -> None:
    """The retry reuses the journaled operation, so it closes only the links of the first attempt."""
    from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2, VerifiedMailboxRequest
    from mobe.core.domain.cells.kinds.org.network.request.invitations import (
        AccountInvitation, register_invitation, resolve_proof,
    )
    from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock

    class Interrupted(BaseException):
        pass

    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(created["aclSpaceId"], f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")
    _write_admitted_leave_request(runtime, OrgFsDirectoryStore(runtime.facade), ROOT_ORG, space_id, BOB)

    now = int(service._now().timestamp() * 1000)
    expiry = now + 60_000
    address = OrgAddressV2(space_id, "https://issuer.example.test", "leave-case", sidecar.local["serverPublic"])

    def issue() -> AccountInvitation:
        invitation = AccountInvitation.create(address, expiry)
        with mailbox_space_lock(home, space_id):
            register_invitation(home, invitation, tailnet_id=space_id, now_ms=now)
        return invitation

    def answer(invitation: AccountInvitation, name: str) -> object:
        peer = key(name)
        proof = VerifiedMailboxRequest(
            f"req-{name}", address.mailbox_id, address.issuer, "bob-sub", BOB, peer, now, expiry,
            invitation.nonce("bob-sub", BOB, peer),
        )
        return resolve_proof(home, space_id, space_id, proof, now_ms=now, reserve=False)

    def interrupt(*_args: Any, **_kwargs: Any) -> None:
        raise Interrupted

    old = issue()
    assert answer(old, "old") == expiry
    with monkeypatch.context() as patch:
        if stop_at == "directory-write":
            patch.setattr(service, "_remove_orgfs_member", interrupt)
        else:
            original = sidecar.membership_request

            def stop_revoke(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
                return interrupt() if op == "member-revoke" else original(op, params, timeout=timeout)

            patch.setattr(service._tailnet._rpc, "_rpc", stop_revoke)
        with pytest.raises(Interrupted):
            service.process_leave_requests(ROOT_ORG)
    first = _removal_journals(home)
    assert [row["phase"] for row in first] == ["orgfs-pending" if stop_at == "directory-write" else "tailnet-pending"]
    assert answer(old, "old") == "INVITE_WITHDRAWN"

    fresh = issue()
    resumed = _service(runtime, home, sidecar).process_leave_requests(ROOT_ORG)

    assert [entry["user"] for entry in resumed["processed"]] == [BOB]
    final = _removal_journals(home)
    assert [(row["operationId"], row["phase"]) for row in final] == [(first[0]["operationId"], "complete")]
    assert answer(old, "old") == "INVITE_WITHDRAWN"
    assert answer(fresh, "fresh") == expiry


@pytest.mark.parametrize("stale_targets", [False, True], ids=["matching-preview", "stale-targets"])
def test_authority_sweep_completes_despite_stale_pending_confirmation_journal(
    runtime: OrgFsRuntime, home: Path, stale_targets: bool
) -> None:
    """A leftover pending-confirmation preview journal does not deadlock the leave sweep."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    if stale_targets:
        sidecar.tailnets[space_id]["members"]["node-old"] = member(BOB, "node-old")
    else:
        sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    legacy_preview = service.remove(ROOT_ORG, f"user:{BOB}", confirmed=False)
    assert legacy_preview["phase"] == "pending-confirmation"
    assert legacy_preview["reason"] == "operator-removal"

    if stale_targets:
        del sidecar.tailnets[space_id]["members"]["node-old"]
        sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    result = service.process_leave_requests(ROOT_ORG)

    assert [entry["user"] for entry in result["processed"]] == [BOB]
    assert result["processed"][0]["removedDevices"] == ["node-b"]
    assert result["skipped"] == []
    assert f"user:{BOB}" not in _member_users(runtime, space_id)
    assert f"user:{BOB}" not in _member_users(runtime, acl_space_id)
    assert BOB not in store.list_leave_requests(ROOT_ORG)
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["deviceIds"] == ["node-b"]
    assert revoke_calls[0]["reason"] == "self-leave"
    journals = _removal_journals(home)
    assert len(journals) == 1
    assert journals[0]["phase"] == "complete"
    assert journals[0]["reason"] == "self-leave"


def test_authority_sweep_is_idempotent_after_completion(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """A second sweep after completion makes no second member-revoke and reports nothing."""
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

    first = service.process_leave_requests(ROOT_ORG)
    assert [entry["user"] for entry in first["processed"]] == [BOB]
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1

    second = service.process_leave_requests(ROOT_ORG)
    assert second == {"processed": [], "skipped": [], "unbound": []}
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1


def test_authority_sweep_refuses_self_revoke_and_authority_device(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Authority sweep never revokes its own device (SELF_REVOKE_REFUSED / LAST_AUTHORITY_REFUSED)."""
    sidecar = FakeMembershipSidecar()
    events: list[tuple[str, dict[str, Any]]] = []
    service = _service(
        runtime,
        home,
        sidecar,
        logger=lambda _level, _domain, event, **fields: events.append((event, fields)),
    )
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    store = OrgFsDirectoryStore(runtime.facade)

    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, OWNER)
    result_auth = service.process_leave_requests(ROOT_ORG)

    assert result_auth == {"processed": [], "skipped": [], "unbound": []}
    assert f"user:{OWNER}" in _member_users(runtime, space_id)
    assert sidecar.tailnets[space_id]["members"]["node-a"]["state"] == "active"
    assert [params for op, params in sidecar.calls if op == "member-revoke"] == []
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "LAST_AUTHORITY_REFUSED"
        for event, fields in events
    )

    events.clear()
    sidecar.tailnets[space_id]["authority"]["deviceId"] = "node-other"
    result_self = service.process_leave_requests(ROOT_ORG)

    assert result_self == {"processed": [], "skipped": [], "unbound": []}
    assert f"user:{OWNER}" in _member_users(runtime, space_id)
    assert sidecar.tailnets[space_id]["members"]["node-a"]["state"] == "active"
    assert [params for op, params in sidecar.calls if op == "member-revoke"] == []
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "SELF_REVOKE_REFUSED"
        for event, fields in events
    )


def test_authority_sweep_keeps_admission_and_operator_remove_unchanged(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Stale memberAddedAt is still rejected, and operator org.remove stays preview-then-confirm."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")
    store = OrgFsDirectoryStore(runtime.facade)

    with _as_user(runtime, BOB):
        store.put_leave_request(
            ROOT_ORG,
            BOB,
            {
                "org": ROOT_ORG,
                "user": BOB,
                "deviceId": "node-b",
                "requestedAt": "2026-10-03T12:00:00Z",
                "memberAddedAt": "1999-01-01T00:00:00Z",
            },
        )
    assert service.process_leave_requests(ROOT_ORG) == {
        "processed": [],
        "skipped": [],
        "unbound": [],
    }
    assert f"user:{BOB}" in _member_users(runtime, space_id)
    assert [params for op, params in sidecar.calls if op == "member-revoke"] == []

    preview = service.remove(ROOT_ORG, BOB, confirmed=False)
    assert preview["phase"] == "pending-confirmation"
    assert preview["reason"] == "operator-removal"
    assert preview["deviceIds"] == ["node-b"]
    assert f"user:{BOB}" in _member_users(runtime, space_id)
    assert [params for op, params in sidecar.calls if op == "member-revoke"] == []

    completed = service.remove(
        ROOT_ORG,
        BOB,
        confirmed=True,
        operation_id=preview["operationId"],
        device_ids=preview["deviceIds"],
    )
    assert completed["phase"] == "complete"
    assert completed["reason"] == "operator-removal"
    assert f"user:{BOB}" not in _member_users(runtime, space_id)
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["reason"] == "operator-removal"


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


def test_self_leave_revision_conflict_advances_on_next_sweep(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Self-leave journal stopped by REVISION_CONFLICT advances on the next sweep for original targets only."""
    sidecar = FakeMembershipSidecar()
    events: list[tuple[str, dict[str, Any]]] = []
    service = _service(
        runtime,
        home,
        sidecar,
        logger=lambda _level, _domain, event, **fields: events.append((event, fields)),
    )
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")
    old_revision = sidecar.tailnets[space_id]["revision"]

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    sidecar.failures["member-revoke"] = "REVISION_CONFLICT"
    first = service.process_leave_requests(ROOT_ORG)

    assert first == {"processed": [], "skipped": [], "unbound": []}
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "REVISION_CONFLICT"
        for event, fields in events
    )
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"
    mid_journals = _removal_journals(home)
    assert len(mid_journals) == 1
    assert mid_journals[0]["phase"] == "revision-conflict"
    assert mid_journals[0]["revisionConflictProof"] == "authority-rejected-before-commit"
    assert mid_journals[0]["reason"] == "self-leave"
    orig_op_id = mid_journals[0]["operationId"]

    sidecar.failures.pop("member-revoke")
    new_revision = old_revision + 1
    sidecar.tailnets[space_id]["revision"] = new_revision
    sidecar.tailnets[space_id]["members"]["node-b-extra"] = member(BOB, "node-b-extra")

    second = service.process_leave_requests(ROOT_ORG)

    assert [entry["user"] for entry in second["processed"]] == [BOB]
    assert second["processed"][0]["removedDevices"] == ["node-b"]
    assert second["skipped"] == []
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "tombstone"
    assert sidecar.tailnets[space_id]["members"]["node-b-extra"]["state"] == "active"

    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 2
    assert revoke_calls[0]["operationId"] == orig_op_id
    assert revoke_calls[1]["operationId"] == orig_op_id
    assert revoke_calls[1]["deviceIds"] == ["node-b"]
    assert revoke_calls[1]["expectedRevision"] == new_revision
    assert revoke_calls[1]["reason"] == "self-leave"

    final_journals = _removal_journals(home)
    assert len(final_journals) == 1
    assert final_journals[0]["phase"] == "complete"
    assert final_journals[0]["reason"] == "self-leave"
    assert len(final_journals[0]["revisionAudit"]) == 1
    audit = final_journals[0]["revisionAudit"][-1]
    assert audit["oldRevision"] == old_revision
    assert audit["newRevision"] == new_revision
    assert audit["remainingDeviceIds"] == ["node-b"]
    assert audit["unselectedDeviceIds"] == ["node-b-extra"]
    assert audit["operatorDeviceId"] == "node-a"

    third = service.process_leave_requests(ROOT_ORG)
    assert third == {"processed": [], "skipped": [], "unbound": []}
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 2


def test_operator_revision_conflict_does_not_auto_advance_on_sweep_or_retry(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Operator org.remove REVISION_CONFLICT is never advanced by sweep or old-confirmation retry."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    preview = service.remove(ROOT_ORG, BOB, confirmed=False)
    assert preview["phase"] == "pending-confirmation"
    assert preview["reason"] == "operator-removal"
    assert preview["deviceIds"] == ["node-b"]

    new_revision = sidecar.tailnets[space_id]["revision"] + 1
    sidecar.tailnets[space_id]["revision"] = new_revision
    with pytest.raises(OrgNetworkError) as conflict:
        service.remove(
            ROOT_ORG,
            BOB,
            confirmed=True,
            operation_id=preview["operationId"],
            device_ids=preview["deviceIds"],
        )
    assert conflict.value.code == "REVISION_CONFLICT"
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"

    swept = service.process_leave_requests(ROOT_ORG)
    assert swept == {"processed": [], "skipped": [], "unbound": []}
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    mid_journals = _removal_journals(home)
    assert len(mid_journals) == 1
    assert mid_journals[0]["phase"] == "revision-conflict"
    assert mid_journals[0]["reason"] == "operator-removal"
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"

    retried = service.remove(
        ROOT_ORG,
        BOB,
        confirmed=True,
        operation_id=preview["operationId"],
        device_ids=preview["deviceIds"],
    )
    assert retried["phase"] == "revision-confirmation"
    assert retried["revisionRefresh"]["newRevision"] == new_revision
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"

    swept_again = service.process_leave_requests(ROOT_ORG)
    assert swept_again == {"processed": [], "skipped": [], "unbound": []}
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    after_journals = _removal_journals(home)
    assert len(after_journals) == 1
    assert after_journals[0]["phase"] == "revision-confirmation"
    assert after_journals[0]["reason"] == "operator-removal"


def test_self_leave_revision_conflict_blocks_on_changed_target_identity(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Self-leave conflict refresh refuses to revoke when a target device's identity changed."""
    sidecar = FakeMembershipSidecar()
    events: list[tuple[str, dict[str, Any]]] = []
    service = _service(
        runtime,
        home,
        sidecar,
        logger=lambda _level, _domain, event, **fields: events.append((event, fields)),
    )
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    sidecar.failures["member-revoke"] = "REVISION_CONFLICT"
    assert service.process_leave_requests(ROOT_ORG) == {
        "processed": [],
        "skipped": [],
        "unbound": [],
    }
    assert _removal_journals(home)[0]["phase"] == "revision-conflict"
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1

    sidecar.failures.pop("member-revoke")
    sidecar.tailnets[space_id]["revision"] += 1
    sidecar.tailnets[space_id]["members"]["node-b"]["masterPublic"] = key("rotated-master-node-b")
    events.clear()

    second = service.process_leave_requests(ROOT_ORG)

    assert second == {"processed": [], "skipped": [], "unbound": []}
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "MEMBER_CONFLICT"
        for event, fields in events
    )
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    assert _removal_journals(home)[0]["phase"] == "revision-conflict"
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"


def test_self_leave_revision_conflict_blocks_on_replacement_incarnation(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Self-leave conflict refresh refuses to revoke when a replacement device reuses target keys."""
    sidecar = FakeMembershipSidecar()
    events: list[tuple[str, dict[str, Any]]] = []
    service = _service(
        runtime,
        home,
        sidecar,
        logger=lambda _level, _domain, event, **fields: events.append((event, fields)),
    )
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    sidecar.failures["member-revoke"] = "REVISION_CONFLICT"
    assert service.process_leave_requests(ROOT_ORG) == {
        "processed": [],
        "skipped": [],
        "unbound": [],
    }
    assert _removal_journals(home)[0]["phase"] == "revision-conflict"
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1

    sidecar.failures.pop("member-revoke")
    sidecar.tailnets[space_id]["revision"] += 1
    replacement = dict(sidecar.tailnets[space_id]["members"]["node-b"])
    replacement["deviceId"] = "node-b-replacement"
    sidecar.tailnets[space_id]["members"]["node-b-replacement"] = replacement
    events.clear()

    second = service.process_leave_requests(ROOT_ORG)

    assert second == {"processed": [], "skipped": [], "unbound": []}
    assert any(
        event == "org.leaves.removal-failed" and fields.get("code") == "MEMBER_CONFLICT"
        for event, fields in events
    )
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
    assert _removal_journals(home)[0]["phase"] == "revision-conflict"
    assert sidecar.tailnets[space_id]["members"]["node-b"]["state"] == "active"
    assert sidecar.tailnets[space_id]["members"]["node-b-replacement"]["state"] == "active"


def test_stale_operator_preview_fails_after_sweep_completes_self_leave(
    runtime: OrgFsRuntime, home: Path
) -> None:
    """Confirming an operator preview after sweep completes self-leave raises REMOVAL_CONFIRMATION_STALE."""
    sidecar = FakeMembershipSidecar()
    service = _service(runtime, home, sidecar)
    created = service.create(ROOT_ORG)
    space_id = created["spaceId"]
    acl_space_id = created["aclSpaceId"]

    runtime.facade.invite(space_id, f"user:{BOB}", "rw")
    runtime.facade.invite(acl_space_id, f"user:{BOB}", "ro")
    sidecar.tailnets[space_id]["members"]["node-b"] = member(BOB, "node-b")

    preview = service.remove(ROOT_ORG, BOB, confirmed=False)
    assert preview["phase"] == "pending-confirmation"
    assert preview["reason"] == "operator-removal"
    assert preview["deviceIds"] == ["node-b"]

    store = OrgFsDirectoryStore(runtime.facade)
    _write_admitted_leave_request(runtime, store, ROOT_ORG, space_id, BOB)

    swept = service.process_leave_requests(ROOT_ORG)
    assert [entry["user"] for entry in swept["processed"]] == [BOB]
    assert swept["processed"][0]["removedDevices"] == ["node-b"]
    assert swept["skipped"] == []
    revoke_calls = [params for op, params in sidecar.calls if op == "member-revoke"]
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["reason"] == "self-leave"
    journals = _removal_journals(home)
    assert len(journals) == 1
    assert journals[0]["phase"] == "complete"
    assert journals[0]["reason"] == "self-leave"

    with pytest.raises(OrgNetworkError) as stale:
        service.remove(
            ROOT_ORG,
            BOB,
            confirmed=True,
            operation_id=preview["operationId"],
            device_ids=preview["deviceIds"],
        )
    assert stale.value.code == "REMOVAL_CONFIRMATION_STALE"
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1

    repreview = service.remove(ROOT_ORG, BOB, confirmed=False)
    assert repreview["phase"] == "complete"
    assert repreview["reason"] == "self-leave"
    assert len([params for op, params in sidecar.calls if op == "member-revoke"]) == 1
