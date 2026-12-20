"""Offline tests for E2E-034 per-pair slot controls and member roster refresh window.

Decision record (E2E-034 pair slot control and member refresh window, 2026-12-11; F2 reconciliation, 2026-12-14):
- Placed in tests/integration/e2e/harness/diagnostics/e2e034/ (5th file of 7) so
  tests/integration/e2e/harness/diagnostics/ stays at its 7-file direct limit and
  test_e2e034_org_network_membership.py stays under 1000 lines.
- Verifies that assert_joined_membership_control no longer requires per-node
  assignedSlotCount >= 1 while still enforcing tailnetCount, rosterPresent,
  memberReady, and registeredPeerAdmitted.
- Verifies assert_pair_slot_control across asymmetric, symmetric, missing, wrong-peer,
  and malformed-slots cases without ever leaking device ids.
- Drives S6 using the real filesystem, real EchoBackend, canonical D4 mobe-org:v2
  address fixtures, and schema-validated daemon IPC fakes to verify asymmetric slot
  PASS/BLOCKED outcomes, probeControlPairAB/AC/BC evidence keys, secret-free output,
  and member-to-member probe timeouts tied to sidecar/mobe-tailcat/internal/membership/runtime.go.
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
from tests.integration.e2e.harness.diagnostics.e2e034.test_daemon_request_schemas import (
    assert_valid_daemon_request_params,
)
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _ProxyV2UnixForwarder,
    _apply_env,
    _identity,
    _socket_safe_root,
    _valid_env,
    _write_membership_store,
)

ROOT = Path(__file__).resolve().parents[6]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
PROBES = ROOT / "contract/e2e/_org_network_membership_probes.py"
CONTROL = ROOT / "contract/e2e/_org_network_membership_control.py"
SIDECAR_RUNTIME = ROOT / "sidecar/mobe-tailcat/internal/membership/runtime.go"
STAGING = "https://auth-staging.example.test"
ASYMMETRIC_SPACE_ID = "22222222-2222-4222-8222-222222222222"
TEST_NODEKEY = "nodekey:" + "01" * 32
TEST_MAILBOX_ID = "abcdefghijklmnopqrstuv"


def _encode_v2_address(org_id: str, *, issuer: str = STAGING) -> str:
    payload = {
        "authorityServerPublic": TEST_NODEKEY,
        "issuer": issuer,
        "mailboxId": TEST_MAILBOX_ID,
        "orgId": org_id,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "mobe-org:v2:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@pytest.fixture(scope="module")
def runner() -> dict[str, Any]:
    return runpy.run_path(str(RUNNER))


def _load_control() -> dict[str, Any]:
    return runpy.run_path(str(CONTROL))


def _ps_with_slots(
    *,
    member_ready: bool = True,
    assigned_peers: list[str] | None = None,
) -> dict[str, Any]:
    peers = assigned_peers or []
    return {
        "forwarding": {
            "readiness": {"sidecar": True, "control": True, "member": member_ready},
            "slots": {
                "poolSize": 32,
                "free": max(0, 32 - len(peers)),
                "assigned": [{"slot": idx, "peer": peer} for idx, peer in enumerate(peers)],
            },
            "peers": [{"peer": peer, "dialed": True} for peer in peers],
        }
    }


def _write_tailnets(home: Path, tailnets: dict[str, Any]) -> None:
    store = home / "tailnet" / "membership.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"schemaVersion": 1, "tailnets": tailnets}), encoding="utf-8")


def test_per_node_joined_control_allows_zero_slots_and_blocks_each_remaining_field(
    runner: dict[str, Any],
    tmp_path: Path,
) -> None:
    PrerequisiteUnavailable = runner["PrerequisiteUnavailable"]
    assert_joined = runner["assert_joined_membership_control"]

    home = tmp_path / "home"
    _write_membership_store(home, "sp-1", ["d.peer-a", "d.peer-b"])

    state = assert_joined(
        home,
        _ps_with_slots(member_ready=True, assigned_peers=[]),
        space_id="sp-1",
        registered_peer_device_id="d.peer-a",
    )
    assert state["tailnetCount"] == 1
    assert state["rosterPresent"] is True
    assert state["memberReady"] is True
    assert state["registeredPeerAdmitted"] is True
    assert state["assignedSlotCount"] == 0

    empty_home = tmp_path / "home-empty"
    _write_tailnets(empty_home, {})
    with pytest.raises(PrerequisiteUnavailable) as exc_count:
        assert_joined(
            empty_home,
            _ps_with_slots(member_ready=True, assigned_peers=[]),
            space_id="sp-1",
            registered_peer_device_id="d.peer-a",
        )
    assert exc_count.value.item == "probe-control.tailnetCount"

    other_space_home = tmp_path / "home-other-space"
    _write_membership_store(other_space_home, "sp-other", ["d.peer-a"])
    with pytest.raises(PrerequisiteUnavailable) as exc_roster:
        assert_joined(
            other_space_home,
            _ps_with_slots(member_ready=True, assigned_peers=[]),
            space_id="sp-1",
            registered_peer_device_id="d.peer-a",
        )
    assert exc_roster.value.item == "probe-control.rosterPresent"

    with pytest.raises(PrerequisiteUnavailable) as exc_ready:
        assert_joined(
            home,
            _ps_with_slots(member_ready=False, assigned_peers=["d.peer-a"]),
            space_id="sp-1",
            registered_peer_device_id="d.peer-a",
        )
    assert exc_ready.value.item == "probe-control.memberReady"

    with pytest.raises(PrerequisiteUnavailable) as exc_admitted:
        assert_joined(
            home,
            _ps_with_slots(member_ready=True, assigned_peers=["d.peer-a"]),
            space_id="sp-1",
            registered_peer_device_id="d.missing-peer",
        )
    assert exc_admitted.value.item == "probe-control.registeredPeerAdmitted"


@pytest.mark.parametrize(
    ("case_name", "left_ps", "right_ps", "expected_dialing_sides"),
    [
        (
            "left-lists-right",
            _ps_with_slots(assigned_peers=["d.right-sentinel-222"]),
            _ps_with_slots(assigned_peers=[]),
            1,
        ),
        (
            "right-lists-left",
            _ps_with_slots(assigned_peers=[]),
            _ps_with_slots(assigned_peers=["d.left-sentinel-111"]),
            1,
        ),
        (
            "both-list-each-other",
            _ps_with_slots(assigned_peers=["d.right-sentinel-222"]),
            _ps_with_slots(assigned_peers=["d.left-sentinel-111"]),
            2,
        ),
        (
            "neither-lists-other",
            _ps_with_slots(assigned_peers=[]),
            _ps_with_slots(assigned_peers=[]),
            None,
        ),
        (
            "third-device-only",
            _ps_with_slots(assigned_peers=["d.third-device-333"]),
            _ps_with_slots(assigned_peers=["d.third-device-333"]),
            None,
        ),
        (
            "slots-null",
            {"forwarding": {"slots": None}},
            {"forwarding": {"slots": None}},
            None,
        ),
        (
            "slots-missing",
            {"forwarding": {}},
            {},
            None,
        ),
        (
            "assigned-not-a-list",
            {"forwarding": {"slots": {"assigned": "not-a-list"}}},
            {"forwarding": {"slots": {"assigned": {"peer": "d.left-sentinel-111"}}}},
            None,
        ),
    ],
)
def test_pair_slot_control_table(
    runner: dict[str, Any],
    case_name: str,
    left_ps: dict[str, Any],
    right_ps: dict[str, Any],
    expected_dialing_sides: int | None,
) -> None:
    _ = case_name
    control = _load_control()
    assert_pair_slot = control["assert_pair_slot_control"]
    PrerequisiteUnavailable = runner["PrerequisiteUnavailable"]

    left_id = "d.left-sentinel-111"
    right_id = "d.right-sentinel-222"

    if expected_dialing_sides is not None:
        result = assert_pair_slot(left_ps, left_id, right_ps, right_id)
        assert result == {"pairSlotAssigned": True, "dialingSides": expected_dialing_sides}
        serialized = json.dumps(result)
        assert left_id not in serialized
        assert right_id not in serialized
        return

    with pytest.raises(PrerequisiteUnavailable) as exc_info:
        assert_pair_slot(left_ps, left_id, right_ps, right_id)
    assert exc_info.value.item == "probe-control.pairSlot"
    message = str(exc_info.value)
    assert left_id not in message
    assert right_id not in message


def _run_asymmetric_segment_harness(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    slot_map_by_name: dict[str, list[str]],
    stop_at_n2_login: bool = False,
    stop_at_n2_leave: bool = False,
    recorded_probe_timeouts: dict[str, float] | None = None,
) -> tuple[Any, dict[str, Any], dict[str, str]]:
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")

    main_globals = runner["main"].__globals__
    s6_globals = main_globals["run_s6"].__globals__
    probes_globals = runner["expose_and_connect_echo"].__globals__
    topo_globals = s6_globals["capture_home_baseline"].__globals__

    space_id = ASYMMETRIC_SPACE_ID
    v2_address = _encode_v2_address(space_id)
    joined_daemons: set[str] = set()
    seeded_challenges: dict[str, tuple[str, str, int]] = {}
    forwarders: list[_ProxyV2UnixForwarder] = []
    exposed_by_service: dict[str, tuple[int, _ProxyV2UnixForwarder]] = {}
    last_exposed: list[tuple[int, _ProxyV2UnixForwarder]] = []
    daemons_by_name: dict[str, Any] = {}
    device_ids_by_name: dict[str, str] = {}

    class _AsymmetricDaemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable = executable
            self.root = root
            self.name = name
            self.node_id = name
            self.env: dict[str, str] = {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons_by_name[name] = self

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
            if self.name not in joined_daemons:
                return _ps_with_slots(member_ready=False, assigned_peers=[])
            target_names = slot_map_by_name.get(self.name, [])
            peer_ids = [
                daemons_by_name[target].node_id
                for target in target_names
                if target in joined_daemons and target in daemons_by_name
            ]
            return _ps_with_slots(member_ready=True, assigned_peers=peer_ids)

        def command(self, *args: str) -> dict[str, Any]:
            if args[:2] == ("org", "create"):
                joined_daemons.add(self.name)
                _sync_stores()
                return {"ok": True, "devicePublished": True, "spaceId": space_id}
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_match = re.search(r"publisher:\s*(\S+)", text)
                ver_match = re.search(r"version:\s*(\d+)", text)
                assert pub_match is not None and ver_match is not None
                seeded_challenges[self.name] = (self.node_id, pub_match.group(1), int(ver_match.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def _sync_stores() -> None:
        devs = [daemons_by_name[name].node_id for name in sorted(joined_daemons)]
        for name in joined_daemons:
            _write_membership_store(daemons_by_name[name].root / "home", space_id, devs)

    PrerequisiteUnavailable = runner["PrerequisiteUnavailable"]
    login_counter = [0]

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        if stop_at_n2_login and account.index == 2:
            raise PrerequisiteUnavailable("stop-after-n1b", item="test-stop")
        login_counter[0] += 1
        idx = account.index
        dev_id = f"d.sentinel{idx:02d}{login_counter[0]:024x}"
        daemon.node_id = dev_id
        device_ids_by_name[daemon.name] = dev_id
        return _identity(idx, f"owner-{idx}", f"ou_{idx}", dev_id)

    def fake_daemon_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        assert_valid_daemon_request_params(method, params)
        if stop_at_n2_leave and method == "org.leave":
            raise PrerequisiteUnavailable("stop-after-n2-preconditions", item="test-stop-n2")
        if method == "org.list":
            role = "owner" if daemon.name == "shared-a" else "member"
            return {
                "orgs": [{"org": "org-demo", "spaceId": space_id, "role": role}]
                if daemon.name in joined_daemons
                else []
            }
        if method == "org.fetch":
            if daemon.name not in joined_daemons:
                return {"receivedCount": 0, "candidates": []}
            candidates = [
                {"source": src, "publisher": pub, "version": ver}
                for name, (src, pub, ver) in seeded_challenges.items()
                if name in joined_daemons and name != daemon.name
            ]
            return {"receivedCount": len(candidates), "candidates": candidates}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.address":
            return {"address": v2_address}
        if method == "org.request":
            joined_daemons.add(daemon.name)
            _sync_stores()
            return {"ok": True, "spaceId": space_id}
        if method == "network.expose":
            target = str(params["target"])
            assert target.startswith("unix:")
            fwd = _ProxyV2UnixForwarder(target.removeprefix("unix:"))
            forwarders.append(fwd)
            last_exposed.append((int(params["port"]), fwd))
            return {"exposure": {"port": params["port"]}}
        if method == "service.grant":
            remote_port, fwd = last_exposed[-1]
            exposed_by_service[str(params["name"])] = (remote_port, fwd)
            return {"ok": True}
        if method == "service.guide":
            remote_port, _fwd = exposed_by_service[str(params["name"])]
            return {"entry": {"remotePort": remote_port}}
        if method == "service.connect":
            _remote_port, fwd = exposed_by_service[str(params["name"])]
            return {"service": {"localPort": fwd.port}}
        if method == "org.delete":
            return {"ok": True}
        raise AssertionError(f"unexpected daemon_request: {method}")

    real_unreach = s6_globals["probe_neighbors_unreachable"]

    def fast_unreach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        kwargs["hold_seconds"] = 0.02
        kwargs["poll_interval"] = 0.01
        return real_unreach(*args, **kwargs)

    real_reach = s6_globals["probe_neighbors_reachable"]

    def recording_reach(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if recorded_probe_timeouts is not None and "item" in kwargs and "timeout" in kwargs:
            recorded_probe_timeouts[str(kwargs["item"])] = float(kwargs["timeout"])
        return real_reach(*args, **kwargs)

    monkeypatch.setitem(s6_globals, "IsolatedDaemon", _AsymmetricDaemon)
    monkeypatch.setitem(s6_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(s6_globals, "probe_neighbors_unreachable", fast_unreach)
    monkeypatch.setitem(s6_globals, "probe_neighbors_reachable", recording_reach)
    monkeypatch.setitem(s6_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(s6_globals, "mint_mobe_access_token", lambda _i, acc, **_k: f"tok-asym-{acc.index}")
    monkeypatch.setitem(s6_globals, "registry_get_default", lambda *_a, **_k: (404, None))
    monkeypatch.setitem(
        s6_globals,
        "assert_cross_account_registry_controls",
        lambda *_a, **_k: {
            "u3DefaultIsolated": True,
            "u3JoinAddressWriteRejected": True,
            "u3MemberRemoveRejected": True,
            "u1GroupAddressIntact": True,
            "u2MembershipIntact": True,
        },
    )
    monkeypatch.setitem(probes_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(topo_globals, "daemon_request", fake_daemon_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(
        probes_globals["TAILCAT"],
        "_read_address",
        lambda d: (d.root / "home" / "state" / "tailcat" / "address").read_text(encoding="utf-8").strip(),
    )

    with _socket_safe_root(tmp_path, runner) as root:
        try:
            v_s6, ev_s6 = runner["_run_s6"](
                root,
                Path(sys.executable),
                config,
                profile,
                {"host": "127.0.0.1"},
                runner["ProbeCounter"](),
                set(),
            )
            return v_s6, ev_s6, device_ids_by_name
        finally:
            for fwd in forwarders:
                fwd.close()


@pytest.mark.parametrize(
    ("slot_map", "expect_pass"),
    [
        ({"shared-a": [], "shared-b": ["shared-a"]}, True),
        ({"shared-a": ["shared-b"], "shared-b": []}, True),
        ({"shared-a": [], "shared-b": []}, False),
    ],
)
def test_segment_s6_pair_slot_control_handles_asymmetric_and_missing_slots(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    slot_map: dict[str, list[str]],
    expect_pass: bool,
) -> None:
    v_s6, ev_s6, device_ids = _run_asymmetric_segment_harness(
        runner,
        monkeypatch,
        tmp_path,
        slot_map_by_name=slot_map,
        stop_at_n2_login=True,
    )
    line_s6 = runner["format_result_line"](v_s6)
    evidence_json = json.dumps({"S6": ev_s6})

    for dev_id in device_ids.values():
        assert dev_id not in line_s6
        assert dev_id not in evidence_json

    assert v_s6.segment == "S6"
    if expect_pass:
        assert v_s6.status == "BLOCKED"
        assert v_s6.item == "test-stop"
        assert ev_s6["probeControlPairAB"] == {"pairSlotAssigned": True, "dialingSides": 1}
        assert ev_s6["postJoinTcpBidirectional"] is True
    else:
        assert v_s6.status == "BLOCKED"
        assert v_s6.item == "probe-control.pairSlot"
        assert line_s6.startswith("RESULT S6 BLOCKED ")
        assert "item=probe-control.pairSlot" in line_s6
        assert "probeControlPairAB" not in ev_s6


def test_segment_s6_uses_member_probe_window_for_bc_and_enforces_pair_slot_controls(
    runner: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    probes = runpy.run_path(str(PROBES))
    probe_window = probes["PROBE_WINDOW_SECONDS"]
    member_window = probes["MEMBER_PROBE_WINDOW_SECONDS"]

    pass_dir = tmp_path / "pass-case"
    pass_dir.mkdir()
    recorded: dict[str, float] = {}
    v_s6, ev_s6, device_ids = _run_asymmetric_segment_harness(
        runner,
        monkeypatch,
        pass_dir,
        slot_map_by_name={
            "shared-a": ["shared-b", "shared-c"],
            "shared-b": ["shared-c"],
            "shared-c": [],
        },
        stop_at_n2_leave=True,
        recorded_probe_timeouts=recorded,
    )

    assert recorded["pre-probe-B->C"] == member_window
    assert recorded["pre-probe-C->B"] == member_window
    for item in ("pre-probe-A->C", "pre-probe-C->A", "pre-probe-A->B", "pre-probe-B->A"):
        assert recorded[item] == probe_window

    assert ev_s6["probeControlPairAB"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert ev_s6["probeControlPairAC"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert ev_s6["probeControlPairBC"] == {"pairSlotAssigned": True, "dialingSides": 1}
    assert ev_s6["leavePreconditionsMet"] is True
    assert v_s6.segment == "S6"
    assert v_s6.item == "test-stop-n2"

    evidence_json = json.dumps({"S6": ev_s6})
    for dev_id in device_ids.values():
        assert dev_id not in evidence_json
        assert dev_id not in runner["format_result_line"](v_s6)

    miss_dir = tmp_path / "missing-bc-slot"
    miss_dir.mkdir()
    v_s6_miss, ev_s6_miss, device_ids_miss = _run_asymmetric_segment_harness(
        runner,
        monkeypatch,
        miss_dir,
        slot_map_by_name={
            "shared-a": ["shared-b", "shared-c"],
            "shared-b": [],
            "shared-c": [],
        },
        stop_at_n2_leave=True,
    )
    assert v_s6_miss.segment == "S6"
    assert v_s6_miss.status == "BLOCKED"
    assert v_s6_miss.item == "probe-control.pairSlot"
    line_s6_miss = runner["format_result_line"](v_s6_miss)
    assert line_s6_miss.startswith("RESULT S6 BLOCKED ")
    assert "item=probe-control.pairSlot" in line_s6_miss
    assert "probeControlPairAB" in ev_s6_miss
    assert "probeControlPairAC" in ev_s6_miss
    assert "probeControlPairBC" not in ev_s6_miss
    for dev_id in device_ids_miss.values():
        assert dev_id not in line_s6_miss
        assert dev_id not in json.dumps(ev_s6_miss)


def test_member_roster_refresh_constant_matches_sidecar_runtime_ticker() -> None:
    probes = runpy.run_path(str(PROBES))
    runtime_text = SIDECAR_RUNTIME.read_text(encoding="utf-8")
    matches = re.findall(r"\brefresh\s*:=\s*time\.NewTicker\((\d+)\s*\*\s*time\.Second\)", runtime_text)
    assert len(matches) == 1, f"expected exactly one refresh ticker in {SIDECAR_RUNTIME}, found {matches!r}"
    assert float(int(matches[0])) == probes["MEMBER_ROSTER_REFRESH_SECONDS"]
    assert probes["MEMBER_PROBE_WINDOW_SECONDS"] == 90.0
