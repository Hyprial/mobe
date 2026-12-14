"""Fail-first offline tests for F2 E2E-034 registry, removal, and S2/S3/S5/S6 segments.

Decision record (F2 staging scenario wiring, 2026-12-14):
- Covers frozen C2 BetterAuth org-registry routes (GET /orgs, GET /orgs/default,
  GET/POST /orgs/:orgId/join-address, POST /orgs/:orgId/members/remove,
  POST /orgs/:orgId/delete), strict redaction of tokens and locators, and 5xx /
  unexpected API failure stops.
- Covers S2 concurrent default-org claim preconditions (DEFAULT_ORG_PREEXISTING
  -> BLOCKED) and synchronized dual-home convergence, S3 creator vs non-creator
  discovery (creator=null redaction, default exclusion, agent exclusion,
  device-only detach preservation, post-removal absence), S5 removal before and
  during redemption (S5a withdrawn generation refusal, S5b child removal
  preserving root and root removal clearing both devices with bounded retry on
  MEMBERSHIP_SIDECAR_TIMEOUT), and S6 cross-account registry authorization
  controls plus preserved distinct-UID baseline-aware N1b/N2 controls.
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
from typing import Any

import pytest

from mobe.daemon import NetworkProfile
from mobe.kernel import RequestPortError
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
                "tailnetId": tid,
                "closed": False,
                "members": {
                    dev: {
                        "deviceId": dev,
                        "state": state,
                        "clientPublicByServer": {"nodekey:srv": f"nodekey:derived-{dev}"},
                    }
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
            "slots": {
                "poolSize": 32,
                "free": max(0, 32 - len(assigned_peers)),
                "assigned": [{"slot": idx, "peer": peer} for idx, peer in enumerate(assigned_peers)],
            },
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

    def fake_http(
        url: str,
        *,
        method: str,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, dict[str, Any], list[str]]:
        token = headers.get("authorization", "")
        calls.append((method, url, token))
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs":
            if token == "Bearer tok-500":
                return 500, {"error": "internal_error", "error_description": "no such table: org"}, []
            if token == "Bearer tok-u2":
                return 200, {
                    "orgs": [
                        {
                            "id": GROUP_UUID,
                            "type": "group",
                            "creator": None,
                            "createdAt": 1700000000000,
                            "joinAddress": v2_group,
                        }
                    ]
                }, []
            return 200, {"orgs": []}, []
        if url == f"{STAGING}/api/auth/mobe/org-registry/orgs/default":
            if token == "Bearer tok-u3":
                return 404, {"error": "org_not_found"}, []
            return 200, {
                "org": {
                    "id": DEFAULT_UUID,
                    "type": "personal",
                    "creator": "ou_u1",
                    "createdAt": 1700000000000,
                    "joinAddress": None,
                }
            }, []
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
    assert "tok-500" not in str(err_500.value)
    assert "no such table" not in err_500.value.detail

    result = registry["assert_cross_account_registry_controls"](
        STAGING,
        u1_token="tok-u1",
        u2_token="tok-u2",
        u3_token="tok-u3",
        u1_default_id=DEFAULT_UUID,
        group_id=GROUP_UUID,
        group_address=v2_group,
        u2_uid="ou_u2",
        http_request=fake_http,
    )
    assert result == {
        "u3DefaultIsolated": True,
        "u3JoinAddressWriteRejected": True,
        "u3MemberRemoveRejected": True,
        "u1GroupAddressIntact": True,
        "u2MembershipIntact": True,
    }
    serialized = json.dumps(result)
    for secret in ("tok-u1", "tok-u2", "tok-u3", DEFAULT_UUID, GROUP_UUID, "ou_u2", "mobe-org:v2:"):
        assert secret not in serialized


def test_segment_s2_blocks_on_preexisting_default_and_passes_on_converged_concurrent_claims(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_reg = runpy.run_path(str(SEG_REG))
    seg_globals = seg_reg["run_s2"].__globals__
    probes_globals = seg_reg["probe_neighbors_reachable"].__globals__
    topo_globals = seg_reg["read_org_seat_snapshot"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda *_a, **_kw: "tok-s2-secret")
    monkeypatch.setitem(
        seg_globals,
        "registry_get_default",
        lambda *_a, **_kw: (200, {"id": DEFAULT_UUID, "type": "personal", "creator": "ou_0"}),
    )

    v_blocked, ev_blocked = seg_reg["run_s2"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), set(),
    )
    assert v_blocked.segment == "S2"
    assert v_blocked.status == "BLOCKED"
    assert v_blocked.code == "DEFAULT_ORG_PREEXISTING"
    assert ev_blocked["verdict"] == "BLOCKED"
    assert DEFAULT_UUID not in json.dumps(ev_blocked)

    daemons: dict[str, Any] = {}
    seeded: dict[str, tuple[str, str, int]] = {}
    login_count = [0]
    default_calls = [0]

    class _FakeS2Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            dev_states = {d.node_id: "active" for d in daemons.values()}
            _write_tailnet_store(self.root / "home", {DEFAULT_UUID: dev_states})

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            peers = [d.node_id for n, d in daemons.items() if n != self.name]
            return _ps_snapshot(member_ready=True, assigned_peers=peers)

        def command(self, *args: str) -> dict[str, Any]:
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_m = re.search(r"publisher:\s*(\S+)", text)
                ver_m = re.search(r"version:\s*(\d+)", text)
                assert pub_m and ver_m
                seeded[self.name] = (self.node_id, pub_m.group(1), int(ver_m.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_count[0] += 1
        dev_id = f"d.s2{login_count[0]:030x}"
        daemon.node_id = dev_id
        return _identity(account.index, "owner-0", "ou_0", dev_id)

    def fake_get_default(*_a: Any, **_kw: Any) -> tuple[int, dict[str, Any] | None]:
        default_calls[0] += 1
        if default_calls[0] == 1:
            return 404, None
        return 200, {"id": DEFAULT_UUID, "type": "personal", "creator": "ou_0", "joinAddress": _encode_v2(DEFAULT_UUID)}

    def fake_list_orgs(*_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        return [{"id": DEFAULT_UUID, "type": "personal", "creator": "ou_0", "joinAddress": _encode_v2(DEFAULT_UUID)}]

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            return {"orgs": [{"org": "personal-0", "spaceId": DEFAULT_UUID, "role": "owner", "devices": 2}]}
        if method == "orgfs.members":
            return {
                "members": [
                    {
                        "space_id": DEFAULT_UUID,
                        "user": "user:owner-0",
                        "mode": "rw",
                        "added_by": "user:owner-0",
                        "added_at": "2026-12-14T02:00:00Z",
                    }
                ]
            }
        if method == "orgfs.ls":
            return {"nodes": [{"name": f"{d.node_id}.json", "deleted": False} for d in daemons.values()]}
        if method == "org.fetch":
            cands = [
                {"source": src, "publisher": pub, "version": ver}
                for n, (src, pub, ver) in seeded.items()
                if n != daemon.name
            ]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            return {"ok": True}
        raise AssertionError(f"unexpected daemon_request: {method}")

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS2Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "registry_get_default", fake_get_default)
    monkeypatch.setitem(seg_globals, "registry_list_orgs", fake_list_orgs)
    monkeypatch.setitem(seg_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        probes_globals["TAILCAT"],
        "_read_address",
        lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip(),
    )

    v_pass, ev_pass = seg_reg["run_s2"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), set(),
    )
    assert v_pass.segment == "S2"
    assert v_pass.status == "PASS"
    assert ev_pass["defaultCount"] == 1
    assert ev_pass["winningUuidValid"] is True
    assert ev_pass["orgIdEqual"] is True
    assert ev_pass["singleSeatPreserved"] is True
    assert DEFAULT_UUID not in json.dumps(ev_pass)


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

    class _FakeS5Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            _sync_stores()

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            if self.name not in active_root:
                return _ps_snapshot(member_ready=False, assigned_peers=[])
            peers = [daemons[n].node_id for n in sorted(active_root) if n != self.name]
            return _ps_snapshot(member_ready=True, assigned_peers=peers)

        def command(self, *args: str) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                root_name[0] = args[2]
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
                rows.append({
                    "org": child_name[0],
                    "spaceId": CHILD_UUID,
                    "parent": root_name[0],
                    "tailnetId": GROUP_UUID,
                    "role": "owner" if daemon.name == "s5-a1" else "member",
                })
            return {"orgs": rows}
        if method == "org.create":
            child_name[0] = str(params["org"])
            active_child.add(daemon.name)
            return {
                "org": child_name[0],
                "spaceId": CHILD_UUID,
                "parent": root_name[0],
                "tailnetId": GROUP_UUID,
                "devicePublished": True,
            }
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
                raise RequestPortError("REQUEST_PENDING", "pending while authority stopped")
            if daemon.name == "s5-b2" and addr == _encode_v2(GROUP_UUID) and withdrawn_b2_s5a[0]:
                withdrawn_b2_s5a[0] = False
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
            members = [
                {
                    "space_id": sid,
                    "user": "user:owner-0",
                    "mode": "rw",
                    "added_by": "user:owner-0",
                    "added_at": "2026-12-14T01:00:00Z",
                }
            ]
            if "s5-b1" in active or "s5-b2" in active:
                members.append({
                    "space_id": sid,
                    "user": "user:owner-1",
                    "mode": "rw",
                    "added_by": "user:owner-0",
                    "added_at": "2026-12-14T01:01:00Z",
                })
            return {"members": members}
        if method == "org.fetch":
            if daemon.name not in active_root:
                return {"receivedCount": 0, "candidates": []}
            cands = [
                {"source": src, "publisher": pub, "version": ver}
                for n, (src, pub, ver) in seeded.items()
                if n in active_root and n != daemon.name
            ]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "org.delete":
            return {"ok": True}
        raise AssertionError(f"unexpected daemon_request: {method}")

    real_unreach = seg_core["probe_neighbors_unreachable"]

    def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["hold_seconds"] = 0.02
        kwargs["poll_interval"] = 0.01
        return real_unreach(*args, **kwargs)

    monkeypatch.setitem(seg_globals, "S5_ISSUANCE_SETTLE_SECONDS", 0.0)
    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS5Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "probe_neighbors_unreachable", fast_unreach)
    monkeypatch.setitem(seg_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        probes_globals["TAILCAT"],
        "_read_address",
        lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip(),
    )

    protected: set[str] = set()
    verdict, evidence = seg_core["run_s5"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected,
    )
    assert verdict.segment == "S5"
    assert verdict.status == "PASS"
    assert evidence["s5aBeforeRedemption"]["redemptionRejected"] is True
    assert evidence["s5aBeforeRedemption"]["removeRetried"] is True
    assert evidence["s5bChildRemoval"]["childSeatRemoved"] is True
    assert evidence["s5bChildRemoval"]["rootMembershipPreserved"] is True
    assert evidence["s5bRootRemoval"]["rootSeatsAbsent"] is True
    assert isinstance(evidence["s5bRootRemoval"]["redemptionWonBeforeWithdraw"], bool)
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    assert GROUP_UUID not in dumped
    assert CHILD_UUID not in dumped
    assert "mobe-org:v2:" not in dumped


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

    class _FakeS3Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            return _ps_snapshot(member_ready=True, assigned_peers=[])

        def command(self, *args: str) -> dict[str, Any]:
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
            return {"org": params["org"], "spaceId": CHILD_UUID, "parent": params["parent"], "tailnetId": GROUP_UUID, "devicePublished": True}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": v2_child if "s3c-" in str(params["org"]) else v2_group}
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
            return {"ok": True}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def fake_detach(daemon: Any) -> None:
        b2_detached[0] = True
        daemon.stop()
        daemon.wait_stopped()

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS3Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", fake_mint)
    monkeypatch.setitem(seg_globals, "registry_list_orgs", fake_list)
    monkeypatch.setitem(seg_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
    monkeypatch.setitem(seg_globals, "_detach_device_only", fake_detach)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        probes_globals["TAILCAT"],
        "_read_address",
        lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip(),
    )

    protected: set[str] = set()
    verdict, evidence = seg_reg["run_s3"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected,
    )
    assert verdict.segment == "S3"
    assert verdict.status == "PASS"
    assert evidence["creatorDiscoveryIncludesGroup"] is True
    assert evidence["creatorDiscoveryIncludesChild"] is True
    assert evidence["memberDiscoveryIncludesGroup"] is True
    assert evidence["memberDiscoveryExcludesCreatorDefault"] is True
    assert evidence["memberDiscoveryCreatorRedactedNull"] is True
    assert evidence["memberJoinedViaDiscoveredLocator"] is True
    assert evidence["agentExcludedFromRegistry"] is True
    assert evidence["deviceDetachPreservedDiscovery"] is True
    assert evidence["postRemovalDiscoveryAbsent"] is True
    assert agent_created[0] is True
    assert b2_detached[0] is True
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

    class _FakeS6Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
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

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            if self.name not in joined:
                return _ps_snapshot(member_ready=False, assigned_peers=[])
            slot_map = {"shared-a": ["shared-b", "shared-c"], "shared-b": ["shared-c"], "shared-c": []}
            peers = [daemons[t].node_id for t in slot_map.get(self.name, []) if t in joined and t in daemons]
            return _ps_snapshot(member_ready=True, assigned_peers=peers)

        def command(self, *args: str) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                org_name_box[0] = args[2]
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
            return {"ok": True}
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
    monkeypatch.setitem(
        seg_globals,
        "echo_outcome",
        lambda sock, msg: "closed" if b_left_flag[0] else real_echo_outcome(sock, msg),
    )
    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS6Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "probe_neighbors_unreachable", fast_unreach)
    monkeypatch.setitem(seg_globals, "probe_neighbors_reachable", rec_reach)
    monkeypatch.setitem(seg_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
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

    assert verdict.segment == "S6"
    assert verdict.status == "PASS"
    assert recorded_timeouts["pre-probe-B->C"] == 90.0
    assert recorded_timeouts["pre-probe-C->B"] == 90.0
    assert evidence["probeControlPairAB"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert evidence["probeControlPairAC"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert evidence["probeControlPairBC"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert evidence["offlineLegCompleted"] is True
    assert evidence["step5Cutoff"]["heldConnectionClosed"] is True
    assert evidence["crossAccountRegistryControls"]["u3DefaultIsolated"] is True
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    for secret in (GROUP_UUID, DEFAULT_UUID, "mobe-org:v2:", "tok-s6-0", "tok-s6-1", "tok-s6-2"):
        assert secret not in dumped
