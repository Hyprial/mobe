"""Fail-first offline tests for F2 E2E-034 registry, removal, and S2/S3/S5/S6 segments.

Decision record (F2 staging scenario wiring, 2026-12-14):
- Covers frozen C2 BetterAuth org-registry routes, strict redaction, and fatal API stops.
- Covers S2 fresh claims, delayed dual-home convergence, observed registry status
  checkpoints, and live-authority teardown; S3 discovery and redaction;
  S5 removal before/during redemption; and S6 cross-account controls with N1b/N2.
- Never contacts any network service or reads real staging credentials.
"""

from __future__ import annotations

import base64
import json
import re
import runpy
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app as root_app
import mobe.cli.runtime.entry  # noqa: F401
from mobe.core.app.configuration.network_profile import NetworkProfile
from mobe.core.domain.cells.kinds.org.network.create import handler as create_handler
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import unknown_outcome
from mobe.kernel import DaemonRequestError, RequestPortError
from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _apply_env,
    _identity,
    _valid_env,
)

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
REGISTRY = ROOT / "contract/e2e/_org_network_membership_registry.py"
SEG_CORE = ROOT / "contract/e2e/_org_network_membership_segments_core.py"
SEG_REG = ROOT / "contract/e2e/_org_network_membership_segments_registry.py"
STAGING = "https://auth-staging.example.test"

SHARED_NODEKEY = "nodekey:" + "01" * 32
MAILBOX_ID = "abcdefghijklmnopqrstuv"
GROUP_UUID = "55555555-5555-4555-8555-555555555555"
CHILD_UUID = "66666666-6666-4666-8666-666666666666"
DEFAULT_UUID = "77777777-7777-4777-8777-777777777777"


class _NoopStopMixin:
    def stop(self) -> None:
        return None

    def wait_stopped(self) -> None:
        return None


def _encode_v2(org_id: str, *, issuer: str = STAGING) -> str:
    payload = {
        "authorityServerPublic": SHARED_NODEKEY,
        "issuer": issuer,
        "mailboxId": MAILBOX_ID,
        "orgId": org_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "mobe-org:v2:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _write_tailnet_store(home: Path, tailnets: dict[str, dict[str, str]]) -> None:
    store = home / "tailnet" / "membership.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schemaVersion": 1,
        "tailnets": {
            tid: {
                "tailnetId": tid, "closed": False,
                "members": {
                    dev: {"deviceId": dev, "state": state, "clientPublicByServer": {"nodekey:srv": f"nodekey:derived-{dev}"}}
                    for dev, state in dev_states.items()
                },
            }
            for tid, dev_states in tailnets.items()
        },
    }
    store.write_text(json.dumps(doc), encoding="utf-8")


def _ps_snapshot(*, member_ready: bool, assigned_peers: list[str]) -> dict[str, Any]:
    return {
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": member_ready},
            "slots": {"poolSize": 32, "free": max(0, 32 - len(assigned_peers)), "assigned": [{"slot": idx, "peer": peer} for idx, peer in enumerate(assigned_peers)]},
            "peers": [{"peer": peer, "dialed": True} for peer in assigned_peers],
        }
    }


def _check_schema_or_v2_request(method: str, params: dict[str, Any]) -> None:
    if method == "org.request":
        assert set(params.keys()) == {"address"}
        assert isinstance(params["address"], str) and params["address"]
        return
    assert_valid_daemon_request_params(method, params)


def test_c2_registry_client_routes_5xx_fail_closed_and_cross_account_controls() -> None:
    registry = runpy.run_path(str(REGISTRY))
    runner = runpy.run_path(str(RUNNER))
    ScenarioFailure = runner["ScenarioFailure"]

    v2_group = _encode_v2(GROUP_UUID)
    calls: list[tuple[str, str, str]] = []

    def fake_http(url: str, *, method: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, Any], list[str]]:
        token = headers.get("authorization", "")
        calls.append((method, url, token))
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs":
            if token == "Bearer tok-500":
                return 500, {"error": "internal_error", "error_description": "no such table: org"}, []
            if token == "Bearer tok-u2":
                return 200, {"orgs": [{"id": GROUP_UUID, "type": "group", "creator": None, "createdAt": 1700000000000, "joinAddress": v2_group}]}, []
            return 200, {"orgs": []}, []
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs/default":
            if token == "Bearer tok-u3":
                return 404, {"error": "org_not_found"}, []
            return 200, {"org": {"id": DEFAULT_UUID, "type": "personal", "creator": "ou_u1", "createdAt": 1700000000000, "joinAddress": None}}, []
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs/{GROUP_UUID}/join-address":
            if method == "POST":
                assert body is not None
                if token == "Bearer tok-u3":
                    return 403, {"error": "forbidden"}, []
                return 200, {"org": {"id": GROUP_UUID, "joinAddress": v2_group}}, []
            return 200, {"id": GROUP_UUID, "type": "group", "joinAddress": v2_group}, []
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs/{GROUP_UUID}/members/remove":
            if token == "Bearer tok-u3":
                return 403, {"error": "forbidden"}, []
            return 200, {"orgId": GROUP_UUID, "memberUid": "ou_u2", "deleted": True}, []
        raise AssertionError(f"unexpected http request: {method} {url}")

    with pytest.raises(ScenarioFailure) as err_500:
        registry["registry_list_orgs"](STAGING, "tok-500", http_request=fake_http)
    assert err_500.value.code == "REGISTRY_API_FAILED"
    assert "http-status=500" in err_500.value.detail
    assert "tok-500" not in str(err_500.value) and "no such table" not in err_500.value.detail

    result = registry["assert_cross_account_registry_controls"](
        STAGING, u1_token="tok-u1", u2_token="tok-u2", u3_token="tok-u3",
        u1_default_id=DEFAULT_UUID, group_id=GROUP_UUID, group_address=v2_group,
        u2_uid="ou_u2", http_request=fake_http,
    )
    assert result == {
        "u3DefaultIsolated": True, "u3JoinAddressWriteRejected": True,
        "u3MemberRemoveRejected": True, "u1GroupAddressIntact": True, "u2MembershipIntact": True,
    }
    serialized = json.dumps(result)
    for secret in ("tok-u1", "tok-u2", "tok-u3", DEFAULT_UUID, GROUP_UUID, "ou_u2", "mobe-org:v2:"):
        assert secret not in serialized


@pytest.mark.parametrize(("row_kind", "creator", "expected_code"), (("personal", "ou_wrong", "DEFAULT_CREATOR_MISMATCH"), ("group", "ou_0", "DEFAULT_NOT_PERSONAL")))
def test_default_startup_refuses_wrong_creator_and_nonpersonal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, row_kind: str, creator: str, expected_code: str,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    registry = runpy.run_path(str(REGISTRY))
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    row = {"id": DEFAULT_UUID, "type": row_kind, "creator": creator}
    deleted: list[str] = []
    tracker = registry["RunDefaultTracker"]()
    with pytest.raises(registry["RegistryFatalFailure"]) as error:
        tracker.prepare_account_before_login(
            STAGING, config.accounts[0], protected=set(), step="startup",
            mint_fn=lambda *_a, **_k: "tok-0", get_default_fn=lambda *_a, **_k: (200, row),
            uid_fn=lambda *_a, **_k: "ou_0", delete_fn=lambda *_a, **_k: deleted.append(DEFAULT_UUID),
        )
    assert error.value.code == expected_code and deleted == [] and tracker.fatal_triggered


@pytest.mark.parametrize("authority_deletes_row", (False, True))
def test_default_lifecycle_orders_startup_authority_registry_and_final_checks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, authority_deletes_row: bool,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    main_globals = runner["main"].__globals__
    registry_globals = main_globals["RunDefaultTracker"].__init__.__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    old_uuid, new_uuid = GROUP_UUID, DEFAULT_UUID
    rows: dict[int, dict[str, Any] | None] = {0: {"id": old_uuid, "type": "personal", "creator": "ou_0"}, 1: None, 2: None}
    events: list[tuple[str, str]] = []

    def get_default(_issuer: str, token: str, **kwargs: Any) -> tuple[int, dict[str, Any] | None]:
        index = int(token.rsplit("-", 1)[-1])
        if kwargs.get("step") == "final-verification":
            events.append(("final-read", str(index)))
        row = rows[index]
        return (200, row) if row is not None else (404, None)

    def delete(_issuer: str, token: str, org_id: str, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        index = int(token.rsplit("-", 1)[-1])
        events.append(("registry-delete", org_id))
        rows[index] = None
        return 200, {"id": org_id, "deleted": True}

    def request(_daemon: Any, method: str, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        if method == "org.list":
            return {"orgs": [{"org": "personal-0", "spaceId": new_uuid}]}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "op-default"}
            events.append(("authority-delete", new_uuid))
            if authority_deletes_row:
                rows[0] = None
            return {"phase": "complete", "confirmed": True, "operationId": "op-default"}
        raise AssertionError(method)

    monkeypatch.setitem(registry_globals, "mint_mobe_access_token", lambda _i, account, **_k: f"tok-{account.index}")
    monkeypatch.setitem(registry_globals, "registry_get_default", get_default)
    monkeypatch.setitem(registry_globals, "registry_delete_org", delete)
    monkeypatch.setitem(registry_globals, "verified_account_uid", lambda _i, account, **_k: f"ou_{account.index}")
    monkeypatch.setitem(main_globals, "_git_sha", lambda: "0" * 40)
    monkeypatch.setitem(main_globals, "mobe_executable", lambda: Path(sys.executable))
    monkeypatch.setitem(main_globals["TAILCAT"], "_start_labrelay", lambda _p: (events.append(("labrelay", "start")) or object(), {"host": "127.0.0.1"}))
    monkeypatch.setitem(main_globals["TAILCAT"], "_stop_labrelay", lambda _p: None)

    def run_s2(root: Path, *_args: Any, **kwargs: Any) -> tuple[Any, dict[str, Any]]:
        daemon = SimpleNamespace(root=root / "s2-d2", name="s2-d2", node_id="d.s2authority")
        store = daemon.root / "home" / "tailnet" / "membership.json"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps({"tailnets": {new_uuid: {"authority": {"deviceId": daemon.node_id}, "tailnetId": new_uuid, "members": {}}}}), encoding="utf-8")
        rows[0] = {"id": new_uuid, "type": "personal", "creator": "ou_0"}
        result = kwargs["default_tracker"].cleanup_run_created_default(
            STAGING, config.accounts[0], [("d2", daemon)], protected=set(), step="s2-teardown",
            mint_fn=lambda _i, account, **_k: f"tok-{account.index}", get_default_fn=get_default,
            request_fn=request, delete_fn=delete, uid_fn=lambda _i, account, **_k: f"ou_{account.index}", expected_uuid=new_uuid,
        )
        assert result["cleaned"] is True and result["authorityDeleteConfirmed"] is True and result["registryDeleteConfirmed"] is True
        return runner["SegmentVerdict"]("S2", "PASS"), {"verdict": "PASS"}

    monkeypatch.setitem(main_globals, "_run_s2", run_s2)
    for key, seg in (("_run_s1", "S1"), ("_run_s3", "S3"), ("_run_s4", "S4"), ("_run_s5", "S5"), ("_run_s6", "S6"), ("_run_s7", "S7"), ("_run_s8", "S8"), ("_run_s9", "S9"), ("_run_s10", "S10")):
        monkeypatch.setitem(main_globals, key, lambda *_a, _s=seg, **_k: (events.append(("segment", _s)) or runner["SegmentVerdict"](_s, "PASS"), {"verdict": "PASS"}))
    verdicts, evidence, _ = main_globals["_execute_staging"](config)
    assert all(verdict.status == "PASS" for verdict in verdicts)
    names = [name for name, _ in events]
    assert names.index("registry-delete") < names.index("labrelay") < names.index("authority-delete")
    assert events[0] == ("registry-delete", old_uuid) and ("authority-delete", new_uuid) in events
    assert (("registry-delete", new_uuid) in events) is (not authority_deletes_row)
    if not authority_deletes_row:
        assert names.index("authority-delete") < names.index("registry-delete", 1) < names.index("final-read")
    assert evidence["defaultFinalVerification"]["account0"]["absent"] is True

def test_segment_s5_removal_before_and_during_redemption_with_child_root_isolation_and_retry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_core = runpy.run_path(str(SEG_CORE))
    seg_globals = seg_core["run_s5"].__globals__
    probes_globals = seg_core["probe_neighbors_unreachable"].__globals__
    topo_globals = seg_core["remove_preview_and_confirm"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    daemons: dict[str, Any] = {}
    root_name = [""]
    child_name = [""]
    active_root: set[str] = set()
    active_child: set[str] = set()
    withdrawn_b2_s5a = [False]
    b2_pending_submitted = [False]
    confirm_calls = [0]
    child_removed = [False]
    root_removed_s5b = [False]
    s5b_lock = threading.Lock()
    seeded: dict[str, tuple[str, str, int]] = {}

    s5a_req_id = "req-s5a-pos-1001"
    s5a_op_id = "mbxop-pos-1001"
    s5a_inv_id = "inv-pos-1001"
    s5a_reply_ct = "ct-pos-sealed-1001"

    def _write_s5a_mailbox(*, withdrawn: bool) -> None:
        mbx = daemons["s5-a1"].root / "home" / "state" / "org" / "request-mailbox"
        (mbx / "issuances").mkdir(parents=True, exist_ok=True)
        (mbx / "requests").mkdir(parents=True, exist_ok=True)
        iss: dict[str, Any] = {
            "version": 1, "operationId": s5a_op_id, "replyBindingVersion": 2, "org": root_name[0],
            "spaceId": GROUP_UUID, "tailnetId": GROUP_UUID, "mailboxId": "mbx-s5",
            "requestId": s5a_req_id, "sub": "ou_1", "preferredUsername": "owner-1",
            "devicePublicKey": "nodekey:" + "5" * 64, "token": "tok-s5a-secret", "tokenDigest": "dig-s5a",
            "expiresAtMs": 4_102_444_800_000, "inviteStored": True, "storedInviteId": s5a_inv_id,
            "seatVersion": {"spaceId": GROUP_UUID, "sub": "ou_1", "principal": "user:owner-1", "aclSpaceId": GROUP_UUID},
        }
        if withdrawn:
            iss["seatWithdrawal"] = "complete"
        (mbx / "issuances" / "row.json").write_text(json.dumps(iss), encoding="utf-8")
        (mbx / "requests" / "row.json").write_text(json.dumps({
            "version": 1, "spaceId": GROUP_UUID, "mailboxId": "mbx-s5", "requestId": s5a_req_id,
            "operationId": s5a_op_id, "sub": "ou_1", "preferredUsername": "owner-1",
            "devicePublicKey": "nodekey:" + "5" * 64, "state": "replied",
            "decision": "approve", "replyCiphertext": s5a_reply_ct,
        }), encoding="utf-8")

    def _sync_stores() -> None:
        if "s5-a1" in daemons:
            dev_states: dict[str, str] = {}
            for n, d in daemons.items():
                if n in active_root:
                    dev_states[d.node_id] = "active"
                elif n in ("s5-b1", "s5-b2"):
                    dev_states[d.node_id] = "tombstone"
            _write_tailnet_store(daemons["s5-a1"].root / "home", {GROUP_UUID: dev_states})
        for n in ("s5-b1", "s5-b2"):
            if n not in daemons:
                continue
            if n in active_root:
                _write_tailnet_store(
                    daemons[n].root / "home",
                    {GROUP_UUID: {daemons["s5-a1"].node_id: "active", daemons[n].node_id: "active"}},
                )
            else:
                _write_tailnet_store(daemons[n].root / "home", {})

    class _FakeS5Daemon(_NoopStopMixin):
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            if self.name == "s5-a1" and b2_pending_submitted[0] and not withdrawn_b2_s5a[0]:
                _write_s5a_mailbox(withdrawn=False)
            _sync_stores()

        def ps(self) -> dict[str, Any]:
            if self.name not in active_root:
                return _ps_snapshot(member_ready=False, assigned_peers=[])
            peers = [daemons[n].node_id for n in sorted(active_root) if n != self.name]
            return _ps_snapshot(member_ready=True, assigned_peers=peers)

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                root_name[0] = f"group-{GROUP_UUID}"
                active_root.add(self.name)
                _sync_stores()
                return {"ok": True, "devicePublished": True, "spaceId": GROUP_UUID}
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_m = re.search(r"publisher:\s*(\S+)", text)
                ver_m = re.search(r"version:\s*(\d+)", text)
                assert pub_m and ver_m
                seeded[self.name] = (self.node_id, pub_m.group(1), int(ver_m.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    login_seq = [0]

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_seq[0] += 1
        idx = account.index
        dev_id = f"d.s5{idx:02d}{login_seq[0]:026x}"
        daemon.node_id = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            rows = []
            if daemon.name in active_root:
                rows.append({"org": root_name[0], "spaceId": GROUP_UUID, "role": "owner" if daemon.name == "s5-a1" else "member"})
            if daemon.name in active_child:
                rows.append({"org": child_name[0], "spaceId": CHILD_UUID, "parent": root_name[0], "tailnetId": GROUP_UUID, "role": "owner" if daemon.name == "s5-a1" else "member"})
            return {"orgs": rows}
        if method == "org.create":
            child_name[0] = f"group-{CHILD_UUID}"
            active_child.add(daemon.name)
            return {"org": child_name[0], "spaceId": CHILD_UUID, "parent": root_name[0], "tailnetId": GROUP_UUID, "devicePublished": True}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            if params["org"] == root_name[0]:
                return {"address": _encode_v2(GROUP_UUID)}
            return {"address": _encode_v2(CHILD_UUID)}
        if method == "org.request":
            addr = str(params["address"])
            if daemon.name == "s5-b2" and addr == _encode_v2(GROUP_UUID) and not b2_pending_submitted[0]:
                b2_pending_submitted[0] = True
                out_p = daemon.root / "home" / "state" / "org" / "request-mailbox" / "outgoing" / "local.json"
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(json.dumps({"nonce": "n-pos", "requestId": s5a_req_id}), encoding="utf-8")
                raise RequestPortError("REQUEST_PENDING", "pending while authority stopped", {"requestId": s5a_req_id})
            if daemon.name == "s5-b2" and addr == _encode_v2(GROUP_UUID) and withdrawn_b2_s5a[0]:
                withdrawn_b2_s5a[0] = False
                out_p = daemon.root / "home" / "state" / "org" / "request-mailbox" / "outgoing" / "local.json"
                out_p.write_text(json.dumps({"nonce": "n-pos", "requestId": s5a_req_id, "reply": s5a_reply_ct}), encoding="utf-8")
                raise RequestPortError("INVITE_REVOKED", "generation withdrawn")
            with s5b_lock:
                if addr == _encode_v2(GROUP_UUID):
                    if daemon.name == "s5-b2" and root_removed_s5b[0]:
                        raise RequestPortError("INVITE_REVOKED", "generation withdrawn")
                    active_root.add(daemon.name)
                    _sync_stores()
                    return {"ok": True, "spaceId": GROUP_UUID}
                if addr == _encode_v2(CHILD_UUID):
                    if daemon.name == "s5-b2" and child_removed[0]:
                        raise RequestPortError("INVITE_REVOKED", "generation withdrawn")
                    active_child.add(daemon.name)
                    return {"ok": True, "spaceId": CHILD_UUID}
            raise AssertionError(f"unexpected address: {addr}")
        if method == "org.remove":
            target_org = str(params["org"])
            if params.get("confirmed") is not True:
                return {
                    "phase": "pending-confirmation",
                    "operationId": f"rm-{target_org}",
                    "deviceIds": [daemons["s5-b1"].node_id],
                    "tailnetUnchanged": target_org == child_name[0],
                }
            confirm_calls[0] += 1
            if confirm_calls[0] == 1:
                raise RequestPortError("MEMBERSHIP_SIDECAR_TIMEOUT", "retryable withdrawal timeout")
            with s5b_lock:
                if target_org == child_name[0]:
                    child_removed[0] = True
                    active_child.discard("s5-b1")
                    active_child.discard("s5-b2")
                    return {
                        "phase": "complete",
                        "operationId": params["operationId"],
                        "tailnetUnchanged": True,
                    }
                active_root.discard("s5-b1")
                active_root.discard("s5-b2")
                active_child.discard("s5-b1")
                active_child.discard("s5-b2")
                if confirm_calls[0] == 2:
                    withdrawn_b2_s5a[0] = True
                    _write_s5a_mailbox(withdrawn=True)
                else:
                    root_removed_s5b[0] = True
                _sync_stores()
                return {
                    "phase": "complete",
                    "operationId": params["operationId"],
                    "tailnetUnchanged": False,
                }
        if method == "orgfs.members":
            sid = params["spaceId"]
            active = active_root if sid == GROUP_UUID else active_child
            members = [{"space_id": sid, "user": "user:owner-0", "mode": "rw", "added_by": "user:owner-0", "added_at": "2026-12-14T01:00:00Z"}]
            if "s5-b1" in active or "s5-b2" in active:
                members.append({"space_id": sid, "user": "user:owner-1", "mode": "rw", "added_by": "user:owner-0", "added_at": "2026-12-14T01:01:00Z"})
            return {"members": members}
        if method == "org.fetch":
            if daemon.name not in active_root:
                return {"receivedCount": 0, "candidates": []}
            cands = [{"source": src, "publisher": pub, "version": ver} for n, (src, pub, ver) in seeded.items() if n in active_root and n != daemon.name]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "org.delete":
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    real_unreach = seg_core["probe_neighbors_unreachable"]

    def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["hold_seconds"] = 0.02
        kwargs["poll_interval"] = 0.01
        return real_unreach(*args, **kwargs)

    monkeypatch.setitem(seg_globals, "S5_ISSUANCE_OBSERVE_WINDOW_SECONDS", 2.0)
    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS5Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "probe_neighbors_unreachable", fast_unreach)
    for g in (seg_globals, probes_globals, topo_globals):
        monkeypatch.setitem(g, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())

    protected: set[str] = set()
    verdict, evidence = seg_core["run_s5"](tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected)
    assert (verdict.segment, verdict.status) == ("S5", "PASS")
    assert evidence["s5aBeforeRedemption"]["issuanceProof"]["issuanceMatched"] is True
    for k in ("withdrawalRecorded", "approvedReplyUsed", "redemptionRejected", "removeRetried"):
        assert evidence["s5aBeforeRedemption"][k] is True
    assert evidence["s5bChildRemoval"]["childSeatRemoved"] is True and evidence["s5bChildRemoval"]["rootMembershipPreserved"] is True
    assert evidence["s5bRootRemoval"]["rootSeatsAbsent"] is True and isinstance(evidence["s5bRootRemoval"]["redemptionWonBeforeWithdraw"], bool)
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    for secret in (GROUP_UUID, CHILD_UUID, "mobe-org:v2:", s5a_req_id, s5a_op_id, s5a_inv_id, s5a_reply_ct):
        assert secret not in dumped


def test_segment_s3_discovery_creator_redaction_agent_exclusion_and_post_removal_absence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_reg = runpy.run_path(str(SEG_REG))
    seg_globals = seg_reg["run_s3"].__globals__
    probes_globals = seg_reg["create_accepting_root_org"].__globals__
    topo_globals = seg_reg["create_accepting_child_org"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    v2_group = _encode_v2(GROUP_UUID)
    v2_child = _encode_v2(CHILD_UUID)
    v2_default = _encode_v2(DEFAULT_UUID)
    daemons: dict[str, Any] = {}
    u2_in_group = [False]
    b2_detached = [False]
    agent_created = [False]

    class _FakeS3Daemon(_NoopStopMixin):
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)

        def ps(self) -> dict[str, Any]:
            return _ps_snapshot(member_ready=True, assigned_peers=[])

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                return {"ok": True, "devicePublished": True, "spaceId": GROUP_UUID}
            raise AssertionError(f"unexpected CLI command: {args}")

    login_seq = [0]

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_seq[0] += 1
        idx = account.index
        dev_id = f"d.s3{idx:02d}{login_seq[0]:026x}"
        daemon.node_id = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_mint(_issuer: str, account: Any, **_kw: Any) -> str:
        return f"tok-s3-{account.index}"

    def fake_list(_issuer: str, token: str, **_kw: Any) -> list[dict[str, Any]]:
        if token == "tok-s3-0":
            return [
                {"id": DEFAULT_UUID, "type": "personal", "creator": "ou_0", "joinAddress": v2_default},
                {"id": GROUP_UUID, "type": "group", "creator": "ou_0", "joinAddress": v2_group},
                {"id": CHILD_UUID, "type": "group", "creator": "ou_0", "joinAddress": v2_child},
            ]
        if token == "tok-s3-1":
            if u2_in_group[0]:
                return [
                    {"id": GROUP_UUID, "type": "group", "creator": None, "joinAddress": v2_group},
                ]
            return []
        return []

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            return {
                "orgs": [
                    {"org": "group-disc", "spaceId": GROUP_UUID, "role": "owner"},
                    {"org": "child-disc", "spaceId": CHILD_UUID, "parent": "group-disc", "tailnetId": GROUP_UUID, "role": "owner"},
                ]
            }
        if method == "org.create":
            return {"org": f"group-{CHILD_UUID}", "spaceId": CHILD_UUID, "parent": params["parent"], "tailnetId": GROUP_UUID, "devicePublished": True}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": v2_child if params["org"] == f"group-{CHILD_UUID}" else v2_group}
        if method == "org.request":
            u2_in_group[0] = True
            return {"ok": True, "spaceId": GROUP_UUID}
        if method == "agent.create":
            agent_created[0] = True
            return {"agent": {"name": params["name"]}}
        if method == "org.publish":
            return {"published": ["group-disc"], "skipped": [], "errors": []}
        if method == "org.remove":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "op-s3-rm", "deviceIds": ["d.b1"]}
            u2_in_group[0] = False
            return {"phase": "complete", "operationId": "op-s3-rm", "tailnetUnchanged": False}
        if method == "org.delete":
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def fake_detach(daemon: Any) -> None:
        b2_detached[0] = True
        daemon.stop()
        daemon.wait_stopped()

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS3Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", fake_mint)
    monkeypatch.setitem(seg_globals, "registry_list_orgs", fake_list)
    for g in (seg_globals, probes_globals, topo_globals):
        monkeypatch.setitem(g, "daemon_request", fake_request)
    monkeypatch.setitem(seg_globals, "_detach_device_only", fake_detach)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())

    protected: set[str] = set()
    verdict, evidence = seg_reg["run_s3"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected,
    )
    assert (verdict.segment, verdict.status) == ("S3", "PASS")
    for key in (
        "creatorDiscoveryIncludesGroup", "creatorDiscoveryIncludesChild", "memberDiscoveryIncludesGroup",
        "memberDiscoveryExcludesCreatorDefault", "memberDiscoveryCreatorRedactedNull",
        "memberJoinedViaDiscoveredLocator", "agentExcludedFromRegistry",
        "deviceDetachPreservedDiscovery", "postRemovalDiscoveryAbsent",
    ):
        assert evidence[key] is True
    assert agent_created[0] is True and b2_detached[0] is True
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    for secret in ("tok-s3-0", "tok-s3-1", GROUP_UUID, CHILD_UUID, DEFAULT_UUID, "mobe-org:v2:"):
        assert secret not in dumped


def test_segment_s6_distinct_account_baseline_offline_online_leave_and_registry_controls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
        _ProxyV2UnixForwarder,
        _socket_safe_root,
    )

    runner = runpy.run_path(str(RUNNER))
    seg_reg = runpy.run_path(str(SEG_REG))
    seg_globals = seg_reg["run_s6"].__globals__
    probes_globals = seg_reg["expose_and_connect_echo"].__globals__
    topo_globals = seg_reg["capture_home_baseline"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    v2_group = _encode_v2(GROUP_UUID)
    daemons: dict[str, Any] = {}
    joined: set[str] = set()
    left: set[str] = set()
    leave_records: set[str] = set()
    seeded: dict[str, tuple[str, str, int]] = {}
    forwarders: list[_ProxyV2UnixForwarder] = []
    exposed: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
    last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []
    recorded_timeouts: dict[str, float] = {}
    org_name_box = [""]
    b_left_flag = [False]
    default_ids = {"shared-a": DEFAULT_UUID, "shared-b": "88888888-8888-4888-8888-888888888888", "shared-c": "99999999-9999-4999-8999-999999999999"}

    def _sync_stores() -> None:
        for name, d in daemons.items():
            nets: dict[str, dict[str, str]] = {default_ids[name]: {d.node_id: "active"}}
            if name in joined:
                members = {daemons[n].node_id: ("tombstone" if n in left else "active") for n in daemons if n in joined or n in left}
                nets[GROUP_UUID] = members
            _write_tailnet_store(d.root / "home", nets)

    class _FakeS6Daemon(_NoopStopMixin):
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            if self.name == "shared-a":
                leave_records.clear()
            _sync_stores()

        def ps(self) -> dict[str, Any]:
            if self.name not in joined:
                return _ps_snapshot(member_ready=False, assigned_peers=[])
            slot_map = {"shared-a": ["shared-b", "shared-c"], "shared-b": ["shared-c"], "shared-c": []}
            peers = [daemons[t].node_id for t in slot_map.get(self.name, []) if t in joined and t in daemons]
            return _ps_snapshot(member_ready=True, assigned_peers=peers)

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                org_name_box[0] = f"group-{GROUP_UUID}"
                joined.add(self.name)
                _sync_stores()
                return {"ok": True, "devicePublished": True, "spaceId": GROUP_UUID}
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_m = re.search(r"publisher:\s*(\S+)", text)
                ver_m = re.search(r"version:\s*(\d+)", text)
                assert pub_m and ver_m
                seeded[self.name] = (self.node_id, pub_m.group(1), int(ver_m.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        idx = account.index
        dev_id = f"d.s6{idx:030x}"
        daemon.node_id = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            rows = [{"org": f"personal-{daemon.name}", "spaceId": default_ids[daemon.name], "role": "owner"}]
            if daemon.name in joined:
                rows.append({"org": org_name_box[0], "spaceId": GROUP_UUID, "role": "owner" if daemon.name == "shared-a" else "member"})
            return {"orgs": rows}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": v2_group}
        if method == "org.request":
            joined.add(daemon.name)
            _sync_stores()
            return {"ok": True, "spaceId": GROUP_UUID}
        if method == "org.fetch":
            if daemon.name not in joined:
                return {"receivedCount": 0, "candidates": []}
            cands = [{"source": s, "publisher": p, "version": v} for n, (s, p, v) in seeded.items() if n in joined and n != daemon.name]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "network.expose":
            fwd = _ProxyV2UnixForwarder(str(params["target"]).removeprefix("unix:"))
            forwarders.append(fwd)
            last_exposed.append((int(params["port"]), fwd))
            return {"exposure": {"port": params["port"]}}
        if method == "service.grant":
            exposed[str(params["name"])] = last_exposed[-1]
            return {"ok": True}
        if method == "service.guide":
            return {"entry": {"remotePort": exposed[str(params["name"])][0]}}
        if method == "service.connect":
            return {"service": {"localPort": exposed[str(params["name"])][1].port}}
        if method == "org.leave":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": f"lv-{daemon.name}", "deviceIds": [daemon.node_id], "tailnetUnchanged": False}
            joined.discard(daemon.name)
            left.add(daemon.name)
            owner = "owner-2" if daemon.name == "shared-c" else "owner-1"
            if daemon.name == "shared-c":
                leave_records.add(owner)
            else:
                b_left_flag[0] = True
                for fwd in forwarders:
                    fwd.close()
                forwarders.clear()
            _sync_stores()
            return {"phase": "complete", "operationId": params["operationId"], "tailnetUnchanged": False}
        if method == "orgfs.read":
            path = str(params.get("path", ""))
            owner = path.removeprefix("directory/leaves/").removesuffix(".json")
            if owner in leave_records:
                return {"text": "{}"}
            raise RequestPortError("unknown-doc", "absent")
        if method == "org.delete":
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    real_unreach = seg_reg["probe_neighbors_unreachable"]

    def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["hold_seconds"] = 0.02
        kwargs["poll_interval"] = 0.01
        return real_unreach(*args, **kwargs)

    real_reach = seg_reg["probe_neighbors_reachable"]

    def rec_reach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if "item" in kwargs and "timeout" in kwargs:
            recorded_timeouts[str(kwargs["item"])] = float(kwargs["timeout"])
        return real_reach(*args, **kwargs)

    real_echo_outcome = seg_reg["echo_outcome"]
    monkeypatch.setitem(seg_globals, "echo_outcome", lambda sock, msg: "closed" if b_left_flag[0] else real_echo_outcome(sock, msg))
    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS6Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "probe_neighbors_unreachable", fast_unreach)
    monkeypatch.setitem(seg_globals, "probe_neighbors_reachable", rec_reach)
    for g in (seg_globals, probes_globals, topo_globals):
        monkeypatch.setitem(g, "daemon_request", fake_request)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-s6-{acc.index}")
    monkeypatch.setitem(seg_globals, "registry_get_default", lambda *_a, **_k: (200, {"id": DEFAULT_UUID, "type": "personal"}))
    monkeypatch.setitem(seg_globals, "assert_cross_account_registry_controls", lambda *_a, **_k: {
        "u3DefaultIsolated": True, "u3JoinAddressWriteRejected": True, "u3MemberRemoveRejected": True,
        "u1GroupAddressIntact": True, "u2MembershipIntact": True,
    })
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())

    protected: set[str] = set()
    with _socket_safe_root(tmp_path, runner) as root:
        try:
            verdict, evidence = seg_reg["run_s6"](
                root, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected,
            )
        finally:
            for fwd in forwarders:
                fwd.close()

    assert (verdict.segment, verdict.status) == ("S6", "PASS")
    assert recorded_timeouts["pre-probe-B->C"] == 90.0 and recorded_timeouts["pre-probe-C->B"] == 90.0
    for key in ("probeControlPairAB", "probeControlPairAC", "probeControlPairBC"):
        assert evidence[key] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert evidence["offlineLegCompleted"] is True and evidence["step5Cutoff"]["heldConnectionClosed"] is True
    assert evidence["crossAccountRegistryControls"]["u3DefaultIsolated"] is True
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    for secret in (GROUP_UUID, DEFAULT_UUID, "mobe-org:v2:", "tok-s6-0", "tok-s6-1", "tok-s6-2"):
        assert secret not in dumped


def _stopped_create(monkeypatch: pytest.MonkeyPatch, home: Path, cause: Exception, *saved: str) -> DaemonRequestError:
    runtime = SimpleNamespace(facade=SimpleNamespace(spaces=lambda: [SimpleNamespace(space_id=sid) for sid in saved]))
    app = SimpleNamespace(mobe_home=home, _orgfs_runtime=runtime, _log=lambda *_a, **_k: None)
    monkeypatch.setattr(create_handler, "org_create_intent", lambda *_a: {})
    with pytest.raises(DaemonRequestError) as stopped, create_handler._report_saved(app, "group-x", GROUP_UUID, []):
        raise cause
    assert stopped.value.data == {"commitState": "saved" if saved else "unknown"}
    return stopped.value


def _cli_create_reply(monkeypatch: pytest.MonkeyPatch, error: Any) -> dict[str, Any]:
    monkeypatch.setattr(support, "_daemon_request", lambda *_a, **_k: (_ for _ in ()).throw(support.CliError(error.code, str(error), error.data)))
    reply = json.loads(CliRunner().invoke(root_app, ["org", "create", "Research", "--json"]).stdout)
    assert reply["code"] == error.code and reply["data"]["spaceId"] in reply["error"]
    return reply


def test_fatal_prelogin_no_reentry_org_delete_fatal_and_strict_default_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_reg = runpy.run_path(str(SEG_REG))
    reg_mod = runpy.run_path(str(REGISTRY))
    seg_globals = seg_reg["run_s2"].__globals__
    reg_client_globals = seg_globals["registry_get_default"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    http_calls = [0]
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda *_a, **_k: "tok-s2-500")
    monkeypatch.setitem(
        reg_client_globals, "default_http_request",
        lambda *_a, **_k: (http_calls.__setitem__(0, http_calls[0] + 1) or 500, {"error": "no such table: org_default raw-500"}, []),
    )
    verdict, ev = seg_reg["run_s2"](tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), set())
    assert verdict.status == "FAIL" and verdict.extra.get("stopRun") is True
    assert http_calls[0] == 1 and "raw-500" not in json.dumps(ev)
    assert ev["registryCheckpoints"] == [{"checkpoint": "precondition", "httpStatus": 500}]

    probes_mod = runpy.run_path(str(RUNNER.with_name("_org_network_membership_probes.py")))
    topo_mod = runpy.run_path(str(RUNNER.with_name("_org_network_membership_topology.py")))
    from mobe.core.app.daemon_wiring.onboarding.org_registry import _registry_failure
    from mobe.identity import OrgRegistryPrincipalMismatch, OrgRegistryUnavailable

    e2_5xx = _registry_failure(OrgRegistryUnavailable("server-error"))
    assert e2_5xx.code == "DAEMON_ERROR" and str(e2_5xx) == "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
    wire_5xx = RequestPortError(e2_5xx.code, str(e2_5xx), e2_5xx.data)
    e2_404 = _registry_failure(OrgRegistryUnavailable("organization-not-registered"))
    wire_404 = RequestPortError(e2_404.code, str(e2_404), e2_404.data)
    wire_raw = RequestPortError("DAEMON_ERROR", "organization registry failed (ORG_REGISTRY_UNAVAILABLE: raw-db-msg)")
    wire_up = RequestPortError("DAEMON_ERROR", "upstream body echoed ORG_REGISTRY_UNAVAILABLE")

    is_fatal = probes_mod["is_daemon_registry_fatal"]
    assert is_fatal(wire_5xx) is True
    assert is_fatal(RequestPortError("ORG_REGISTRY_UNAVAILABLE", "direct")) is True
    assert is_fatal(wire_404) is False and is_fatal(wire_raw) is False and is_fatal(wire_up) is False

    fake_auth = type("_D", (), {"root": tmp_path / "del-auth"})()
    (fake_auth.root / "state").mkdir(parents=True, exist_ok=True)
    (fake_auth.root / "state" / "daemon.sock").write_text("", encoding="utf-8")
    monkeypatch.setitem(
        probes_mod["cleanup_org_on_authority"].__globals__,
        "daemon_request",
        lambda _d, m, p, **_k: {"operationId": "op-1"} if m == "org.delete" and not p.get("confirmed") else (
            (_ for _ in ()).throw(wire_5xx) if m == "org.delete" else {"ok": True}
        ),
    )
    with pytest.raises(probes_mod["cleanup_org_on_authority"].__globals__["RegistryFatalFailure"]) as del_err:
        probes_mod["cleanup_org_on_authority"](fake_auth, "group-x")
    assert del_err.value.code == "ORG_REGISTRY_UNAVAILABLE" and "organization registry failed" not in del_err.value.detail
    probes_mod["cleanup_org_on_authority"](fake_auth, "group-x", best_effort=True, request_fn=lambda *_a, **_k: (_ for _ in ()).throw(wire_raw))
    probes_mod["cleanup_org_on_authority"](fake_auth, "group-x", best_effort=True, request_fn=lambda *_a, **_k: (_ for _ in ()).throw(wire_404))
    with pytest.raises(probes_mod["RegistryFatalFailure"]):
        probes_mod["leave_preview_and_confirm"](fake_auth, "group-x", step="lv", request_fn=lambda *_a, **_k: (_ for _ in ()).throw(wire_5xx))
    with pytest.raises(topo_mod["raise_if_daemon_registry_fatal"].__globals__["RegistryFatalFailure"]):
        topo_mod["remove_preview_and_confirm"](fake_auth, "group-x", "u", step="rm", request_fn=lambda *_a, **_k: (_ for _ in ()).throw(wire_5xx))

    fold_pol_calls: list[str] = []
    with pytest.raises(probes_mod["ScenarioFailure"]) as fp_err:
        probes_mod["cleanup_org_on_authority"](
            fake_auth, "group-x",
            request_fn=lambda _d, m, _p, **_k: fold_pol_calls.append(m) or (_ for _ in ()).throw(
                RequestPortError("DAEMON_ERROR", f"{m} handler raised an undeclared error code")
            ),
        )
    assert fp_err.value.code == "TEARDOWN_OUTCOME_UNKNOWN" and getattr(fp_err.value, "stop_reason", "") == "teardown_outcome_unknown"
    assert fold_pol_calls == ["org.request_policy.set"]

    for reg_m in ("org.create", "org.request_policy.set", "org.request", "org.leave", "org.remove", "org.delete"):
        assert probes_mod["is_folded_registry_org_error"](RequestPortError("DAEMON_ERROR", f"{reg_m} handler raised an undeclared error code"), method=reg_m) is True
    assert probes_mod["is_folded_registry_org_error"](RequestPortError("DAEMON_ERROR", "org.list handler raised an undeclared error code"), method="org.list") is False
    assert probes_mod["is_folded_registry_org_error"](RequestPortError("unavailable", "claim", {"leg": "org-registry-claim"}), method="org.create") is True
    assert probes_mod["is_folded_registry_org_error"](RequestPortError("unavailable", "tailnet", {"leg": "tailnet-init"}), method="org.create") is False

    real_rows = [(_cli_create_reply(monkeypatch, error), *want) for error, *want in (
        (RequestPortError("DAEMON_ERROR", "org.create handler raised an undeclared error code"), "REGISTRY_OUTCOME_UNKNOWN", True),
        (_stopped_create(monkeypatch, tmp_path, unknown_outcome("unknown", "x")), "REGISTRY_OUTCOME_UNKNOWN", True),
        *((_stopped_create(monkeypatch, tmp_path, cause, GROUP_UUID), *want) for cause, *want in (
            (e2_5xx, "ORG_REGISTRY_UNAVAILABLE", True),
            (e2_404, "REGISTRY_OUTCOME_UNKNOWN", True),
            (_registry_failure(OrgRegistryPrincipalMismatch("account-mismatch")), "REGISTRY_OUTCOME_UNKNOWN", True),
            (DaemonRequestError("IDENTITY_UNBOUND", "no account"), "REGISTRY_OUTCOME_UNKNOWN", True),
            (DaemonRequestError("AUTHORITY_UNREACHABLE", "lost reply"), "ORG_CREATE_FAILED", False),
            (DaemonRequestError("DAEMON_ERROR", "DAEMON_ERROR in registry"), "REGISTRY_OUTCOME_UNKNOWN", True),
            (RuntimeError("stop"), "ORG_CREATE_FAILED", False),
        )),
    )]
    for cli_resp, want_code, want_stop in (*real_rows,
        ({"ok": False, "code": "DAEMON_ERROR", "error": "org.create handler raised an undeclared error code"}, "REGISTRY_OUTCOME_UNKNOWN", True),
        ({"ok": False, "code": "unavailable", "error": "claim unavailable", "data": {"leg": "org-registry-claim"}}, "REGISTRY_OUTCOME_UNKNOWN", True),
        ({"ok": False, "code": "unavailable", "error": "tailnet down", "data": {"leg": "tailnet-init"}}, "ORG_CREATE_FAILED", False),
    ):
        cli_auth = type("_C", (), {"command": lambda _s, *a, _r=cli_resp, **_k: _r})()
        with pytest.raises(probes_mod["ScenarioFailure"]) as c_err:
            probes_mod["create_accepting_root_org"](cli_auth, "group-x", protected=set(), step="s1")
        assert c_err.value.code == want_code and (getattr(c_err.value, "stop_run", False) is True) is want_stop

    tracker = reg_mod["RunDefaultTracker"]()
    prot: set[str] = set()
    for bad_body in ({"org": {"type": "personal"}}, {"org": {"id": "not-uuid4"}}, {"org": None}):
        with pytest.raises(reg_mod["ScenarioFailure"]) as mal_err:
            reg_mod["registry_get_default"](STAGING, "tok-mal", http_request=lambda *_a, _b=bad_body, **_k: (200, _b, []))
        assert mal_err.value.code in {"REGISTRY_RESPONSE_INVALID", "REGISTRY_API_FAILED"}
    untracked_calls = [0]
    res_no_snap = tracker.cleanup_run_created_default(
        STAGING, config.accounts[0], [], protected=prot, step="td",
        mint_fn=lambda *_a, **_k: (untracked_calls.__setitem__(0, untracked_calls[0] + 1) or "t"),
        get_default_fn=lambda *_a, **_k: (untracked_calls.__setitem__(0, untracked_calls[0] + 1) or 200, {"id": DEFAULT_UUID}),
    )
    assert res_no_snap["cleaned"] is False and untracked_calls[0] == 0

    d_bad = type("_D", (), {"root": tmp_path / "bad-auth", "node_id": "dev-bad"})()
    store_p = d_bad.root / "home" / "tailnet" / "membership.json"
    store_p.parent.mkdir(parents=True, exist_ok=True)
    store_p.write_text(json.dumps({"tailnets": {DEFAULT_UUID: {"role": "authority", "authorityDeviceId": "dev-bad", "tailnetId": DEFAULT_UUID, "members": {}}}}), encoding="utf-8")
    assert reg_mod["find_verified_default_authority"](
        [("d1", d_bad)], DEFAULT_UUID,
        request_fn=lambda *_a, **_k: {"orgs": [{"org": "child-x", "spaceId": DEFAULT_UUID, "parent": "root-x", "tailnetId": GROUP_UUID}]},
    ) is None
    org_del_calls, def_calls = [], [0]
    td_tracker = reg_mod["RunDefaultTracker"]()
    td_tracker.record_preexisting(0, None)
    td_verdict, td_ev = reg_mod["finalize_segment_teardown"](
        reg_mod["SegmentVerdict"]("S1", "FAIL", step="step2", item="org.create", code="ORG_CREATE_FAILED"), {"verdict": "FAIL"},
        tracker=td_tracker, config=config, protected=prot, step="td",
        cleanup_orgs=((fake_auth, "child-1"), (fake_auth, "root-1")), default_groups=((0, [("a1", fake_auth)]),), defaults_cleaned=False,
        cleanup_org_fn=lambda _a, name: org_del_calls.append(name) or (_ for _ in ()).throw(reg_mod["RegistryFatalFailure"]("reg down", step="td", item="org.delete", code="ORG_REGISTRY_UNAVAILABLE")),
        get_default_fn=lambda *_a, **_k: (def_calls.__setitem__(0, def_calls[0] + 1) or 404, None),
    )
    assert td_verdict.extra.get("stopRun") is True and td_ev.get("cleanupIncomplete") is True and td_ev.get("teardownFatalCode") == "ORG_REGISTRY_UNAVAILABLE"
    assert org_del_calls == ["child-1"] and def_calls[0] == 0
    td_tracker_pre = reg_mod["RunDefaultTracker"]()
    td_tracker_pre.record_preexisting(0, DEFAULT_UUID)
    with pytest.raises(reg_mod["ScenarioFailure"]) as chg_err:
        td_tracker_pre.cleanup_run_created_default(
            STAGING, config.accounts[0], [], protected=prot, step="td", expected_uuid=DEFAULT_UUID,
            mint_fn=lambda *_a, **_k: "tok-pre", get_default_fn=lambda *_a, **_k: (200, {"id": GROUP_UUID}),
        )
    assert chg_err.value.code == "DEFAULT_ORG_CHANGED"
