"""Fail-first offline tests for F2 E2E-034 baseline sets, topology, S1, and S4.

Decision record (F2 staging scenario wiring, 2026-12-14):
- Covers per-home baseline network sets (excluding unrelated login-created
  default networks from target-group isolation and post-join delta assertions),
  canonical lowercase UUID4 and strict mobe-org:v2 verification against the
  frozen C2/D shared vector, exact root UUID and inherited-child topology,
  same-UID distinct-device owner/non-owner seat preservation (S1), removal of
  the temporary FAIL(KP-365) / revisit=P6 exit-code exemption, and S4 UUID
  group locator plus synthetic mobe-org:v1 boundary refusal.
- Never contacts any network service or reads real staging credentials.
"""

from __future__ import annotations

import base64
import json
import re
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile
from mobe.kernel import RequestPortError
from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _ProxyV2UnixForwarder,
    _apply_env,
    _identity,
    _socket_safe_root,
    _valid_env,
)

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
TOPOLOGY = ROOT / "contract/e2e/_org_network_membership_topology.py"
STAGING = "https://auth-staging.example.test"

SHARED_VECTOR_ORG_ID = "12345678-1234-4234-8234-123456789abc"
SHARED_VECTOR_ISSUER = "https://issuer.example.invalid"
SHARED_VECTOR_MAILBOX_ID = "abcdefghijklmnopqrstuv"
SHARED_VECTOR_NODEKEY = "nodekey:" + "01" * 32
SHARED_VECTOR_TOKEN = (
    "mobe-org:v2:"
    "eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEi"
    "LCJpc3N1ZXIiOiJodHRwczovL2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhYmNkZWZnaGlqa2xtbm9wcXJzdHV2Iiwib3JnSWQiOiIxMjM0NTY3OC0xMjM0LTQyMzQtODIzNC0xMjM0NTY3ODlhYmMifQ"
)

ROOT_UUID = "11111111-1111-4111-8111-111111111111"
CHILD_UUID = "22222222-2222-4222-8222-222222222222"
DEFAULT_U1_UUID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DEFAULT_U2_UUID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
S4_UUID = "44444444-4444-4444-8444-444444444444"


def _encode_v2(
    org_id: str,
    *,
    issuer: str = STAGING,
    mailbox_id: str = SHARED_VECTOR_MAILBOX_ID,
    nodekey: str = SHARED_VECTOR_NODEKEY,
) -> str:
    payload = {
        "authorityServerPublic": nodekey,
        "issuer": issuer,
        "mailboxId": mailbox_id,
        "orgId": org_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "mobe-org:v2:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _write_tailnet_store(home: Path, tailnets: dict[str, list[str]]) -> None:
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
                        "state": "active",
                        "clientPublicByServer": {"nodekey:srv": f"nodekey:derived-{dev}"},
                    }
                    for dev in devs
                },
            }
            for tid, devs in tailnets.items()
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


def test_f2_segment_names_and_kp365_exemption_removed() -> None:
    runner = runpy.run_path(str(RUNNER))
    assert runner["SEGMENT_NAMES"] == ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10")
    SegmentVerdict = runner["SegmentVerdict"]
    compute_exit_code = runner["compute_exit_code"]
    classify_s1 = runner["classify_s1_join_error"]
    format_result_line = runner["format_result_line"]

    conflict = classify_s1("MEMBER_CONFLICT")
    assert conflict.segment == "S1"
    assert conflict.status == "FAIL"
    assert conflict.code == "MEMBER_CONFLICT"
    line = format_result_line(conflict)
    assert line.startswith("RESULT S1 FAIL ")
    assert "FAIL(KP-365)" not in line
    assert "exit-code=unaffected" not in line
    assert "revisit=P6" not in line

    all_pass = [SegmentVerdict(seg, "PASS") for seg in runner["SEGMENT_NAMES"]]
    assert compute_exit_code(all_pass) == 0
    assert compute_exit_code([conflict, *all_pass[1:]]) == 1
    assert compute_exit_code([SegmentVerdict("S1", "FAIL(KP-365)"), *all_pass[1:]]) == 1
    assert compute_exit_code([SegmentVerdict("S2", "BLOCKED"), *all_pass[1:]]) == 3
    assert compute_exit_code([conflict, SegmentVerdict("S2", "BLOCKED"), *all_pass[2:]]) == 1


def test_v2_address_decoder_matches_frozen_shared_vector_and_rejects_v1_and_malformed() -> None:
    topology = runpy.run_path(str(TOPOLOGY))
    decode_v2 = topology["decode_v2_address"]
    assert_v2 = topology["assert_v2_address_matches"]
    is_uuid4 = topology["is_canonical_uuid4"]
    build_v1 = topology["build_synthetic_v1_address"]

    assert is_uuid4(SHARED_VECTOR_ORG_ID) is True
    assert is_uuid4(SHARED_VECTOR_ORG_ID.upper()) is False
    assert is_uuid4("group-legacy-name") is False

    parsed = decode_v2(SHARED_VECTOR_TOKEN)
    assert parsed.org_id == SHARED_VECTOR_ORG_ID
    assert parsed.issuer == SHARED_VECTOR_ISSUER
    assert parsed.mailbox_id == SHARED_VECTOR_MAILBOX_ID
    assert parsed.authority_server_public == SHARED_VECTOR_NODEKEY

    assert_v2(
        SHARED_VECTOR_TOKEN,
        expected_org_id=SHARED_VECTOR_ORG_ID,
        expected_issuer=SHARED_VECTOR_ISSUER,
        step="step1",
        item="org.address",
    )

    synthetic_v1 = build_v1("group-demo", SHARED_VECTOR_ISSUER, SHARED_VECTOR_MAILBOX_ID, SHARED_VECTOR_NODEKEY)
    assert synthetic_v1.startswith("mobe-org:v1:")
    with pytest.raises(ValueError):
        decode_v2(synthetic_v1)

    unsorted_raw = (
        '{"orgId":"12345678-1234-4234-8234-123456789abc",'
        '"issuer":"https://issuer.example.invalid",'
        '"mailboxId":"abcdefghijklmnopqrstuv",'
        f'"authorityServerPublic":"{SHARED_VECTOR_NODEKEY}"}}'
    ).encode("utf-8")
    unsorted_tok = "mobe-org:v2:" + base64.urlsafe_b64encode(unsorted_raw).rstrip(b"=").decode("ascii")
    with pytest.raises(ValueError):
        decode_v2(unsorted_tok)

    padded_tok = SHARED_VECTOR_TOKEN + "="
    with pytest.raises(ValueError):
        decode_v2(padded_tok)

    zero_key_tok = _encode_v2(
        SHARED_VECTOR_ORG_ID,
        issuer=SHARED_VECTOR_ISSUER,
        nodekey="nodekey:" + "0" * 64,
    )
    with pytest.raises(ValueError):
        decode_v2(zero_key_tok)

    http_issuer_tok = _encode_v2(SHARED_VECTOR_ORG_ID, issuer="http://issuer.example.invalid")
    with pytest.raises(ValueError):
        decode_v2(http_issuer_tok)

    ScenarioFailure = runpy.run_path(str(RUNNER))["ScenarioFailure"]
    with pytest.raises(ScenarioFailure) as wrong_uuid:
        assert_v2(
            SHARED_VECTOR_TOKEN,
            expected_org_id=ROOT_UUID,
            expected_issuer=SHARED_VECTOR_ISSUER,
            step="step1",
            item="org.address",
        )
    assert wrong_uuid.value.code == "ADDRESS_UUID_MISMATCH"


def test_per_home_baseline_excludes_default_network_and_checks_root_and_child_deltas(
    tmp_path: Path,
) -> None:
    topology = runpy.run_path(str(TOPOLOGY))
    runner = runpy.run_path(str(RUNNER))
    ScenarioFailure = runner["ScenarioFailure"]

    home = tmp_path / "device-a2" / "home"
    _write_tailnet_store(home, {DEFAULT_U1_UUID: ["d.a1", "d.a2"]})

    class _BaselineDaemon:
        def __init__(self) -> None:
            self.root = tmp_path / "device-a2"
            self.node_id = "d.a2"

        def ps(self) -> dict[str, Any]:
            return _ps_snapshot(member_ready=True, assigned_peers=["d.a1"])

    daemon = _BaselineDaemon()
    orgs_state: list[dict[str, Any]] = [
        {"org": "personal-u1", "spaceId": DEFAULT_U1_UUID, "role": "owner", "devices": 2},
    ]

    def fake_request(_daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        assert_valid_daemon_request_params(method, params)
        assert method == "org.list"
        return {"orgs": list(orgs_state)}

    baseline = topology["capture_home_baseline"](daemon, request_fn=fake_request)
    assert baseline.derived_summary() == {"baselineOrgCount": 1, "baselineTailnetCount": 1}
    assert DEFAULT_U1_UUID not in json.dumps(baseline.derived_summary())

    pre_state = topology["assert_target_group_absent"](
        daemon,
        baseline,
        target_space_id=ROOT_UUID,
        target_org_name="group-test",
        target_peer_device_ids=("d.b1",),
        step="step1-prejoin",
        item="device-a2",
        request_fn=fake_request,
    )
    assert pre_state["targetRosterPresent"] is False
    assert pre_state["addedTailnetCount"] == 0
    assert pre_state["targetPeerSlotCount"] == 0

    _write_tailnet_store(
        home,
        {
            DEFAULT_U1_UUID: ["d.a1", "d.a2"],
            ROOT_UUID: ["d.a1", "d.a2"],
        },
    )
    delta = topology["assert_network_delta"](
        home,
        baseline,
        expected_added_space_id=ROOT_UUID,
        step="step2-root",
        item="a2-networks",
    )
    assert delta == {"addedNetworkCount": 1, "addedMatchesRootUuid": True}

    post_root_ids = frozenset({DEFAULT_U1_UUID, ROOT_UUID})
    unchanged = topology["assert_network_set_unchanged"](
        home,
        post_root_ids,
        step="step3-child",
        item="a2-child-networks",
    )
    assert unchanged == {"networkSetUnchanged": True, "activeNetworkCount": 2}

    _write_tailnet_store(
        home,
        {
            DEFAULT_U1_UUID: ["d.a1", "d.a2"],
            ROOT_UUID: ["d.a1", "d.a2"],
            CHILD_UUID: ["d.a1", "d.a2"],
        },
    )
    with pytest.raises(ScenarioFailure) as extra_net:
        topology["assert_network_set_unchanged"](
            home,
            post_root_ids,
            step="step3-child",
            item="a2-child-networks",
        )
    assert extra_net.value.code == "UNEXPECTED_CHILD_TAILNET"

    joined_ctrl = runner["assert_joined_membership_control"](
        home,
        _ps_snapshot(member_ready=True, assigned_peers=["d.a1"]),
        space_id=ROOT_UUID,
        registered_peer_device_id="d.a1",
        baseline_tailnet_ids=frozenset({DEFAULT_U1_UUID, CHILD_UUID}),
    )
    assert joined_ctrl["rosterPresent"] is True
    assert joined_ctrl["addedTailnetCount"] == 1


def test_segment_s1_same_uid_root_and_inherited_child_owner_and_non_owner_and_conflict_hard_fail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    def _run_s1_case(*, fail_a2_with_conflict: bool, case_name: str) -> tuple[Any, dict[str, Any], set[str]]:
        case_dir = tmp_path / case_name
        case_dir.mkdir()
        seg_core = runpy.run_path(str(ROOT / "contract/e2e/_org_network_membership_segments_core.py"))
        seg_globals = seg_core["run_s1"].__globals__
        probes_globals = seg_core["expose_and_connect_echo"].__globals__
        topo_globals = seg_core["create_accepting_child_org"].__globals__

        daemons: dict[str, Any] = {}
        joined_root: set[str] = set()
        joined_child: set[str] = set()
        root_name_box = [""]
        child_name_box = [""]
        seeded: dict[str, tuple[str, str, int]] = {}
        forwarders: list[_ProxyV2UnixForwarder] = []
        exposed: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
        last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []
        owner_by_daemon: dict[str, str] = {}
        default_by_daemon: dict[str, str] = {}
        protected: set[str] = set()

        members_root: dict[str, dict[str, Any]] = {}
        members_child: dict[str, dict[str, Any]] = {}

        def _sync_stores() -> None:
            root_devs = [daemons[n].node_id for n in sorted(joined_root)]
            for name, d in daemons.items():
                if name not in default_by_daemon:
                    continue
                nets: dict[str, list[str]] = {default_by_daemon[name]: [d.node_id]}
                if name in joined_root:
                    nets[ROOT_UUID] = list(root_devs)
                _write_tailnet_store(d.root / "home", nets)

        class _FakeS1Daemon:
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
                if self.name not in joined_root:
                    return _ps_snapshot(member_ready=True, assigned_peers=[])
                peers = [daemons[n].node_id for n in sorted(joined_root) if n != self.name]
                return _ps_snapshot(member_ready=True, assigned_peers=peers)

            def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
                if args[:2] == ("org", "create"):
                    root_name_box[0] = f"group-{ROOT_UUID}"
                    joined_root.add(self.name)
                    members_root[f"user:{owner_by_daemon[self.name]}"] = {
                        "space_id": ROOT_UUID,
                        "user": f"user:{owner_by_daemon[self.name]}",
                        "mode": "rw",
                        "added_by": f"user:{owner_by_daemon[self.name]}",
                        "added_at": "2026-12-14T01:00:00Z",
                    }
                    _sync_stores()
                    return {"ok": True, "devicePublished": True, "spaceId": ROOT_UUID}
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
            dev_id = f"d.s1{idx:02d}{login_seq[0]:026x}"
            daemon.node_id = dev_id
            owner_by_daemon[daemon.name] = f"owner-{idx}"
            default_by_daemon[daemon.name] = DEFAULT_U1_UUID if idx == 0 else DEFAULT_U2_UUID
            return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

        def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            _check_schema_or_v2_request(method, params)
            if method == "org.list":
                rows: list[dict[str, Any]] = [
                    {
                        "org": f"personal-{owner_by_daemon[daemon.name]}",
                        "spaceId": default_by_daemon[daemon.name],
                        "role": "owner",
                        "devices": 1,
                    }
                ]
                if daemon.name in joined_root:
                    role = "owner" if owner_by_daemon[daemon.name] == "owner-0" else "member"
                    rows.append({
                        "org": root_name_box[0],
                        "spaceId": ROOT_UUID,
                        "role": role,
                        "devices": len(joined_root),
                    })
                if daemon.name in joined_child:
                    role = "owner" if owner_by_daemon[daemon.name] == "owner-0" else "member"
                    rows.append({
                        "org": child_name_box[0],
                        "spaceId": CHILD_UUID,
                        "parent": root_name_box[0],
                        "tailnetId": ROOT_UUID,
                        "role": role,
                        "devices": len(joined_child),
                    })
                return {"orgs": rows}
            if method == "org.create":
                assert params.get("parent") == root_name_box[0]
                child_name_box[0] = f"group-{CHILD_UUID}"
                joined_child.add(daemon.name)
                members_child[f"user:{owner_by_daemon[daemon.name]}"] = {
                    "space_id": CHILD_UUID,
                    "user": f"user:{owner_by_daemon[daemon.name]}",
                    "mode": "rw",
                    "added_by": f"user:{owner_by_daemon[daemon.name]}",
                    "added_at": "2026-12-14T01:05:00Z",
                }
                return {
                    "org": child_name_box[0],
                    "spaceId": CHILD_UUID,
                    "parent": root_name_box[0],
                    "tailnetId": ROOT_UUID,
                    "devicePublished": True,
                }
            if method == "org.request_policy.set":
                return {"ok": True}
            if method == "org.address":
                if params["org"] == root_name_box[0]:
                    return {"address": _encode_v2(ROOT_UUID)}
                if params["org"] == child_name_box[0]:
                    return {"address": _encode_v2(CHILD_UUID)}
                raise AssertionError(f"unknown org.address target: {params}")
            if method == "org.request":
                addr = str(params["address"])
                if fail_a2_with_conflict and daemon.name == "s1-a2":
                    raise RequestPortError("MEMBER_CONFLICT", "duplicate same-account member")
                if addr == _encode_v2(ROOT_UUID):
                    joined_root.add(daemon.name)
                    user_key = f"user:{owner_by_daemon[daemon.name]}"
                    members_root.setdefault(
                        user_key,
                        {
                            "space_id": ROOT_UUID,
                            "user": user_key,
                            "mode": "rw",
                            "added_by": "user:owner-0",
                            "added_at": "2026-12-14T01:10:00Z",
                        },
                    )
                    _sync_stores()
                    return {"ok": True, "spaceId": ROOT_UUID}
                if addr == _encode_v2(CHILD_UUID):
                    joined_child.add(daemon.name)
                    user_key = f"user:{owner_by_daemon[daemon.name]}"
                    members_child.setdefault(
                        user_key,
                        {
                            "space_id": CHILD_UUID,
                            "user": user_key,
                            "mode": "rw",
                            "added_by": "user:owner-0",
                            "added_at": "2026-12-14T01:15:00Z",
                        },
                    )
                    return {"ok": True, "spaceId": CHILD_UUID}
                raise AssertionError(f"unexpected address: {addr}")
            if method == "orgfs.members":
                sid = params["spaceId"]
                if sid == ROOT_UUID:
                    return {"members": list(members_root.values())}
                if sid == CHILD_UUID:
                    return {"members": list(members_child.values())}
                raise RequestPortError("unknown-space", "missing")
            if method == "orgfs.ls":
                sid = params["spaceId"]
                path = str(params.get("path", ""))
                if not path.startswith("directory/devices/"):
                    return {"nodes": [{"name": "org.json", "deleted": False}]}
                owner = path.removeprefix("directory/devices/")
                active_set = joined_root if sid == ROOT_UUID else joined_child
                devs = [
                    daemons[n].node_id
                    for n in sorted(active_set)
                    if owner_by_daemon.get(n) == owner
                ]
                return {"nodes": [{"name": f"{dev}.json", "deleted": False} for dev in devs]}
            if method == "org.fetch":
                if daemon.name not in joined_root:
                    return {"receivedCount": 0, "candidates": []}
                cands = [
                    {"source": src, "publisher": pub, "version": ver}
                    for n, (src, pub, ver) in seeded.items()
                    if n in joined_root and n != daemon.name
                ]
                return {"receivedCount": len(cands), "candidates": cands}
            if method == "network.expose":
                target = str(params["target"])
                fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
                forwarders.append(fwd)
                last_exposed.append((int(params["port"]), fwd))
                return {"exposure": {"port": params["port"]}}
            if method == "service.grant":
                remote_port, fwd = last_exposed[-1]
                exposed[str(params["name"])] = (remote_port, fwd)
                return {"ok": True}
            if method == "service.guide":
                remote_port, _fwd = exposed[str(params["name"])]
                return {"entry": {"remotePort": remote_port}}
            if method == "service.connect":
                _remote_port, fwd = exposed[str(params["name"])]
                return {"service": {"localPort": fwd.port}}
            if method == "org.delete":
                return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-s1-del"}
            raise AssertionError(f"unexpected daemon_request: {method}")

        real_unreach = seg_core["probe_neighbors_unreachable"]

        def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
            kwargs["hold_seconds"] = 0.02
            kwargs["poll_interval"] = 0.01
            return real_unreach(*args, **kwargs)

        monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS1Daemon)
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

        with _socket_safe_root(case_dir, runner) as root:
            try:
                verdict, evidence = seg_core["run_s1"](
                    root,
                    Path(sys.executable),
                    config,
                    profile,
                    {"host": "127.0.0.1"},
                    runner["ProbeCounter"](),
                    protected,
                )
                return verdict, evidence, protected
            finally:
                for fwd in forwarders:
                    fwd.close()

    v_pass, ev_pass, protected_pass = _run_s1_case(fail_a2_with_conflict=False, case_name="s1-pass")
    assert v_pass.segment == "S1"
    assert v_pass.status == "PASS"
    assert ev_pass["ownerRootSeatPreserved"]["roleUnchanged"] is True
    assert ev_pass["ownerRootSeatPreserved"]["addedAtUnchanged"] is True
    assert ev_pass["ownerRootSeatPreserved"]["activeDeviceCount"] == 2
    assert ev_pass["ownerChildTopology"]["childSpaceIdDiffersFromRoot"] is True
    assert ev_pass["ownerChildTopology"]["childInheritsRootTailnet"] is True
    assert ev_pass["ownerChildNetworkSet"]["networkSetUnchanged"] is True
    assert ev_pass["nonOwnerRootSeatPreserved"]["roleUnchanged"] is True
    assert ev_pass["nonOwnerChildSeatPreserved"]["addedAtUnchanged"] is True
    assert ev_pass["nonOwnerChildNetworkSet"]["networkSetUnchanged"] is True
    dumped = json.dumps(runner["redact_structure"](ev_pass, protected_pass))
    assert "mobe-org:v2:" not in dumped
    assert ROOT_UUID not in dumped
    assert CHILD_UUID not in dumped

    v_fail, ev_fail, _ = _run_s1_case(fail_a2_with_conflict=True, case_name="s1-conflict")
    assert v_fail.segment == "S1"
    assert v_fail.status == "FAIL"
    assert v_fail.code == "MEMBER_CONFLICT"
    assert ev_fail["verdict"] == "FAIL"
    assert runner["compute_exit_code"]([v_fail]) == 1


def test_segment_s4_uuid_group_locator_and_v1_boundary_refusal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_core = runpy.run_path(str(ROOT / "contract/e2e/_org_network_membership_segments_core.py"))
    seg_globals = seg_core["run_s4"].__globals__
    probes_globals = seg_core["expose_and_connect_echo"].__globals__
    topo_globals = seg_core["create_accepting_child_org"].__globals__

    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    v2_token = _encode_v2(S4_UUID)
    daemons: dict[str, Any] = {}
    joined: set[str] = set()
    seeded: dict[str, tuple[str, str, int]] = {}
    forwarders: list[_ProxyV2UnixForwarder] = []
    exposed: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
    last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []
    v1_requests_seen: list[str] = []

    class _FakeS4Daemon:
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
            peers = [daemons[n].node_id for n in sorted(joined) if n != self.name]
            return _ps_snapshot(member_ready=self.name in joined, assigned_peers=peers)

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                joined.add(self.name)
                return {"ok": True, "devicePublished": True, "spaceId": S4_UUID}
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
        dev_id = f"d.s4{idx:030x}"
        daemon.node_id = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            return {"orgs": [{"org": "group-s4", "spaceId": S4_UUID}] if daemon.name in joined else []}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": v2_token}
        if method == "org.request":
            addr = str(params["address"])
            if addr.startswith("mobe-org:v1:"):
                v1_requests_seen.append(addr)
                raise RequestPortError("INVALID_ARGUMENT", "mobe-org:v1 addresses are rejected")
            assert addr == v2_token
            joined.add(daemon.name)
            return {"ok": True, "spaceId": S4_UUID}
        if method == "org.fetch":
            cands = [
                {"source": src, "publisher": pub, "version": ver}
                for n, (src, pub, ver) in seeded.items()
                if n in joined and n != daemon.name
            ]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "network.expose":
            target = str(params["target"])
            fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
            forwarders.append(fwd)
            last_exposed.append((int(params["port"]), fwd))
            return {"exposure": {"port": params["port"]}}
        if method == "service.grant":
            remote_port, fwd = last_exposed[-1]
            exposed[str(params["name"])] = (remote_port, fwd)
            return {"ok": True}
        if method == "service.guide":
            remote_port, _fwd = exposed[str(params["name"])]
            return {"entry": {"remotePort": remote_port}}
        if method == "service.connect":
            _remote_port, fwd = exposed[str(params["name"])]
            return {"service": {"localPort": fwd.port}}
        if method == "org.delete":
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-s4-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def fake_registry_lookup(
        issuer: str,
        token: str,
        org_id: str,
        *,
        http_request: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        _ = (issuer, token, http_request)
        assert org_id == S4_UUID
        return 200, {"id": S4_UUID, "type": "group", "joinAddress": v2_token}

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _FakeS4Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda *_a, **_kw: "tok-s4-secret")
    monkeypatch.setitem(seg_globals, "registry_get_join_address", fake_registry_lookup)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        probes_globals["TAILCAT"],
        "_read_address",
        lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip(),
    )

    protected: set[str] = set()
    with _socket_safe_root(tmp_path, runner) as root:
        try:
            verdict, evidence = seg_core["run_s4"](
                root,
                Path(sys.executable),
                config,
                profile,
                {"host": "127.0.0.1"},
                runner["ProbeCounter"](),
                protected,
            )
        finally:
            for fwd in forwarders:
                fwd.close()

    assert verdict.segment == "S4"
    assert verdict.status == "PASS"
    assert evidence["v2AddressMatchesSpaceId"] is True
    assert evidence["registryLocatorMatchesAddress"] is True
    assert evidence["invitedSpaceMatchesAddressUuid"] is True
    assert evidence["postJoinTcpBidirectional"] is True
    assert evidence["v1Rejected"] is True
    assert evidence["v1RejectionCode"] == "INVALID_ARGUMENT"
    assert len(v1_requests_seen) == 1
    sanitized = json.dumps(runner["redact_structure"](evidence, protected))
    assert "mobe-org:v2:" not in sanitized
    assert "mobe-org:v1:" not in sanitized
    assert "tok-s4-secret" not in sanitized
    assert S4_UUID not in sanitized


@pytest.mark.parametrize(
    ("fault_mode", "expected_code"),
    [
        ("no_issuance", "S5A_ISSUANCE_NOT_OBSERVED"),
        ("wrong_request_id", "S5A_ISSUANCE_NOT_OBSERVED"),
        ("wrong_scope_uuid", "S5A_ISSUANCE_NOT_OBSERVED"),
        ("absent_withdrawal", "S5A_WITHDRAWAL_NOT_RECORDED"),
        ("pending_negative", "S5A_PENDING_NOT_WITHDRAWN"),
        ("missing_approved_reply", "S5A_APPROVED_REPLY_NOT_CONSUMED"),
    ],
)
def test_s5a_fail_first_controls_reject_missing_or_mismatched_issuance_withdrawal_and_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault_mode: str, expected_code: str,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    seg_core = runpy.run_path(str(RUNNER.with_name("_org_network_membership_segments_core.py")))
    seg_globals = seg_core["run_s5"].__globals__
    probes_globals = seg_core["probe_neighbors_unreachable"].__globals__
    topo_globals = seg_core["remove_preview_and_confirm"].__globals__
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    req_id, op_id, inv_id = "req-s5a-secret-9001", "mbxop-secret-0123456789abcdef", "inv-secret-9001"
    reply_ct, other_req_id = "ct-sealed-secret-payload-9001", "req-wrong-other-8888"
    other_uuid = "99999999-9999-4999-8999-999999999999"
    daemons: dict[str, Any] = {}
    root_name, active_root, b2_held, b2_removed = [""], set(), [False], [False]

    def _write_a1_mailbox(*, withdrawn: bool = False) -> None:
        mbx = daemons["s5-a1"].root / "home" / "state" / "org" / "request-mailbox"
        (mbx / "issuances").mkdir(parents=True, exist_ok=True)
        (mbx / "requests").mkdir(parents=True, exist_ok=True)
        use_req = other_req_id if fault_mode == "wrong_request_id" else req_id
        use_space = other_uuid if fault_mode == "wrong_scope_uuid" else ROOT_UUID
        issuance: dict[str, Any] = {
            "version": 1, "operationId": op_id, "replyBindingVersion": 2, "org": root_name[0],
            "spaceId": use_space, "tailnetId": use_space, "mailboxId": "mbx-s5a-01",
            "requestId": use_req, "sub": "ou_1", "preferredUsername": "owner-1",
            "devicePublicKey": "nodekey:" + "3" * 64, "token": "secret-invite-token-9001",
            "tokenDigest": "digest-9001", "expiresAtMs": 4_102_444_800_000,
            "inviteStored": True, "storedInviteId": inv_id,
            "seatVersion": {"spaceId": use_space, "sub": "ou_1", "principal": "user:owner-1", "aclSpaceId": use_space},
        }
        if withdrawn and fault_mode != "absent_withdrawal":
            issuance["seatWithdrawal"] = "complete"
        (mbx / "issuances" / "row.json").write_text(json.dumps(issuance), encoding="utf-8")
        (mbx / "requests" / "row.json").write_text(json.dumps({
            "version": 1, "spaceId": use_space, "mailboxId": "mbx-s5a-01", "requestId": use_req,
            "operationId": op_id, "sub": "ou_1", "preferredUsername": "owner-1",
            "devicePublicKey": "nodekey:" + "3" * 64, "state": "replied",
            "decision": "approve", "replyCiphertext": reply_ct,
        }), encoding="utf-8")

    def _sync_stores() -> None:
        if "s5-a1" in daemons:
            _write_tailnet_store(
                daemons["s5-a1"].root / "home",
                {ROOT_UUID: {d.node_id: ("active" if n in active_root else "tombstone") for n, d in daemons.items()}},
            )
        for n in ("s5-b1", "s5-b2"):
            if n in daemons:
                nets = {ROOT_UUID: {daemons["s5-a1"].node_id: "active", daemons[n].node_id: "active"}} if n in active_root else {}
                _write_tailnet_store(daemons[n].root / "home", nets)

    class _FakeS5aDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            (self.root / "state").mkdir(parents=True, exist_ok=True)
            if self.name == "s5-a1" and b2_held[0] and fault_mode != "no_issuance":
                _write_a1_mailbox(withdrawn=False)
            _sync_stores()

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            return _ps_snapshot(member_ready=self.name in active_root, assigned_peers=[])

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                root_name[0] = f"group-{ROOT_UUID}"
                active_root.add(self.name)
                _sync_stores()
                return {"ok": True, "devicePublished": True, "spaceId": ROOT_UUID}
            if args[:3] == ("org", "context", "import"):
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    login_seq = [0]

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_seq[0] += 1
        dev_id = f"d.s5f{account.index:02d}{login_seq[0]:025x}"
        daemon.node_id = dev_id
        return _identity(account.index, f"owner-{account.index}", f"ou_{account.index}", dev_id)

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        _check_schema_or_v2_request(method, params)
        if method == "org.list":
            return {"orgs": [{"org": root_name[0], "spaceId": ROOT_UUID}] if daemon.name in active_root else []}
        if method == "org.create":
            return {"org": f"group-{CHILD_UUID}", "spaceId": CHILD_UUID, "parent": root_name[0], "tailnetId": ROOT_UUID, "devicePublished": True}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            return {"phase": "complete", "confirmed": True, "operationId": params["operationId"]} if params.get("confirmed") is True else {"phase": "pending-confirmation", "operationId": "op-s5-del"}
        if method == "org.address":
            return {"address": _encode_v2(ROOT_UUID) if params["org"] == root_name[0] else _encode_v2(CHILD_UUID)}
        if method == "org.request":
            if daemon.name == "s5-b1":
                active_root.add("s5-b1")
                _sync_stores()
                return {"ok": True, "spaceId": ROOT_UUID}
            if daemon.name == "s5-b2" and not b2_held[0]:
                b2_held[0] = True
                out_path = daemon.root / "home" / "state" / "org" / "request-mailbox" / "outgoing" / "local.json"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps({"nonce": "n-1", "requestId": req_id}), encoding="utf-8")
                raise RequestPortError("REQUEST_PENDING", "held", {"requestId": req_id, "retryAfterMs": 5000})
            if daemon.name == "s5-b2" and b2_removed[0]:
                if fault_mode == "pending_negative":
                    raise RequestPortError("REQUEST_PENDING", "still pending")
                if fault_mode != "missing_approved_reply":
                    out_path = daemon.root / "home" / "state" / "org" / "request-mailbox" / "outgoing" / "local.json"
                    out_path.write_text(json.dumps({"nonce": "n-1", "requestId": req_id, "reply": reply_ct}), encoding="utf-8")
                raise RequestPortError("SERVICE_UNAVAILABLE", "withdrawn")
            raise AssertionError(f"unexpected org.request on {daemon.name}")
        if method == "org.remove":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "rm-s5a", "deviceIds": [daemons["s5-b1"].node_id]}
            b2_removed[0] = True
            active_root.discard("s5-b1")
            active_root.discard("s5-b2")
            _write_a1_mailbox(withdrawn=True)
            _sync_stores()
            return {"phase": "complete", "operationId": "rm-s5a", "tailnetUnchanged": False}
        if method == "org.fetch":
            return {"receivedCount": 0, "candidates": []}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def _fast_join(daemon: Any, address: str, **_kw: Any) -> tuple[bool, dict[str, Any] | None, str]:
        try:
            return True, fake_request(daemon, "org.request", {"address": address}), ""
        except RequestPortError as err:
            return False, None, str(err.code or "FAILED")

    for name, val in (
        ("IsolatedDaemon", _FakeS5aDaemon), ("staging_login_account", fake_login),
        ("daemon_request", fake_request), ("join_via_org_request", _fast_join),
    ):
        monkeypatch.setitem(seg_globals, name, val)
    monkeypatch.setitem(probes_globals, "daemon_request", fake_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())
    if "S5_ISSUANCE_OBSERVE_WINDOW_SECONDS" in seg_globals:
        monkeypatch.setitem(seg_globals, "S5_ISSUANCE_OBSERVE_WINDOW_SECONDS", 0.2)
    if "S5_ISSUANCE_SETTLE_SECONDS" in seg_globals:
        monkeypatch.setitem(seg_globals, "S5_ISSUANCE_SETTLE_SECONDS", 0.01)

    protected: set[str] = set()
    verdict, evidence = seg_core["run_s5"](
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), protected,
    )
    assert verdict.segment == "S5"
    assert verdict.status == "FAIL"
    assert verdict.code == expected_code
    dumped = json.dumps(runner["redact_structure"](evidence, protected))
    for secret in (req_id, other_req_id, op_id, inv_id, reply_ct, ROOT_UUID, other_uuid, "secret-invite-token-9001"):
        assert secret not in dumped


def test_identity_lookup_does_not_select_the_first_duplicate_name() -> None:
    lookup = runpy.run_path(str(TOPOLOGY))["read_org_list_row"]
    left = {"org": f"group-{ROOT_UUID}", "spaceId": ROOT_UUID, "name": "Shared"}
    right = {"org": f"group-{CHILD_UUID}", "spaceId": CHILD_UUID, "name": "Shared"}

    def request(*_args):
        return {"orgs": [left, right]}

    assert lookup(None, org_name="Shared", space_id=CHILD_UUID, request_fn=request) == right
    assert lookup(None, org_name="Shared", request_fn=request) is None
