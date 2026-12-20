"""S2 OrgFS publication and verified default teardown controls."""

from __future__ import annotations

import json
import re
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.network_profile import NetworkProfile
from tests.integration.e2e.harness.diagnostics.e2e034.test_echo_backend_and_unexpected import (
    _apply_env,
    _encode_v2_address,
    _identity,
    _valid_env,
)

ROOT = Path(__file__).resolve().parents[7]
RUNNER = ROOT / "contract/e2e/run-org-network-membership.py"
SEG_REG = ROOT / "contract/e2e/_org_network_membership_segments_registry.py"
STAGING = "https://auth-staging.example.test"
DEFAULT_UUID = "77777777-7777-4777-8777-777777777777"


def _install_s2_double(
    run: Any, monkeypatch: pytest.MonkeyPatch, default_uuid: str, *, directory_devices: int = 2,
    publication_delay: bool = False, seat_count: int = 1,
) -> Any:
    seat_reads = 0
    seg_globals = run.__globals__
    probes_globals = seg_globals["probe_neighbors_reachable"].__globals__
    seat_globals = seg_globals["wait_for_authority_account_seat"].__globals__
    if not publication_delay:
        monkeypatch.setitem(seat_globals, "SEAT_PUBLICATION_TIMEOUT_SECONDS", 0)
    daemons: dict[str, Any] = {}
    seeded: dict[str, tuple[str, str, int]] = {}
    login_count = [0]
    delayed_post_reads = [2]
    default_row = {"id": default_uuid, "type": "personal", "creator": "ou_0", "joinAddress": _encode_v2_address(default_uuid)}
    active_default: dict[str, dict[str, Any] | None] = {"row": None}
    deleted: list[str] = []

    class _Daemon:
        def __init__(self, executable: Path, root: Path, name: str, **_kw: Any) -> None:
            self.executable, self.root, self.name, self.node_id, self.env = executable, root, name, name, {}
            self.root.mkdir(parents=True, exist_ok=True)
            daemons[name] = self

        def start(self) -> None:
            addr = self.root / "home" / "state" / "tailcat" / "address"
            addr.parent.mkdir(parents=True, exist_ok=True)
            addr.write_text(f"tc-addr-{self.name}", encoding="utf-8")
            authority_id = daemons["s2-d2"].node_id
            role = "authority" if self.name == "s2-d2" else "member"
            members = {d.node_id: {"deviceId": d.node_id, "state": "active"} for d in daemons.values()}
            store = self.root / "home" / "tailnet" / "membership.json"
            store.parent.mkdir(parents=True, exist_ok=True)
            row = {"role": role, "authorityDeviceId": authority_id, "authority": {"deviceId": authority_id}, "tailnetId": default_uuid, "closed": False, "members": members}
            store.write_text(json.dumps({"tailnets": {default_uuid: row}}), encoding="utf-8")

        def stop(self) -> None:
            return None

        def wait_stopped(self) -> None:
            return None

        def ps(self) -> dict[str, Any]:
            peers = [d.node_id for n, d in daemons.items() if n != self.name]
            return {"forwarding": {"readiness": {"sidecar": True, "control": True, "member": True}, "slots": {"poolSize": 32, "free": 32 - len(peers), "assigned": [{"slot": i, "peer": p} for i, p in enumerate(peers)]}, "peers": [{"peer": p, "dialed": True} for p in peers]}}

        def command(self, *args: str, exits: tuple[int, ...] = (0,)) -> dict[str, Any]:
            if args[:3] == ("org", "context", "import"):
                text = Path(args[3]).read_text(encoding="utf-8")
                pub_m, ver_m = re.search(r"publisher:\s*(\S+)", text), re.search(r"version:\s*(\d+)", text)
                assert pub_m and ver_m
                seeded[self.name] = (self.node_id, pub_m.group(1), int(ver_m.group(1)))
                return {"ok": True, "adopted": True}
            raise AssertionError(f"unexpected CLI command: {args}")

    def fake_login(daemon: Any, _profile: Any, _binary: str, account: Any, **_kw: Any) -> Any:
        login_count[0] += 1
        active_default["row"] = default_row
        daemon.node_id = f"d.s2{login_count[0]:030x}"
        return _identity(account.index, "owner-0", "ou_0", daemon.node_id)

    def fake_get_default(*_a: Any, **kw: Any) -> tuple[int, dict[str, Any] | None]:
        delayed = kw.get("step") == "step2-registry" and delayed_post_reads[0] > 0
        if delayed:
            delayed_post_reads[0] -= 1
        row = None if delayed else active_default["row"]
        status = 404 if row is None else 200
        if kw.get("on_status") is not None:
            kw["on_status"](status)
        return status, row

    def fake_request(daemon: Any, method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if method == "org.list":
            rows = [{"org": "personal-0", "spaceId": default_uuid, "role": "owner", "devices": 2}]
            return {"orgs": rows}
        if method == "orgfs.members":
            member = {"space_id": default_uuid, "user": "user:owner-0", "mode": "rw", "added_by": "user:owner-0", "added_at": "2026-12-14T02:00:00Z"}
            return {"members": [member] * seat_count}
        if method == "orgfs.ls":
            nonlocal seat_reads
            seat_reads += 1
            device_count = 1 if publication_delay and seat_reads == 1 else directory_devices
            devices = list(daemons.values())[:device_count]
            return {"nodes": [{"name": f"{d.node_id}.json", "deleted": False} for d in devices]}
        if method == "orgfs.read":
            device_id = Path(params["path"]).stem
            assert device_id in {d.node_id for d in daemons.values()}
            return {"text": json.dumps({"deviceId": device_id, "owner": "owner-0"})}
        if method == "org.fetch":
            cands = [{"source": src, "publisher": pub, "version": ver} for n, (src, pub, ver) in seeded.items() if n != daemon.name]
            return {"receivedCount": len(cands), "candidates": cands}
        if method == "org.request_policy.set":
            return {"ok": True}
        if method == "org.delete":
            if params.get("confirmed") is not True:
                return {"phase": "pending-confirmation", "operationId": "op-s2-del"}
            deleted.append(daemon.name)
            return {"phase": "complete", "confirmed": True, "operationId": "op-s2-del"}
        raise AssertionError(f"unexpected daemon_request: {method}")

    def registry_delete(*_args: Any, **_kwargs: Any) -> tuple[int, dict[str, Any]]:
        active_default["row"] = None
        return 200, {"id": default_uuid, "deleted": True}

    monkeypatch.setitem(seg_globals, "IsolatedDaemon", _Daemon)
    monkeypatch.setitem(seg_globals, "staging_login_account", fake_login)
    monkeypatch.setitem(seg_globals, "mint_mobe_access_token", lambda *_a, **_kw: "tok-s2-secret")
    monkeypatch.setitem(seg_globals, "registry_get_default", fake_get_default)
    monkeypatch.setitem(seg_globals, "registry_list_orgs", lambda *_a, **_kw: [default_row])
    tracker_globals = seg_globals["RunDefaultTracker"].__init__.__globals__
    monkeypatch.setitem(tracker_globals, "registry_delete_org", registry_delete)
    monkeypatch.setitem(tracker_globals, "verified_account_uid", lambda *_a, **_kw: "ou_0")
    for globals_map in (seg_globals, probes_globals, seat_globals):
        monkeypatch.setitem(globals_map, "daemon_request", fake_request)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_configure_tailcat", lambda *_a, **_kw: None)
    monkeypatch.setitem(probes_globals["TAILCAT"], "_read_address", lambda d: (d.root / "home/state/tailcat/address").read_text(encoding="utf-8").strip())
    return SimpleNamespace(protected={"tok-s2-secret", "private-upstream-row"}, active_default=active_default, default_row=default_row, deleted=deleted)


@pytest.mark.parametrize("publication_delay", [False, True])
def test_segment_s2_fresh_claim_and_teardown_record_observed_status_checkpoints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, publication_delay: bool,
) -> None:
    runner = runpy.run_path(str(RUNNER))
    run = runpy.run_path(str(SEG_REG))["run_s2"]
    state = _install_s2_double(run, monkeypatch, DEFAULT_UUID, publication_delay=publication_delay)
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    verdict, evidence = run(
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), state.protected,
    )
    assert (verdict.segment, verdict.status) == ("S2", "PASS")
    assert evidence["claimMode"] == "fresh-claim" and evidence["freshClaimConfigurationVerified"] is True
    assert "freshClaimRaceExercised" not in evidence and isinstance(evidence["concurrentOverlapObserved"], bool)
    assert evidence["defaultAccountVerified"] is True and evidence["defaultCount"] == 1
    assert evidence["winningUuidValid"] is True and evidence["orgIdEqual"] is True
    assert evidence["singleSeatPreserved"] is True and evidence["authorityVerified"] is True
    assert evidence["authoritySeatInitial"]["devicesPerSeat"][0]["deviceCount"] == (1 if publication_delay else 2)
    assert evidence["authoritySeat"] == {"seatCount": 1, "devicesPerSeat": [{"deviceCount": 2, "deviceIds": ["d1", "d2"]}]}
    assert evidence["authorityScope"] == "local" and evidence["winningAuthoritySlot"] == "d2"
    assert evidence["defaultCleanup"]["cleaned"] is True and state.active_default["row"] is None and state.deleted == ["s2-d2"]
    checkpoints = evidence["registryCheckpoints"]
    assert checkpoints[0] == {"checkpoint": "precondition", "httpStatus": 404}
    assert checkpoints[1:3] == [{"checkpoint": "step2-registry", "httpStatus": 404}] * 2
    assert {"checkpoint": "step2-registry", "httpStatus": 200} in checkpoints
    assert checkpoints[-1] == {"checkpoint": "step4-teardown", "httpStatus": 404}
    artifact = runner["_write_evidence"]({"scenario": "E2E-034", "S2": evidence}, state.protected)
    assert artifact is not None
    artifact_text = artifact.read_text(encoding="utf-8")
    for secret in (DEFAULT_UUID, "tok-s2-secret", "private-upstream-row", "mobe-org:v2:", "ou_0", "owner-0"):
        assert secret not in artifact_text
    assert json.loads(artifact_text)["S2"]["registryCheckpoints"] == checkpoints


@pytest.mark.parametrize(("seat_count", "expected_slots"), [(1, ["d1"]), (2, ["d1", "d2"])])
def test_segment_s2_failed_seat_keeps_counts_device_slots_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seat_count: int, expected_slots: list[str],
) -> None:
    runner = runpy.run_path(str(RUNNER))
    run = runpy.run_path(str(SEG_REG))["run_s2"]
    state = _install_s2_double(run, monkeypatch, DEFAULT_UUID, directory_devices=len(expected_slots), seat_count=seat_count)
    env = _valid_env(tmp_path)
    _apply_env(monkeypatch, env, tmp_path)
    config = runner["validate_preconditions"](env)
    profile = NetworkProfile(org="e2e-034", issuer=STAGING, client_id="mobe")
    verdict, evidence = run(
        tmp_path, Path(sys.executable), config, profile, {"host": "127.0.0.1"}, runner["ProbeCounter"](), state.protected,
    )
    assert (verdict.status, verdict.code) == ("FAIL", "DEFAULT_SEAT_INVALID")
    assert evidence["authoritySeat"] == {
        "seatCount": seat_count,
        "devicesPerSeat": [{"deviceCount": len(expected_slots), "deviceIds": expected_slots}] * seat_count,
    }
    assert evidence["defaultCleanup"]["authorityDeleteConfirmed"] is True
    assert evidence["defaultCleanup"]["registryDeleteConfirmed"] is True
    assert evidence["defaultCleanup"]["absenceVerified"] is True
    assert state.active_default["row"] is None
    assert "d.s2" not in json.dumps(evidence)
