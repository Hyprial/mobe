"""Red-green tests for authority-side org-member-admit callback and org-cell admission."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application.netendpoints import org_admission as org_admission_mod
from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.application.netendpoints.org_admission import (
    admit_org_member,
    serve_org_admission,
)
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.domain.cells.kinds.org.cell_actor import (
    ensure_owner_org_cell,
    retire_owner_org_cell,
)
from mobe.core.domain.cells.kinds.org.network.create.recovery import write_default_acl_policy
from mobe.core.domain.cells.kinds.org.network.state import add_left_org
from mobe.core.domain.cells.model import CellMember
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore
from mobe.core.edge.services.forwarding import (
    FORWARD_PROTOCOL_VERSION,
    ForwardingSidecarController,
    ForwardingSidecarSupervisor,
)
from mobe.core.edge.services.forwarding.membership.hardening.left_orgs import left_orgs_path
from mobe.core.engine.scheduler import GenerationScheduler
from mobe.identity import ORG_META_DOC
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    _OrgApp,
)
from tests.support.tailnet_membership import key

BOB_UID = f"u.{uid_for('user:bob@example.com')}"
CAROL_UID = f"u.{uid_for('user:carol@example.com')}"
PEER_1 = key("peer-1")
PEER_2 = key("peer-2")


class _ForbiddenMembershipSidecar:
    def membership_request(self, op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        raise AssertionError(f"nested membership_request({op!r}) is forbidden inside callback")


def _make_app(
    tmp_path: Path,
    *,
    node_id: str = "node-a",
    store_dir: Path | None = None,
) -> _OrgApp:
    if store_dir is not None:
        store_dir.mkdir(parents=True, exist_ok=True)
        fs = LocalOrgFs(
            author=f"user:{ALICE_OWNER}",
            store_factory=lambda sid, create: FileStateStore.open(store_dir / sid, create=create),
        )
    else:
        fs = LocalOrgFs(author=f"user:{ALICE_OWNER}")
    runtime = SimpleNamespace(
        facade=fs,
        admission_description=lambda space_id, requester: json.dumps(
            {"spaceId": space_id, "requester": requester, "preserved": True}
        ).encode(),
    )
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id=node_id,
        device_uid=ALICE_DEVICE_UID,
        runtime=runtime,
        sidecar=_ForbiddenMembershipSidecar(),
    )
    app.network_isolated = True
    app._orgfs_runtime = runtime
    app._serve_org_admission = lambda t, s, r: _ForwardingOpsMixin._serve_org_admission(app, t, s, r)
    app._admit_org_member = lambda t, s, i, o, d, p: _ForwardingOpsMixin._admit_org_member(app, t, s, i, o, d, p)
    return app


def _close_app(app: _OrgApp) -> None:
    close_cell_runtime(app)
    app._orgfs_runtime.facade.close_effects()
    app._actor_hosts.shutdown()


def _create_bound_org(
    app: _OrgApp,
    org: str,
    *,
    state: str = "active",
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
    bind_cell: bool = True,
) -> tuple[str, str]:
    fs = app._orgfs_runtime.facade
    dir_name = org if org.startswith("group-") else f"group-{org}"
    directory = fs.create_space(dir_name)
    acl = fs.create_space(f"{dir_name}-acl")
    write_default_acl_policy(fs, acl.space_id)
    fs.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
    fs.mkdir(directory.space_id, "directory")
    meta: dict[str, Any] = {"state": state}
    if parent is not None:
        meta["parent"] = parent
    if parent_space_id is not None:
        meta["parentSpaceId"] = parent_space_id
    if tailnet_id is not None:
        meta["tailnetId"] = tailnet_id
    fs.write_text(directory.space_id, ORG_META_DOC, json.dumps(meta, sort_keys=True))
    if bind_cell:
        cell = ensure_owner_org_cell(app, org=dir_name, space_id=directory.space_id, parent=parent)
        assert cell is not None
    return directory.space_id, acl.space_id


def _active_modes(fs: LocalOrgFs, space_id: str) -> dict[str, str]:
    return {row.principal: row.mode for row in fs.read_space_members(space_id).rows if row.removed_at is None}


def _row(fs: LocalOrgFs, space_id: str, principal: str):
    return next((row for row in fs.read_space_members(space_id).rows if row.principal == principal), None)


def _sidecar_script(tmp_path: Path) -> Path:
    script = tmp_path / "callback_sidecar.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "receipt, scenario = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text('utf-8'))\n"
        "emit = lambda obj: print(json.dumps(obj, separators=(',', ':')), flush=True)\n"
        "emit({'v':7,'event':'hello','sidecar':'cb','capabilities':['tailnet-membership-v1','tailnet-control-v1','unix-inbound-v1','forwarding-request-id-v1']})\n"
        "for raw in sys.stdin:\n"
        "    msg = json.loads(raw)\n"
        "    with receipt.open('a', encoding='utf-8') as fh: fh.write(json.dumps(msg, separators=(',', ':')) + '\\n')\n"
        "    op = msg.get('op')\n"
        "    if op == 'up':\n"
        "        emit({'v':7,'event':'state','state':'Running','requestId':msg['requestId'],'serverPublic':'nodekey:'+'1'*64,'clientPublic':'nodekey:'+'2'*64,'peers':[],'slots':[],'readiness':{'sidecar':True,'control':True,'member':True}})\n"
        "        for ev in scenario.get('events', []): emit(ev)\n"
        "    elif op == 'status':\n"
        "        emit({'v':7,'event':'state','state':'Running','requestId':msg.get('requestId'),'serverPublic':'nodekey:'+'1'*64,'clientPublic':'nodekey:'+'2'*64,'peers':[],'slots':[]})\n"
        "    elif op == 'down':\n"
        "        emit({'v':7,'event':'exited'}); break\n",
        encoding="utf-8",
    )
    return script


def _up_payload(tmp_path: Path) -> dict[str, object]:
    return {
        "v": FORWARD_PROTOCOL_VERSION,
        "requestId": "up-cb",
        "op": "up",
        "keyFile": str(tmp_path / "device-key.json"),
        "membershipStore": str(tmp_path / "membership.json"),
        "owner": ALICE_OWNER,
        "deviceId": "node-a",
        "controlPort": 7448,
        "addressFile": str(tmp_path / "address"),
        "inboundTarget": "unix:" + str(tmp_path / "zenoh.sock"),
        "peerPort": 7447,
        "slots": [],
    }


def _wait_replies(receipt: Path, count: int, timeout: float = 5.0) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if receipt.exists():
            lines = [json.loads(line) for line in receipt.read_text("utf-8").splitlines() if line.strip()]
            replies = [line for line in lines if line.get("op") in {"org-member-admitted", "org-admission-description"}]
            if len(replies) >= count:
                return replies
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {count} callback replies")


def test_wire_controller_and_supervisor_callback_preserve_org_admission_read(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        dir_id, acl_id = _create_bound_org(app, "group-wire")
        script, receipt, scenario = _sidecar_script(tmp_path), tmp_path / "r.jsonl", tmp_path / "s.json"
        scenario.write_text(
            json.dumps(
                {
                    "events": [
                        {
                            "v": 7,
                            "event": "org-member-admit",
                            "requestId": "req-ok",
                            "data": {
                                "tailnetId": dir_id,
                                "spaceId": dir_id,
                                "inviteId": "inv-wire",
                                "owner": BOB_UID,
                                "deviceId": "dev-bob",
                                "peer": PEER_1,
                            },
                        },
                        {
                            "v": 7,
                            "event": "org-admission-read",
                            "requestId": "req-desc",
                            "data": {"tailnetId": dir_id, "spaceId": dir_id, "requester": BOB_UID},
                        },
                        {
                            "v": 7,
                            "event": "org-member-admit",
                            "requestId": "req-bad",
                            "data": {"tailnetId": dir_id, "spaceId": dir_id},
                        },
                        {
                            "v": 7,
                            "event": "org-member-admit",
                            "requestId": "req-nowrite",
                            "data": {
                                "tailnetId": dir_id,
                                "spaceId": dir_id,
                                "inviteId": "inv-owner-conflict",
                                "owner": ALICE_OWNER,
                                "deviceId": "dev-alice",
                                "peer": PEER_2,
                            },
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        ctrl = ForwardingSidecarController(
            (sys.executable, str(script), str(receipt), str(scenario)),
            _up_payload(tmp_path),
            admission_source=app._serve_org_admission,
            org_member_admitter=app._admit_org_member,
        )
        try:
            replies = _wait_replies(receipt, 4)
            assert ctrl.status() == ((), {})
        finally:
            ctrl.close()
        by_id = {reply["requestId"]: reply for reply in replies}
        assert by_id["req-ok"] == {"v": 7, "op": "org-member-admitted", "requestId": "req-ok", "code": ""}
        assert by_id["req-desc"] == {
            "v": 7,
            "op": "org-admission-description",
            "requestId": "req-desc",
            "description": {"spaceId": dir_id, "requester": f"user:{BOB_UID}", "preserved": True},
        }
        assert by_id["req-bad"] == {"v": 7, "op": "org-member-admitted", "requestId": "req-bad", "code": "BAD_REQUEST"}
        assert by_id["req-nowrite"] == {
            "v": 7,
            "op": "org-member-admitted",
            "requestId": "req-nowrite",
            "code": "NO_WRITE_MEMBER_CONFLICT",
        }
        assert _active_modes(fs, dir_id)[f"user:{BOB_UID}"] == "rw"
        assert _active_modes(fs, acl_id)[f"user:{BOB_UID}"] == "ro"
        assert serve_org_admission(app, dir_id, dir_id, BOB_UID) == {
            "spaceId": dir_id,
            "requester": f"user:{BOB_UID}",
            "preserved": True,
        }
    finally:
        _close_app(app)


def test_supervisor_reinstalls_admitter_and_unwired_controller_fails_closed(tmp_path: Path) -> None:
    installed, exits, timers = [], [], []

    class _Stub:
        def __init__(self, on_exit: Any) -> None:
            exits.append(on_exit)

        def set_org_member_admitter(self, admitter: Any) -> None:
            installed.append((self, admitter))

        def status(self) -> tuple[tuple[str, ...], dict[str, str]]:
            return (), {}

        def close(self) -> None:
            pass

    class _Timer:
        daemon = True

        def __init__(self, _delay: float, fn: Any, args: tuple[Any, ...] = (), kwargs: dict[str, Any] | None = None) -> None:
            self._fn, self._args = fn, args

        def start(self) -> None:
            timers.append(self)

        def cancel(self) -> None:
            pass

        def fire(self) -> None:
            self._fn(*self._args)

    def admitter(t: str, s: str, i: str, o: str, d: str, p: str) -> str:
        return ""

    sup = ForwardingSidecarSupervisor(
        {},
        event_log=lambda *_a, **_k: None,
        controller_factory=lambda _env, on_exit: _Stub(on_exit),
        scheduler=GenerationScheduler(timer_factory=_Timer),
        org_member_admitter=admitter,
    )
    try:
        sup.ensure_started()
        exits[0](1)
        timers[0].fire()
        assert len(installed) == 2 and installed[0][0] is not installed[1][0]
        assert all(item[1] is admitter for item in installed)
    finally:
        sup.close()

    script, receipt, scenario = _sidecar_script(tmp_path), tmp_path / "u.jsonl", tmp_path / "u.json"
    scenario.write_text(
        json.dumps(
            {
                "events": [
                    {
                        "v": 7,
                        "event": "org-member-admit",
                        "requestId": "req-unwired",
                        "data": {
                            "tailnetId": "sp",
                            "spaceId": "sp",
                            "inviteId": "inv",
                            "owner": BOB_UID,
                            "deviceId": "dev",
                            "peer": PEER_1,
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    ctrl = ForwardingSidecarController(
        (sys.executable, str(script), str(receipt), str(scenario)),
        _up_payload(tmp_path),
    )
    try:
        replies = _wait_replies(receipt, 1)
    finally:
        ctrl.close()
    assert replies == [{"v": 7, "op": "org-member-admitted", "requestId": "req-unwired", "code": "AUTHORITY_UNREACHABLE"}]


def test_target_already_present_in_directory_acl_owner_or_org_cell_returns_member_conflict(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        dir_id, acl_id = _create_bound_org(app, "group-present")
        cell = ensure_owner_org_cell(app, org="group-present", space_id=dir_id)
        assert cell is not None

        for owner_val in (ALICE_OWNER, f"u.{ALICE_UID}"):
            assert (
                admit_org_member(
                    app, tailnet_id=dir_id, space_id=dir_id, invite_id=f"inv-{owner_val}",
                    owner=owner_val, device_id="dev-a", peer=PEER_1,
                )
                == "NO_WRITE_MEMBER_CONFLICT"
            )

        rt = cell_runtime(app)
        assert rt is not None
        rt.update(
            cell.cell_id,
            members=(*cell.members, CellMember(BOB_UID, "member")),
            params={
                **cell.params,
                "org.members": {
                    **dict(cell.param("org.members") or {}),
                    BOB_UID: {"username": "bob@example.com", "joinedAtMs": 1000, "invitedBy": f"u.{ALICE_UID}", "devices": []},
                },
            },
            expect_revision=cell.revision,
        )
        assert (
            admit_org_member(
                app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-cell-role",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, dir_id)
        assert f"user:{BOB_UID}" not in _active_modes(fs, acl_id)

        dir_only, acl_only = _create_bound_org(app, "group-dir-only")
        fs.invite(dir_only, f"user:{BOB_UID}", "ro")
        assert (
            admit_org_member(
                app, tailnet_id=dir_only, space_id=dir_only, invite_id="inv-dir-ro",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, acl_only)

        dir_a, acl_a = _create_bound_org(app, "group-acl-only")
        fs.invite(acl_a, f"user:{BOB_UID}", "ro")
        assert (
            admit_org_member(
                app, tailnet_id=dir_a, space_id=dir_a, invite_id="inv-acl-only",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "NO_WRITE_MEMBER_CONFLICT"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, dir_a)
    finally:
        _close_app(app)


def test_missing_retired_closed_or_corrupt_authority_org_cell_fails_closed(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        unbound_dir, unbound_acl = _create_bound_org(app, "group-unbound", bind_cell=False)
        assert (
            admit_org_member(
                app, tailnet_id=unbound_dir, space_id=unbound_dir, invite_id="inv-unbound",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, unbound_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, unbound_acl)

        retired_dir, retired_acl = _create_bound_org(app, "group-retired")
        assert retire_owner_org_cell(app, org="group-retired", space_id=retired_dir) is True
        assert (
            admit_org_member(
                app, tailnet_id=retired_dir, space_id=retired_dir, invite_id="inv-retired",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, retired_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, retired_acl)

        anc_missing_dir, anc_missing_acl = _create_bound_org(app, "group-anc-missing", bind_cell=False)
        fs.invite(anc_missing_dir, f"user:{BOB_UID}", "rw")
        fs.invite(anc_missing_acl, f"user:{BOB_UID}", "ro")
        sub_missing_dir, sub_missing_acl = _create_bound_org(
            app,
            "group-sub-anc-missing",
            parent="group-anc-missing",
            parent_space_id=anc_missing_dir,
            tailnet_id=anc_missing_dir,
        )
        assert (
            admit_org_member(
                app, tailnet_id=anc_missing_dir, space_id=sub_missing_dir, invite_id="inv-anc-missing",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, sub_missing_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, sub_missing_acl)

        anc_ret_dir, anc_ret_acl = _create_bound_org(app, "group-anc-retired")
        assert admit_org_member(
            app, tailnet_id=anc_ret_dir, space_id=anc_ret_dir, invite_id="inv-anc-join",
            owner=BOB_UID, device_id="dev-b", peer=PEER_1,
        ) == ""
        sub_ret_dir, sub_ret_acl = _create_bound_org(
            app,
            "group-sub-anc-retired",
            parent="group-anc-retired",
            parent_space_id=anc_ret_dir,
            tailnet_id=anc_ret_dir,
        )
        assert retire_owner_org_cell(app, org="group-anc-retired", space_id=anc_ret_dir) is True
        assert (
            admit_org_member(
                app, tailnet_id=anc_ret_dir, space_id=sub_ret_dir, invite_id="inv-anc-retired",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, sub_ret_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, sub_ret_acl)

        corrupt_dir, corrupt_acl = _create_bound_org(app, "group-corrupt-cell")
        real_rt = app._cell_runtime
        corrupt_cell = SimpleNamespace(
            retired=False,
            members=(),
            param=lambda key: {
                "org.directorySpace": corrupt_dir,
                "org.tailnet": corrupt_dir,
                "org.parent": None,
                "org.members": "corrupt-not-mapping",
            }.get(key),
        )
        app._cell_runtime = SimpleNamespace(
            identity=SimpleNamespace(authority=f"user:u.{ALICE_UID}"),
            lookup=lambda _cid: corrupt_cell,
        )
        assert (
            admit_org_member(
                app, tailnet_id=corrupt_dir, space_id=corrupt_dir, invite_id="inv-corrupt-cell",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, corrupt_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, corrupt_acl)
        app._cell_runtime = real_rt

        live_dir, live_acl = _create_bound_org(app, "group-closed-rt")
        close_cell_runtime(app)
        assert (
            admit_org_member(
                app, tailnet_id=live_dir, space_id=live_dir, invite_id="inv-closed-rt",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, live_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, live_acl)
        app._cell_runtime_closed = False
        app.state_dir = None
        assert (
            admit_org_member(
                app, tailnet_id=live_dir, space_id=live_dir, invite_id="inv-no-statedir",
                owner=BOB_UID, device_id="dev-b", peer=PEER_1,
            )
            == "AUTHORITY_UNREACHABLE"
        )
        assert f"user:{BOB_UID}" not in _active_modes(fs, live_dir)
        assert f"user:{BOB_UID}" not in _active_modes(fs, live_acl)
    finally:
        _close_app(app)


def test_suborg_requires_exact_parent_chain_and_rejects_acl_or_removed_parent(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        root_dir, root_acl = _create_bound_org(app, "group-root")
        dept_a_dir, dept_a_acl = _create_bound_org(
            app, "group-dept-a", parent="group-root", parent_space_id=root_dir, tailnet_id=root_dir,
        )
        dept_b_dir, _ = _create_bound_org(
            app, "group-dept-b", parent="group-root", parent_space_id=root_dir, tailnet_id=root_dir,
        )
        team_a_dir, team_a_acl = _create_bound_org(
            app, "group-team-a", parent="group-dept-a", parent_space_id=dept_a_dir, tailnet_id=root_dir,
        )

        assert admit_org_member(app, tailnet_id=root_dir, space_id=root_dir, invite_id="i-r", owner=BOB_UID, device_id="d", peer=PEER_1) == ""
        assert admit_org_member(app, tailnet_id=root_dir, space_id=dept_b_dir, invite_id="i-b", owner=BOB_UID, device_id="d", peer=PEER_1) == ""
        assert admit_org_member(app, tailnet_id=root_dir, space_id=root_acl, invite_id="i-acl", owner=CAROL_UID, device_id="d", peer=PEER_2) == "NO_WRITE_INVITE_INVALID"
        assert admit_org_member(app, tailnet_id=dept_a_dir, space_id=dept_a_dir, invite_id="i-tn", owner=BOB_UID, device_id="d", peer=PEER_1) == "NO_WRITE_INVITE_INVALID"

        assert admit_org_member(app, tailnet_id=root_dir, space_id=team_a_dir, invite_id="i-t0", owner=BOB_UID, device_id="d", peer=PEER_1) == "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED"
        assert f"user:{BOB_UID}" not in _active_modes(fs, team_a_dir)

        assert admit_org_member(app, tailnet_id=root_dir, space_id=dept_a_dir, invite_id="i-a", owner=BOB_UID, device_id="d", peer=PEER_1) == ""
        assert _active_modes(fs, dept_a_dir)[f"user:{BOB_UID}"] == "rw"
        assert _active_modes(fs, dept_a_acl)[f"user:{BOB_UID}"] == "ro"

        assert admit_org_member(app, tailnet_id=root_dir, space_id=team_a_dir, invite_id="i-t1", owner=BOB_UID, device_id="d", peer=PEER_1) == ""
        assert _active_modes(fs, team_a_dir)[f"user:{BOB_UID}"] == "rw"
        assert _active_modes(fs, team_a_acl)[f"user:{BOB_UID}"] == "ro"

        fs.remove_member(root_dir, f"user:{BOB_UID}")
        assert admit_org_member(app, tailnet_id=root_dir, space_id=dept_a_dir, invite_id="i-tomb", owner=BOB_UID, device_id="d", peer=PEER_1) == "NO_WRITE_ORG_ACTION_NOT_AUTHORIZED"
        assert admit_org_member(app, tailnet_id=root_dir, space_id=dept_a_dir, invite_id="i-a", owner=BOB_UID, device_id="d", peer=PEER_1) == "ORG_ACTION_NOT_AUTHORIZED"
    finally:
        _close_app(app)


def test_interruption_after_first_write_retries_across_restart_and_rejects_collisions(tmp_path: Path) -> None:
    store_dir = tmp_path / "orgfs-store"
    app1 = _make_app(tmp_path, node_id="restart-a", store_dir=store_dir)
    try:
        fs1 = app1._orgfs_runtime.facade
        dir_id, acl_id = _create_bound_org(app1, "group-resume")
        real_cas = fs1.invite_if_member_row

        def fail_acl(space_id: str, user: str, mode: str, *, expected: Any, added_at: str):
            if space_id == acl_id:
                raise OrgFsError("unavailable", {"reason": "crash-after-first-write"})
            return real_cas(space_id, user, mode, expected=expected, added_at=added_at)

        fs1.invite_if_member_row = fail_acl  # type: ignore[method-assign]
        assert admit_org_member(app1, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=BOB_UID, device_id="dev-1", peer=PEER_1) == "AUTHORITY_UNREACHABLE"
        first_dir_row = _row(fs1, dir_id, f"user:{BOB_UID}")
        assert first_dir_row is not None and first_dir_row.mode == "rw" and first_dir_row.removed_at is None
        assert _row(fs1, acl_id, f"user:{BOB_UID}") is None
    finally:
        _close_app(app1)

    app2 = _make_app(tmp_path, node_id="restart-a", store_dir=store_dir)
    try:
        fs2 = app2._orgfs_runtime.facade
        fs2.load_space(dir_id)
        fs2.load_space(acl_id)

        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-other", owner=BOB_UID, device_id="dev-1", peer=PEER_1) == "NO_WRITE_MEMBER_CONFLICT"
        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=BOB_UID, device_id="dev-1", peer=PEER_2) == "MEMBER_CONFLICT"
        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=BOB_UID, device_id="dev-other", peer=PEER_1) == "MEMBER_CONFLICT"
        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=CAROL_UID, device_id="dev-2", peer=PEER_2) == "INVITE_CONSUMED"
        assert _row(fs2, acl_id, f"user:{BOB_UID}") is None

        writes: list[tuple[str, str, str]] = []
        real_cas2 = fs2.invite_if_member_row

        def spy_cas(space_id: str, user: str, mode: str, *, expected: Any, added_at: str):
            writes.append((space_id, user, mode))
            return real_cas2(space_id, user, mode, expected=expected, added_at=added_at)

        fs2.invite_if_member_row = spy_cas  # type: ignore[method-assign]
        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=BOB_UID, device_id="dev-1", peer=PEER_1) == ""
        assert writes == [(acl_id, f"user:{BOB_UID}", "ro")]
        assert _row(fs2, dir_id, f"user:{BOB_UID}") == first_dir_row
        assert _active_modes(fs2, acl_id)[f"user:{BOB_UID}"] == "ro"

        writes.clear()
        assert admit_org_member(app2, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-1", owner=BOB_UID, device_id="dev-1", peer=PEER_1) == ""
        assert writes == []
    finally:
        _close_app(app2)


def test_serialization_remove_rejoin_and_fail_closed_read_errors(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        dir_id, acl_id = _create_bound_org(app, "group-race")
        barrier = threading.Barrier(2)

        def race(invite_id: str) -> str:
            barrier.wait(timeout=5)
            return admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id=invite_id, owner=BOB_UID, device_id="d", peer=PEER_1)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, ("inv-a", "inv-b")))
        assert sorted(results) == ["", "NO_WRITE_MEMBER_CONFLICT"]

        gen1 = _row(fs, dir_id, f"user:{BOB_UID}")
        assert gen1 is not None
        fs.remove_member(dir_id, f"user:{BOB_UID}")
        fs.remove_member(acl_id, f"user:{BOB_UID}")
        winning_invite = "inv-a" if results[0] == "" else "inv-b"
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id=winning_invite, owner=BOB_UID, device_id="d", peer=PEER_1) == "MEMBER_CONFLICT"
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-rejoin", owner=BOB_UID, device_id="d", peer=PEER_1) == ""
        gen2 = _row(fs, dir_id, f"user:{BOB_UID}")
        assert gen2 is not None and gen2.added_at > gen1.added_at and gen2.removed_at is None

        left_path = left_orgs_path(app.mobe_home)
        left_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        left_path.write_text("{bad", encoding="utf-8")
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-c1", owner=CAROL_UID, device_id="d", peer=PEER_2) == "AUTHORITY_UNREACHABLE"
        left_path.unlink()

        add_left_org(app.mobe_home, "group-race")
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-c2", owner=CAROL_UID, device_id="d", peer=PEER_2) == "NO_WRITE_INVITE_INVALID"
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id=winning_invite, owner=BOB_UID, device_id="d", peer=PEER_1) == "INVITE_INVALID"
        left_path.unlink()

        orig_owner, orig_uid = app.owner, app.user_id
        app.owner, app.user_id = "other-user", "other1234567890"
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-not-owner", owner=CAROL_UID, device_id="d", peer=PEER_2) == "NO_WRITE_AUTHORITY_REQUIRED"
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id=winning_invite, owner=BOB_UID, device_id="d", peer=PEER_1) == "AUTHORITY_REQUIRED"
        app.owner, app.user_id = orig_owner, orig_uid

        real_cas = fs.invite_if_member_row
        fs.invite_if_member_row = lambda sid, u, m, *, expected, added_at: (_ for _ in ()).throw(OrgFsError("stale-write")) if sid == acl_id else real_cas(sid, u, m, expected=expected, added_at=added_at)  # type: ignore[method-assign]
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-postwrite-stale", owner=CAROL_UID, device_id="d", peer=PEER_2) == "MEMBER_CONFLICT"
        fs.invite_if_member_row = lambda sid, u, m, *, expected, added_at: (_ for _ in ()).throw(OrgFsError("not-owner")) if sid == acl_id else real_cas(sid, u, m, expected=expected, added_at=added_at)  # type: ignore[method-assign]
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-postwrite-owner", owner="u.dave00000000000000000000000004", device_id="d", peer=PEER_2) == "AUTHORITY_REQUIRED"
        fs.invite_if_member_row = real_cas  # type: ignore[method-assign]

        inv_key = hashlib.sha256(f"{dir_id}\0inv-c3".encode("utf-8")).hexdigest()
        rec_path = app.mobe_home / "state" / "org" / "member-admit" / "invites" / f"{inv_key}.json"
        rec_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rec_path.write_text("bad-json", encoding="utf-8")
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-c3", owner=CAROL_UID, device_id="d", peer=PEER_2) == "AUTHORITY_UNREACHABLE"
        rec_path.unlink()

        real_read = fs.read_space_members
        fs.read_space_members = lambda sid: (_ for _ in ()).throw(OrgFsError("unavailable")) if sid == acl_id else real_read(sid)  # type: ignore[method-assign]
        assert admit_org_member(app, tailnet_id=dir_id, space_id=dir_id, invite_id="inv-c4", owner=CAROL_UID, device_id="d", peer=PEER_2) == "AUTHORITY_UNREACHABLE"
        fs.read_space_members = real_read  # type: ignore[method-assign]

        lock_key = ("invite", dir_id, "inv-busy")
        orig_timeout = org_admission_mod._FILE_LOCK_TIMEOUT_SECONDS
        org_admission_mod._FILE_LOCK_TIMEOUT_SECONDS = 0.05
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with org_admission_mod._in_process_lock(lock_key):
                    fut = pool.submit(
                        admit_org_member,
                        app,
                        tailnet_id=dir_id,
                        space_id=dir_id,
                        invite_id="inv-busy",
                        owner=CAROL_UID,
                        device_id="d",
                        peer=PEER_2,
                    )
                    assert fut.result(timeout=0.5) == "AUTHORITY_UNREACHABLE"
                    with org_admission_mod._LOCK_TABLE_GUARD:
                        assert org_admission_mod._LOCK_TABLE[lock_key][1] == 1
            with org_admission_mod._LOCK_TABLE_GUARD:
                assert lock_key not in org_admission_mod._LOCK_TABLE
        finally:
            org_admission_mod._FILE_LOCK_TIMEOUT_SECONDS = orig_timeout
    finally:
        _close_app(app)
