"""OC7 lifecycle through the daemon IPC entry points and the method registry.

D5 (contract OC0 §3.9): a legacy org whose org cell was never created must
not be backfilled by ``org.repair --apply``, a repeated ``org.create``,
``org.invite`` or a roster read. The named lifecycle errors must reach the
wire with their own codes rather than being rewritten to ``DAEMON_ERROR`` by
the registry's declared-error check. The actor path must also reach an org
whose OrgFS marker is deleted while its tailnet is still open.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.domain.cells.kinds.org.cell_actor import org_cell_actors
from mobe.core.domain.cells.kinds.org.network.ipc import (
    _build_service,
    ipc_org_create,
    ipc_org_delete,
    ipc_org_invite,
    ipc_org_network,
    ipc_org_repair,
)
from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2, RequestMailboxPorts, read_private_mailbox
from mobe.core.domain.cells.kinds.org.network.request.invitations import (
    AccountInvitation, invitation_box, register_invitation,
)
from mobe.core.domain.cells.kinds.org.network.request.store import write_private_mailbox
from mobe.core.domain.cells.kinds.org.network.state import begin_org_create
from mobe.core.domain.cells.kinds.user.interface import LocalMailbox, MailboxUnavailable
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog.registry import _build_registry
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError, ipc_errors, keyed_cell_id

from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    _OrgApp,
)
from tests.support.org_keys import create_params, org_key
from tests.support.tailnet_membership import key

ORG = org_key("acme")


@pytest.fixture
def app(tmp_path: Path):
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
    )
    yield app
    app.close()


def _org_cell(app: _OrgApp, space_id: str):
    runtime = cell_runtime(app)
    assert runtime is not None
    return runtime.lookup(keyed_cell_id("org", runtime.identity.authority, space_id))


def _legacy_org(app: _OrgApp) -> str:
    service = _build_service(app)
    service._ensure_owner_cell = None
    return service.create(ORG)["spaceId"]


def _wire_code(app: _OrgApp, method: str, params: dict) -> str:
    with pytest.raises(DaemonRequestError) as raised:
        _build_registry().invoke(app, method, params)
    return raised.value.code


def test_never_created_org_cell_is_not_backfilled(app: _OrgApp) -> None:
    space_id = _legacy_org(app)
    assert _org_cell(app, space_id) is None

    view = ipc_org_network(app, {})
    assert any(
        problem.get("org") == ORG and problem.get("reason") == "org-cell-unbound"
        for problem in view["dataProblems"]
    )
    ipc_org_repair(app, {"org": ORG, "apply": True})
    assert _org_cell(app, space_id) is None
    ipc_org_create(app, create_params(ORG))
    assert _org_cell(app, space_id) is None
    org_cell_actors(app).for_org(ORG).roster()
    assert _org_cell(app, space_id) is None
    with pytest.raises(DaemonRequestError) as refused:
        ipc_org_invite(app, {"org": ORG})
    assert refused.value.code == "ORG_CELL_UNBOUND"
    assert _org_cell(app, space_id) is None


def test_unbound_error_keeps_its_code_on_the_wire(app: _OrgApp) -> None:
    _legacy_org(app)

    assert _wire_code(app, "org.invite", {"org": ORG}) == "ORG_CELL_UNBOUND"


def test_deletion_errors_keep_their_codes_on_the_wire(app: _OrgApp) -> None:
    ipc_org_create(app, create_params(ORG))
    registry = _build_registry()
    preview = registry.invoke(app, "org.delete", {"org": ORG})

    assert (
        _wire_code(
            app,
            "org.delete",
            {"org": ORG, "confirmed": True, "operationId": "not-the-preview"},
        )
        == "REMOVAL_CONFIRMATION_STALE"
    )
    done = registry.invoke(
        app,
        "org.delete",
        {"org": ORG, "confirmed": True, "operationId": preview["operationId"]},
    )
    assert done["phase"] == "complete"
    assert _wire_code(app, "org.create", create_params(ORG)) == "ORG_ALREADY_DELETED"


def test_owner_leave_with_marker_deleted_and_tailnet_open_is_refused(
    app: _OrgApp,
) -> None:
    created = ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(ORG, {"state": "deleted"})

    assert (
        _wire_code(app, "org.leave", {"org": ORG, "confirmed": True})
        == "LAST_AUTHORITY_REFUSED"
    )
    tailnet = app._forwarding_supervisor.tailnets[created["spaceId"]]
    assert not tailnet.get("closed")


def test_authority_finishes_a_marker_deleted_org_through_the_actor(
    app: _OrgApp,
) -> None:
    created = ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(ORG, {"state": "deleted"})

    preview = ipc_org_delete(app, {"org": ORG})
    assert preview["phase"] == "pending-confirmation"
    done = ipc_org_delete(
        app, {"org": ORG, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert done["phase"] == "complete"
    assert app._forwarding_supervisor.tailnets[created["spaceId"]]["closed"] is True


class _Mailboxes:
    """An issuer port holding the deleted organization's two mailboxes and another org's."""

    def __init__(self, space_id: str) -> None:
        now = int(time.time() * 1000)
        self.rows = [
            LocalMailbox(space_id, "mbx-public", now), LocalMailbox("invite:" + space_id, "mbx-invite", now),
            LocalMailbox("invite:other", "mbx-other", now),
        ]
        self.closed: list[str] = []
        self.scanned = threading.Event()
        self.closing = threading.Event()
        self.allow_close = threading.Event()

    def local_mailboxes(self) -> tuple[LocalMailbox, ...]:
        self.scanned.set()
        return tuple(self.rows)

    def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> None:
        self.closing.set()
        if not self.allow_close.wait(timeout):
            raise MailboxUnavailable("timeout")
        self.closed.append(mailbox_id)
        self.rows = [row for row in self.rows if row.mailbox_id != mailbox_id]


def _seed_delete_mailboxes(app, monkeypatch):
    space_id = ipc_org_create(app, create_params(ORG))["spaceId"]
    mailboxes = _Mailboxes(space_id)
    ports = RequestMailboxPorts(
        mailbox=mailboxes, verifier=None, issuer=None, account_generation=lambda: (ALICE_OWNER, ALICE_UID, "issuer", 1),
    )
    monkeypatch.setattr(app, "_request_mailbox_ports", ports, raising=False)
    monkeypatch.setattr(app, "network_isolated", False, raising=False)
    now = int(time.time() * 1000)
    issuer = "https://auth.example.com"
    write_private_mailbox(
        app.mobe_home, org=ORG, space_id=space_id, issuer=issuer, mailbox_id="mbx-public", state="active", now_ms=now,
    )
    ticket = AccountInvitation.create(OrgAddressV2(space_id, issuer, "mbx-invite", key("pin")), now + 3_000_000)
    register_invitation(app.mobe_home, ticket, tailnet_id=space_id, now_ms=now)
    return space_id, mailboxes


def _delete_params(registry, app):
    preview = registry.invoke(app, "org.delete", {"org": ORG})
    assert "mailboxClosePending" not in preview
    return {"org": ORG, "confirmed": True, "operationId": preview["operationId"]}


def test_delete_returns_and_updates_registry_while_mailbox_close_is_held(app, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.domain.cells.kinds.org.network.request.invitations.upkeep import releasing
    from mobe.core.domain.cells.kinds.org.network.request.worker import start_org_request_mailbox_worker_for_app

    space_id, mailboxes = _seed_delete_mailboxes(app, monkeypatch)
    released = threading.Event()
    registry_receipts = []

    def registry_changed(_app, action, result):
        if action == "delete" and result["phase"] == "complete":
            registry_receipts.append(tuple(releasing(app.mobe_home, box) for box in ("mbx-public", "mbx-invite")))

    def log(level, area, event, **fields):
        if event == "org.mailbox.released" and len(mailboxes.closed) == 2:
            released.set()

    monkeypatch.setattr(ipc, "org_registry_changed", registry_changed)
    monkeypatch.setattr(app, "_log", log)
    registry = _build_registry()
    params = _delete_params(registry, app)
    worker = start_org_request_mailbox_worker_for_app(app, poll_interval_seconds=60)
    assert worker is not None
    try:
        assert mailboxes.scanned.wait(2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                future = pool.submit(registry.invoke, app, "org.delete", params)
                done = future.result(timeout=2)
                assert done["phase"] == "complete"
                assert done["mailboxClosePending"] is True
                assert registry_receipts == [(True, True)]
                assert mailboxes.closing.wait(2)
                assert mailboxes.closed == []
            finally:
                mailboxes.allow_close.set()
        assert released.wait(2)
        assert sorted(mailboxes.closed) == ["mbx-invite", "mbx-public"]
        assert read_private_mailbox(app.mobe_home, space_id)["state"] == "closed"
        assert invitation_box(app.mobe_home, space_id) is None
        repeated = registry.invoke(app, "org.delete", params)
        assert repeated == {key: value for key, value in done.items() if key != "mailboxClosePending"}
    finally:
        mailboxes.allow_close.set()
        worker.stop()


def test_delete_marks_every_public_mailbox_held_for_the_organization(app, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep

    space_id, mailboxes = _seed_delete_mailboxes(app, monkeypatch)
    mailboxes.rows.append(LocalMailbox(space_id, "mbx-unrecorded", int(time.time() * 1000)))
    monkeypatch.setattr(app, "network_isolated", True)
    registry = _build_registry()

    assert registry.invoke(app, "org.delete", _delete_params(registry, app))["phase"] == "complete"

    rows, unreadable = upkeep._markers(app.mobe_home)
    assert rows == dict.fromkeys(("mbx-invite", "mbx-public", "mbx-unrecorded"), space_id)
    assert unreadable == set()


def test_an_unreadable_mailbox_list_does_not_block_delete(app, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep

    space_id, mailboxes = _seed_delete_mailboxes(app, monkeypatch)
    monkeypatch.setattr(app, "network_isolated", True)

    def unreadable():
        raise OSError("temporarily unreadable")

    monkeypatch.setattr(mailboxes, "local_mailboxes", unreadable)
    registry = _build_registry()

    assert registry.invoke(app, "org.delete", _delete_params(registry, app))["phase"] == "complete"

    assert upkeep._markers(app.mobe_home)[0] == {"mbx-invite": space_id, "mbx-public": space_id}


def test_marker_write_failure_keeps_delete_resumable_on_the_wire(app, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.lifecycle.deletion import deletion_journal_path
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep
    from mobe.core.domain.cells.kinds.org.network.request.store import MailboxStoreError

    space_id, mailboxes = _seed_delete_mailboxes(app, monkeypatch)
    monkeypatch.setattr(app, "network_isolated", True)
    registry = _build_registry()
    params = _delete_params(registry, app)
    write = upkeep._write_json

    def unavailable(path, payload):
        if payload["mailboxId"] == "mbx-invite":
            raise MailboxStoreError("private mailbox record write failed")
        write(path, payload)

    with monkeypatch.context() as broken:
        broken.setattr(upkeep, "_write_json", unavailable)
        with pytest.raises(DaemonRequestError, match=r"(?i)delet.*not finished.*retry") as failed:
            registry.invoke(app, "org.delete", params)
    assert failed.value.code == "ORG_NETWORK_ERROR"
    journal = json.loads(deletion_journal_path(app.mobe_home, ORG).read_text())
    assert journal["phase"] == "cleanup-pending"
    assert upkeep.releasing(app.mobe_home, "mbx-public")
    assert not upkeep.releasing(app.mobe_home, "mbx-invite")

    done = registry.invoke(app, "org.delete", params)
    assert done["phase"] == "complete"
    assert done["operationId"] == params["operationId"]
    assert done["mailboxClosePending"] is True
    assert not mailboxes.closing.is_set()
    rows, unreadable = upkeep._markers(app.mobe_home)
    assert rows == {"mbx-invite": space_id, "mbx-public": space_id}
    assert unreadable == set()


def test_repeated_delete_reports_its_unreadable_marker_but_not_another_orgs(app, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.request.invitations import upkeep

    _seed_delete_mailboxes(app, monkeypatch)
    monkeypatch.setattr(app, "network_isolated", True)
    registry = _build_registry()
    params = _delete_params(registry, app)
    done = registry.invoke(app, "org.delete", params)
    assert done["mailboxClosePending"] is True

    for mailbox_id in ("mbx-public", "mbx-invite"):
        upkeep._marker_path(app.mobe_home, mailbox_id).write_text("{broken", encoding="utf-8")
        assert registry.invoke(app, "org.delete", params) == done

    for mailbox_id in ("mbx-public", "mbx-invite"):
        upkeep._marker_path(app.mobe_home, mailbox_id).unlink()
    upkeep._marker_path(app.mobe_home, "mbx-other").write_text("{broken", encoding="utf-8")
    assert registry.invoke(app, "org.delete", params) == {
        key: value for key, value in done.items() if key != "mailboxClosePending"
    }


def test_repair_of_an_incomplete_legacy_org_creates_no_org_cell(app: _OrgApp) -> None:
    facade = app._runtime.facade
    directory = facade.create_space(ORG, space_id=ORG.removeprefix("group-"))
    acl = facade.create_space(f"{ORG}-acl")
    facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})

    applied = ipc_org_repair(app, {"apply": True})

    assert applied["repaired"][0]["spaceId"] == directory.space_id
    assert _org_cell(app, directory.space_id) is None


def test_owner_leave_after_deletion_is_local_cleanup_on_the_wire(app: _OrgApp) -> None:
    created = ipc_org_create(app, create_params(ORG))
    registry = _build_registry()
    preview = registry.invoke(app, "org.delete", {"org": ORG})
    registry.invoke(
        app,
        "org.delete",
        {"org": ORG, "confirmed": True, "operationId": preview["operationId"]},
    )
    assert app._forwarding_supervisor.tailnets[created["spaceId"]]["closed"] is True

    left = registry.invoke(app, "org.leave", {"org": ORG, "confirmed": True})

    assert left["reason"] == "org-deleted"
    assert created["spaceId"] not in app._forwarding_supervisor.tailnets


def test_delete_without_a_supervisor_fails_closed_on_the_wire(app: _OrgApp) -> None:
    created = ipc_org_create(app, create_params(ORG))
    sidecar = app._forwarding_supervisor
    app._forwarding_supervisor = None

    assert _wire_code(app, "org.delete", {"org": ORG}) == "MEMBERSHIP_NOT_INITIALIZED"

    app._forwarding_supervisor = sidecar
    assert _build_service(app)._org_state(ORG) == "active"
    assert not sidecar.tailnets[created["spaceId"]].get("closed")
    assert _build_registry().invoke(app, "org.delete", {"org": ORG})["phase"] == (
        "pending-confirmation"
    )


def test_sidecar_error_details_do_not_become_daemon_error(app: _OrgApp) -> None:
    ipc_org_create(app, create_params(ORG))

    def timed_out(op: str, params: dict, *, timeout: float | None = None) -> dict:
        raise ForwardingSidecarError(
            "Tailnet membership command timed out.",
            code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            details={"operation": op, "leg": op, "budgetSeconds": 1.0},
        )

    app._forwarding_supervisor.membership_request = timed_out

    assert (
        _wire_code(app, "org.delete", {"org": ORG})
        == ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT
    )


@pytest.mark.parametrize(
    "code",
    [
        "OPERATION_CONFLICT",
        "MEMBERSHIP_LIMIT_EXCEEDED",
        "BAD_REQUEST",
        "AUTHORITY_UNREACHABLE",
        "FORWARD_PROTOCOL",
        "SIDECAR_PROTOCOL_MISMATCH",
    ],
)
def test_reachable_sidecar_codes_are_declared_on_delete(
    app: _OrgApp, code: str
) -> None:
    ipc_org_create(app, create_params(ORG))
    app._forwarding_supervisor.failures["membership-status"] = code

    assert _wire_code(app, "org.delete", {"org": ORG}) == code


def _raise_timeout(app: _OrgApp) -> None:
    def overloaded(op: str, params: dict, *, timeout: float | None = None) -> dict:
        raise TimeoutError("forwarding supervisor state overloaded")

    app._forwarding_supervisor.membership_request = overloaded


def _raise_sidecar_timeout(app: _OrgApp) -> None:
    def timed_out(op: str, params: dict, *, timeout: float | None = None) -> dict:
        raise ForwardingSidecarError(
            "Tailnet membership command timed out.",
            code=ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT,
            details={"operation": op, "leg": op, "budgetSeconds": 1.0},
        )

    app._forwarding_supervisor.membership_request = timed_out


def _no_supervisor(app: _OrgApp) -> None:
    app._forwarding_supervisor = None


def _start_raises(app: _OrgApp) -> None:
    def broken() -> None:
        raise RuntimeError("supervisor start failed")

    app._start_forwarding_supervisor = broken


def _malformed_status(app: _OrgApp) -> None:
    def malformed(op: str, params: dict, *, timeout: float | None = None) -> dict:
        return {"tailnets": "not-a-list"}

    app._forwarding_supervisor.membership_request = malformed


@pytest.mark.parametrize(
    "break_sidecar",
    [_raise_timeout, _raise_sidecar_timeout, _no_supervisor, _start_raises, _malformed_status],
)
@pytest.mark.parametrize("params", [{}, {"org": ORG}])
def test_unavailable_tailnet_status_is_a_network_data_problem(
    app: _OrgApp, break_sidecar, params: dict
) -> None:
    ipc_org_create(app, create_params(ORG))
    break_sidecar(app)

    view = ipc_org_network(app, params)

    assert {
        "org": ORG,
        "path": "tailnet",
        "reason": "tailnet-status-unavailable",
    } in view["dataProblems"]
    assert not any(
        problem.get("reason") == "org-deleted" for problem in view["dataProblems"]
    )


def test_network_view_bounds_the_tailnet_status_probe_under_doctor(
    app: _OrgApp,
) -> None:
    ipc_org_create(app, create_params(ORG))
    sidecar = app._forwarding_supervisor
    sidecar.timeouts.clear()

    view = ipc_org_network(app, {"org": ORG})

    assert not any(
        problem.get("reason") == "tailnet-status-unavailable"
        for problem in view["dataProblems"]
    )
    probes = [timeout for op, timeout in sidecar.timeouts if op == "membership-status"]
    assert probes and all(
        timeout is not None and timeout < 2.0 for timeout in probes
    )


SUB = org_key("dept")


def _sub_org(app: _OrgApp) -> dict:
    ipc_org_create(app, create_params(ORG))
    return ipc_org_create(app, create_params(SUB, ORG))


def _conflict(app: _OrgApp, params: dict) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as raised:
        _build_registry().invoke(app, "org.delete", params)
    assert raised.value.code == "OPERATION_CONFLICT"
    return raised.value


def test_parent_delete_is_refused_while_a_sub_org_is_live(app: _OrgApp) -> None:
    created = _sub_org(app)

    error = _conflict(app, {"org": ORG})

    assert SUB in str(error)
    service = _build_service(app)
    assert service._org_state(ORG) == "active"
    assert not app._forwarding_supervisor.tailnets[created["tailnetId"]].get("closed")
    assert not (app.mobe_home / f"state/org/deletions/{ORG}.json").exists()


def test_parent_confirmation_is_refused_when_a_sub_org_appears_after_preview(
    app: _OrgApp,
) -> None:
    root = ipc_org_create(app, create_params(ORG))
    preview = _build_registry().invoke(app, "org.delete", {"org": ORG})
    ipc_org_create(app, create_params(SUB, ORG))

    error = _conflict(
        app, {"org": ORG, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert SUB in str(error)
    assert _build_service(app)._org_state(ORG) == "active"
    assert not app._forwarding_supervisor.tailnets[root["spaceId"]].get("closed")


def test_sub_org_delete_keeps_the_inherited_tailnet_then_parent_deletes_leaf_first(
    app: _OrgApp,
) -> None:
    created = _sub_org(app)
    tailnet_id = created["tailnetId"]
    sidecar = app._forwarding_supervisor
    revision = sidecar.tailnets[tailnet_id]["revision"]
    registry = _build_registry()

    preview = registry.invoke(app, "org.delete", {"org": SUB})
    assert preview["tailnetPhase"] == "inherited"
    done = registry.invoke(
        app, "org.delete", {"org": SUB, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert done["phase"] == "complete"
    assert done["tailnetClosed"] is False
    assert done["tailnetPhase"] == "inherited"
    assert not sidecar.tailnets[tailnet_id].get("closed")
    assert sidecar.tailnets[tailnet_id]["revision"] == revision
    assert not any(
        op in ("tailnet-shutdown", "tailnet-forget") and params.get("tailnetId") == tailnet_id
        for op, params in sidecar.calls
    )
    service = _build_service(app)
    assert service._org_state(SUB) == "deleted"
    assert service._org_state(ORG) == "active"
    assert _org_cell(app, created["spaceId"]).retired

    parent_preview = registry.invoke(app, "org.delete", {"org": ORG})
    parent_done = registry.invoke(
        app,
        "org.delete",
        {"org": ORG, "confirmed": True, "operationId": parent_preview["operationId"]},
    )
    assert parent_done["phase"] == "complete"
    assert sidecar.tailnets[tailnet_id]["closed"] is True


def test_sub_org_delete_revokes_its_members_but_not_the_parent_membership(
    app: _OrgApp,
) -> None:
    created = _sub_org(app)
    facade = app._runtime.facade
    root_space = _build_service(app)._find_space(ORG).space_id
    facade.invite(root_space, "user:bob", "rw")
    facade.invite(created["spaceId"], "user:bob", "rw")
    registry = _build_registry()

    preview = registry.invoke(app, "org.delete", {"org": SUB})
    registry.invoke(
        app, "org.delete", {"org": SUB, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert "user:bob" not in {row.user for row in facade.members(created["spaceId"])}
    assert "user:bob" in {row.user for row in facade.members(root_space)}


def test_completed_delete_retires_the_owner_org_cell(app: _OrgApp) -> None:
    created = ipc_org_create(app, create_params(ORG))
    assert _org_cell(app, created["spaceId"]) is not None
    registry = _build_registry()

    preview = registry.invoke(app, "org.delete", {"org": ORG})
    registry.invoke(
        app, "org.delete", {"org": ORG, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert _org_cell(app, created["spaceId"]).retired


def test_finishing_a_marker_deleted_org_retires_the_owner_org_cell(app: _OrgApp) -> None:
    created = ipc_org_create(app, create_params(ORG))
    _build_service(app)._store.put_org_meta(ORG, {"state": "deleted"})

    preview = ipc_org_delete(app, {"org": ORG})
    ipc_org_delete(
        app, {"org": ORG, "confirmed": True, "operationId": preview["operationId"]}
    )

    assert _org_cell(app, created["spaceId"]).retired


def _write_meta(app: _OrgApp, space_id: str, meta: dict) -> None:
    app._runtime.facade.write_text(space_id, ORG_META_DOC, json.dumps(meta))


def _fail_meta_reads(app: _OrgApp, space_id: str, monkeypatch) -> None:
    facade = app._runtime.facade
    read_text = facade.read_text

    def failing(space: str, node):
        if space == space_id and node == ORG_META_DOC:
            raise OrgFsError("io-error", {"message": "simulated"})
        return read_text(space, node)

    monkeypatch.setattr(facade, "read_text", failing)


def _complete_delete(app: _OrgApp, org: str) -> dict:
    registry = _build_registry()
    preview = registry.invoke(app, "org.delete", {"org": org})
    return registry.invoke(
        app, "org.delete", {"org": org, "confirmed": True, "operationId": preview["operationId"]}
    )


def test_parent_delete_fails_closed_on_unreadable_org_metadata(
    app: _OrgApp, monkeypatch
) -> None:
    created = _sub_org(app)
    _fail_meta_reads(app, created["spaceId"], monkeypatch)

    error = _conflict(app, {"org": ORG})

    assert SUB in str(error)
    assert not app._forwarding_supervisor.tailnets[created["tailnetId"]].get("closed")


def test_parent_delete_consults_the_sub_org_cell_parent(app: _OrgApp) -> None:
    created = _sub_org(app)
    _write_meta(app, created["spaceId"], {"state": "active"})

    error = _conflict(app, {"org": ORG})

    assert SUB in str(error)


def test_parent_delete_counts_an_interrupted_sub_org_create(app: _OrgApp) -> None:
    root = ipc_org_create(app, create_params(ORG))
    begin_org_create(
        app.mobe_home,
        org=SUB,
        node_id="node-a",
        owner=ALICE_OWNER,
        started_at="2026-11-23T00:00:00+00:00",
        parent=ORG,
        parent_space_id=root["spaceId"],
        tailnet_id=root["spaceId"],
    )

    error = _conflict(app, {"org": ORG})

    assert SUB in str(error)


def test_sub_org_without_a_recorded_tailnet_still_inherits(app: _OrgApp) -> None:
    created = _sub_org(app)
    _write_meta(app, created["spaceId"], {"state": "active", "parent": ORG})

    done = _complete_delete(app, SUB)

    assert done["tailnetPhase"] == "inherited"
    assert not app._forwarding_supervisor.tailnets[created["tailnetId"]].get("closed")


def test_sub_org_delete_revokes_acl_only_members(app: _OrgApp) -> None:
    _sub_org(app)
    facade = app._runtime.facade
    acl_space = _build_service(app)._require_acl_space(SUB).space_id
    facade.invite(acl_space, "user:carol", "rw")

    _complete_delete(app, SUB)

    assert "user:carol" not in {row.user for row in facade.members(acl_space)}


def test_marker_deleted_sub_org_without_a_journal_is_finished(app: _OrgApp) -> None:
    created = _sub_org(app)
    facade = app._runtime.facade
    facade.invite(created["spaceId"], "user:bob", "rw")
    _build_service(app)._store.put_org_meta(SUB, {"state": "deleted"})

    done = _complete_delete(app, SUB)

    assert done["phase"] == "complete"
    assert "user:bob" not in {row.user for row in facade.members(created["spaceId"])}
    assert _org_cell(app, created["spaceId"]).retired
    assert not app._forwarding_supervisor.tailnets[created["tailnetId"]].get("closed")


def test_sub_org_delete_requires_the_inherited_tailnet_row(app: _OrgApp) -> None:
    created = _sub_org(app)
    table = app._forwarding_supervisor.tailnets.pop(created["tailnetId"])

    assert _wire_code(app, "org.delete", {"org": SUB}) == "AUTHORITY_REQUIRED"

    app._forwarding_supervisor.tailnets[created["tailnetId"]] = table
    assert _build_service(app)._org_state(SUB) == "active"


def test_deleted_sub_org_cleanup_never_touches_a_tailnet(app: _OrgApp) -> None:
    _sub_org(app)
    removal_dir = app.mobe_home / "state" / "sub-org-removal"
    removal_dir.mkdir(parents=True, exist_ok=True)
    (removal_dir / f"{SUB}--bob.json").write_text("{}", encoding="utf-8")
    _complete_delete(app, SUB)
    sidecar = app._forwarding_supervisor
    sidecar.calls.clear()

    left = _build_registry().invoke(app, "org.leave", {"org": SUB, "confirmed": True})

    assert left["reason"] == "org-deleted"
    assert not any(op == "tailnet-forget" for op, _params in sidecar.calls)
    assert not (removal_dir / f"{SUB}--bob.json").exists()
