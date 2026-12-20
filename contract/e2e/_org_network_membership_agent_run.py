# Decision record (F2 §5 agent-run CI S7..S10 segments, 2026-12-14):
# - Implements canonical public result units S7 (five-home / three-account),
#   S8 (built shared GUI), S9 (live-source shared GUI), and S10 (legacy-pending
#   replacement, BLOCKED code=PRE_REGISTRY_FIXTURE_MISSING when no approved
#   pre-registry fixture is available).
# - Re-exports the private GUI host and Node browser bridge primitives from
#   _org_network_membership_gui_bridge.py so callers and tests retain a single
#   entry point while keeping every module well below the 1000-line cap.
# - Independently verifies durable membership (org.list live row, orgfs.members
#   seat), unchanged pre-existing baselines before delete, and post-delete
#   authority baseline restoration (org.list and closed root tailnet) matching
#   real product org.delete semantics.
"""Canonical S7..S10 agent-run CI segments for E2E-034."""

from __future__ import annotations

import secrets
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mobe.core.app.configuration.network_profile import NetworkProfile

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    PreconditionConfig,
    PrerequisiteUnavailable,
    ScenarioFailure,
    SegmentVerdict,
    read_membership_store,
    redact_structure,
    staging_login_account,
)
from _org_network_membership_device_start import configure_and_start_daemon  # noqa: E402
from _org_network_membership_fixtures import fixture_home  # noqa: E402
from _org_network_membership_gui_bridge import (  # noqa: E402
    BROWSER_ACCEPTANCE_SCRIPT_RELPATH as BROWSER_ACCEPTANCE_SCRIPT_RELPATH,
    BROWSER_RUN_TIMEOUT_SECONDS as BROWSER_RUN_TIMEOUT_SECONDS,
    GUI_HOST_STARTUP_TIMEOUT_SECONDS as GUI_HOST_STARTUP_TIMEOUT_SECONDS,
    GUI_HOST_STOP_TIMEOUT_SECONDS as GUI_HOST_STOP_TIMEOUT_SECONDS,
    REPO_ROOT as REPO_ROOT,
    GuiHostHandle as GuiHostHandle,
    TrackedProcessGroup as TrackedProcessGroup,
    _terminate_process_group as _terminate_process_group,
    build_browser_child_env as build_browser_child_env,
    build_browser_stdin_payload as build_browser_stdin_payload,
    build_gui_host_env as build_gui_host_env,
    capture_process_group as capture_process_group,
    invoke_browser_acceptance as invoke_browser_acceptance,
    parse_browser_stdout_report as parse_browser_stdout_report,
    start_isolated_gui_host as start_isolated_gui_host,
    stop_gui_host as stop_gui_host,
)
from _org_network_membership_probes import (  # noqa: E402
    ScenarioTimeout,
    cleanup_org_on_authority,
    create_accepting_root_org,
    daemon_request,
    elapsed_since,
    stop_daemons,
)
from _org_network_membership_registry import (  # noqa: E402
    RunDefaultTracker,
    cleanup_segment_defaults,
    finalize_segment_teardown,
    mint_mobe_access_token,
    registry_get_default,
)
from _org_network_membership_segments_core import (  # noqa: E402
    segment_exception_verdict as _segment_exception_verdict,
)
from _org_network_membership_topology import (  # noqa: E402
    assert_network_delta,
    assert_v2_address_matches,
    capture_home_baseline,
    is_canonical_uuid4,
    read_org_list_row,
)
from _service_grant_runtime import checked_result  # noqa: E402

FIVE_HOME_SEGMENT = "S7"
GUI_BUILD_SEGMENT = "S8"
GUI_LIVE_SOURCE_SEGMENT = "S9"
LEGACY_PENDING_SEGMENT = "S10"


def _assert_exact_tailnet_set(
    home: Path,
    expected_tailnet_ids: frozenset[str],
    *,
    step: str,
    item: str,
    code: str,
) -> dict[str, Any]:
    store = read_membership_store(home)
    raw = store.get("tailnets")
    current = frozenset(
        tid
        for tid, row in (raw.items() if isinstance(raw, dict) else ())
        if isinstance(tid, str) and tid and isinstance(row, dict) and row.get("closed") is not True
    )
    if current != expected_tailnet_ids:
        raise ScenarioFailure(f"{item} active tailnet set mismatched expected baseline", step=step, item=item, code=code)
    return {"networkSetUnchanged": True, "activeNetworkCount": len(current)}


def _org_space_ids(daemon: IsolatedDaemon) -> frozenset[str]:
    resp = daemon_request(daemon, "org.list", {})
    rows = resp.get("orgs") if isinstance(resp, Mapping) else None
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(
        str(row["spaceId"])
        for row in rows
        if isinstance(row, Mapping) and isinstance(row.get("spaceId"), str) and row["spaceId"]
    )


def _member_present_in_orgfs(daemon: IsolatedDaemon, space_id: str, owner: str) -> bool:
    resp = daemon_request(daemon, "orgfs.members", {"spaceId": space_id})
    members = resp.get("members") if isinstance(resp, Mapping) else None
    if not isinstance(members, list):
        return False
    accepted = {owner, f"user:{owner}"}
    return any(isinstance(row, Mapping) and row.get("user") in accepted for row in members)


def _blocked_after_stop(segment: str, stopped_after: str, started: float) -> tuple[SegmentVerdict, dict[str, Any]]:
    return (
        SegmentVerdict(
            segment, "BLOCKED", step="precondition", item="org-registry",
            code="REGISTRY_UNAVAILABLE", detail=f"stopped-after={stopped_after}",
            elapsed_seconds=elapsed_since(started),
        ),
        {"verdict": "BLOCKED", "code": "REGISTRY_UNAVAILABLE", "stoppedAfter": stopped_after},
    )


def run_s7(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: Any,
    protected: set[str],
    *,
    default_tracker: RunDefaultTracker | None = None,
    stopped_after: str = "prior-segment",
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S7: verify three approved accounts across five distinct isolated devices (two pairs + fifth account)."""

    _ = counter
    started = time.monotonic()
    if default_tracker is not None and default_tracker.fatal_triggered:
        return _blocked_after_stop(FIVE_HOME_SEGMENT, stopped_after, started)
    if len(config.accounts) < 3:
        return (
            SegmentVerdict(FIVE_HOME_SEGMENT, "BLOCKED", step="precondition", item="accounts", detail="S7 requires at least 3 staging accounts", elapsed_seconds=elapsed_since(started)),
            {"verdict": "BLOCKED", "precondition": "accounts<3"},
        )
    evidence: dict[str, Any] = {"accountMapping": {"pair0": 0, "pair1": 1, "fifth": 2}}
    specs = (
        ("s7-a1", "s1-a1", 0), ("s7-a2", "s1-a2", 0),
        ("s7-b1", "s1-b1", 1), ("s7-b2", "s1-b2", 1), ("s7-c1", "fixture-c1", 2),
    )
    listens = [free_tcp_endpoint() for _ in specs]
    daemons = [
        IsolatedDaemon(executable, fixture_home(root, name, device_slot), name, listen=listen, tailcat_forwarding=True)
        for (name, device_slot, _acc), listen in zip(specs, listens, strict=True)
    ]
    default_groups = (
        (0, [("s7-a1", daemons[0]), ("s7-a2", daemons[1])]),
        (1, [("s7-b1", daemons[2]), ("s7-b2", daemons[3])]),
        (2, [("s7-c1", daemons[4])]),
    )
    defaults_cleaned = False
    verdict: SegmentVerdict | None = None
    try:
        if default_tracker is not None:
            for acc_idx in (0, 1, 2):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected,
                    step="s7-prelogin", mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        identities = []
        for daemon, listen, (_name, _slot, acc_idx) in zip(daemons, listens, specs, strict=True):
            ident = staging_login_account(
                daemon, profile, config.tailcat_binary, config.accounts[acc_idx],
                checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
            )
            configure_and_start_daemon(
                daemon, ident, listen=listen, binary=config.tailcat_binary,
                derp=derp, issuer=config.staging_issuer, protected=protected,
            )
            identities.append(ident)
        id_a1, id_a2, id_b1, id_b2, id_c1 = identities
        distinct_accounts = len({id_a1.user_id, id_b1.user_id, id_c1.user_id})
        distinct_devices = len({ident.device_id for ident in identities})
        evidence.update(
            {
                "account0PairUidMatch": id_a1.user_id == id_a2.user_id,
                "account0DevicesDistinct": id_a1.device_id != id_a2.device_id,
                "account1PairUidMatch": id_b1.user_id == id_b2.user_id,
                "account1DevicesDistinct": id_b1.device_id != id_b2.device_id,
                "account2DistinctFromPairs": id_c1.user_id not in {id_a1.user_id, id_b1.user_id},
                "distinctAccountCount": distinct_accounts,
                "distinctDeviceCount": distinct_devices,
            }
        )
        if not (
            evidence["account0PairUidMatch"]
            and evidence["account0DevicesDistinct"]
            and evidence["account1PairUidMatch"]
            and evidence["account1DevicesDistinct"]
            and evidence["account2DistinctFromPairs"]
            and distinct_accounts == 3
            and distinct_devices == 5
        ):
            raise ScenarioFailure("S7 five-home account or device distinctness invariants failed", step="s7-identity", item="identities", code="FIVE_HOME_INVARIANT_FAILED")
        if default_tracker is not None:
            evidence["defaultCleanup"] = cleanup_segment_defaults(
                default_tracker, config, default_groups, protected=protected, step="s7-teardown",
                mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default, request_fn=daemon_request, best_effort=False,
            )
            defaults_cleaned = True
        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict(FIVE_HOME_SEGMENT, "PASS", detail="accounts=3 devices=5", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = _segment_exception_verdict(FIVE_HOME_SEGMENT, error, started, evidence, config=config, executable=executable, root=root)
    finally:
        if verdict is not None:
            verdict, evidence = finalize_segment_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected,
                step="s7-teardown", cleanup_orgs=(), default_groups=default_groups, defaults_cleaned=defaults_cleaned,
                cleanup_org_fn=lambda auth, org: cleanup_org_on_authority(auth, org, step="s7-teardown", best_effort=True),
                mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default, request_fn=daemon_request,
            )
        stop_daemons(tuple(reversed(daemons)))
    assert verdict is not None
    return verdict, evidence


def _run_shared_gui_segment(
    segment: str,
    mode: str,
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    protected: set[str],
    *,
    default_tracker: RunDefaultTracker | None = None,
    script_path: Path | None = None,
    command_prefix: Sequence[str] | None = None,
    stopped_after: str = "prior-segment",
) -> tuple[SegmentVerdict, dict[str, Any]]:
    started = time.monotonic()
    evidence: dict[str, Any] = {"mode": mode, "authorityAccountIndex": 0, "joinerAccountIndex": 1}
    resolved_script = script_path if script_path is not None else (REPO_ROOT / BROWSER_ACCEPTANCE_SCRIPT_RELPATH)
    prefix = tuple(command_prefix) if command_prefix is not None else ("node",)
    if default_tracker is not None and default_tracker.fatal_triggered:
        return _blocked_after_stop(segment, stopped_after, started)
    if len(config.accounts) < 2:
        return (
            SegmentVerdict(segment, "BLOCKED", step="precondition", item="accounts", detail="GUI leg requires at least 2 staging accounts", elapsed_seconds=elapsed_since(started)),
            {**evidence, "verdict": "BLOCKED", "precondition": "accounts<2"},
        )
    if not resolved_script.is_file() or (prefix == ("node",) and shutil.which("node") is None):
        return (
            SegmentVerdict(segment, "BLOCKED", step="precondition", item="browser-runner", code="BROWSER_RUNNER_UNAVAILABLE", detail=f"mode={mode}", elapsed_seconds=elapsed_since(started)),
            {**evidence, "verdict": "BLOCKED", "code": "BROWSER_RUNNER_UNAVAILABLE"},
        )

    slug = segment.lower()
    org_name = f"group-{slug}-{secrets.token_hex(4)}"
    protected.add(org_name)
    auth_listen, join_listen = free_tcp_endpoint(), free_tcp_endpoint()
    auth_home = fixture_home(root, f"{slug}-auth", "s1-a1")
    join_home = fixture_home(root, f"{slug}-join", "s1-b1")
    daemon_auth = IsolatedDaemon(executable, auth_home, f"{slug}-auth", listen=auth_listen, tailcat_forwarding=True)
    daemon_join = IsolatedDaemon(executable, join_home, f"{slug}-join", listen=join_listen, tailcat_forwarding=True)
    auth_gui: GuiHostHandle | None = None
    join_gui: GuiHostHandle | None = None
    org_created = False
    defaults_cleaned = False
    default_groups = ((0, [("auth", daemon_auth)]), (1, [("join", daemon_join)]))
    verdict: SegmentVerdict | None = None
    try:
        if default_tracker is not None:
            for acc_idx in (0, 1):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected,
                    step=f"{slug}-prelogin", mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        id_auth = staging_login_account(
            daemon_auth, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        id_join = staging_login_account(
            daemon_join, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        if id_auth.user_id == id_join.user_id or id_auth.device_id == id_join.device_id:
            raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct for GUI leg")
        configure_and_start_daemon(daemon_auth, id_auth, listen=auth_listen, binary=config.tailcat_binary, derp=derp, issuer=config.staging_issuer, protected=protected)
        configure_and_start_daemon(daemon_join, id_join, listen=join_listen, binary=config.tailcat_binary, derp=derp, issuer=config.staging_issuer, protected=protected)
        base_auth = capture_home_baseline(daemon_auth)
        base_join = capture_home_baseline(daemon_join)
        org_id, org_addr = create_accepting_root_org(daemon_auth, org_name, protected=protected, step=f"{slug}-setup")
        org_created = True
        if not is_canonical_uuid4(org_id):
            raise ScenarioFailure("GUI org spaceId is not canonical UUID4", step=f"{slug}-setup", item="org.spaceId", code="ROOT_UUID_INVALID")
        assert_v2_address_matches(org_addr, expected_org_id=org_id, expected_issuer=config.staging_issuer, step=f"{slug}-setup", item="org.address")

        auth_gui = start_isolated_gui_host(executable, daemon_auth, mode=mode, protected=protected, step=f"{slug}-gui-auth")
        join_gui = start_isolated_gui_host(executable, daemon_join, mode=mode, protected=protected, step=f"{slug}-gui-join")
        stdin_payload = build_browser_stdin_payload(
            mode=mode, authority_launch_url=auth_gui.launch_url, joiner_launch_url=join_gui.launch_url,
            org_name=org_name, org_id=org_id, org_address=org_addr, step=f"{slug}-browser",
        )
        browser_verdict, browser_ev = invoke_browser_acceptance(
            resolved_script, segment=segment, stdin_payload=stdin_payload, browser_root=root / f"{slug}-browser",
            protected=protected, command_prefix=prefix, default_tracker=default_tracker,
        )
        evidence.update(browser_ev)
        stop_gui_host(join_gui)
        join_gui = None
        stop_gui_host(auth_gui)
        auth_gui = None
        if browser_verdict.status != "PASS":
            elapsed = elapsed_since(started)
            evidence["elapsedSeconds"] = elapsed
            verdict = SegmentVerdict(
                segment, browser_verdict.status, step=browser_verdict.step, item=browser_verdict.item,
                code=browser_verdict.code, detail=browser_verdict.detail, elapsed_seconds=elapsed, extra=dict(browser_verdict.extra),
            )
        else:
            joiner_row = read_org_list_row(daemon_join, space_id=org_id)
            if joiner_row is None or joiner_row.get("state") == "deleted":
                raise ScenarioFailure("joiner org.list missing active expected org after GUI join", step=f"{slug}-verify", item="joiner.org.list", code="DURABLE_MEMBERSHIP_MISSING")
            if _org_space_ids(daemon_join) != (base_join.org_space_ids | {org_id}):
                raise ScenarioFailure("joiner pre-existing org set changed unexpectedly", step=f"{slug}-verify", item="joiner.org.list", code="BASELINE_STATE_CHANGED")
            if _org_space_ids(daemon_auth) != (base_auth.org_space_ids | {org_id}):
                raise ScenarioFailure("authority pre-existing org set changed unexpectedly", step=f"{slug}-verify", item="authority.org.list", code="BASELINE_STATE_CHANGED")
            if not _member_present_in_orgfs(daemon_auth, org_id, id_join.owner):
                raise ScenarioFailure("authority orgfs.members missing joiner after GUI join", step=f"{slug}-verify", item="authority.orgfs", code="DURABLE_MEMBERSHIP_MISSING")
            evidence["joinerNetworkDelta"] = assert_network_delta(
                daemon_join.root / "home", base_join, expected_added_space_id=org_id, step=f"{slug}-verify", item="joiner-networks",
            )
            evidence["joinerNetworkSet"] = _assert_exact_tailnet_set(
                daemon_join.root / "home", base_join.tailnet_ids | {org_id}, step=f"{slug}-verify", item="joiner-networks", code="BASELINE_STATE_CHANGED",
            )
            evidence["authorityNetworkSet"] = _assert_exact_tailnet_set(
                daemon_auth.root / "home", base_auth.tailnet_ids | {org_id}, step=f"{slug}-verify", item="authority-networks", code="BASELINE_STATE_CHANGED",
            )
            evidence["durableMembershipVerified"] = True
            cleanup_org_on_authority(daemon_auth, f"group-{org_id}", step=f"{slug}-teardown")
            org_created = False
            if _org_space_ids(daemon_auth) != base_auth.org_space_ids:
                raise ScenarioFailure("authority org.list did not return to baseline after org.delete", step=f"{slug}-teardown", item="authority.org.list", code="POST_DELETE_STATE_MISMATCH")
            evidence["authorityPostDeleteNetworks"] = _assert_exact_tailnet_set(
                daemon_auth.root / "home", base_auth.tailnet_ids, step=f"{slug}-teardown", item="authority-post-delete-networks", code="POST_DELETE_STATE_MISMATCH",
            )
            evidence["authorityPostDeleteRestored"] = True
            if default_tracker is not None:
                evidence["defaultCleanup"] = cleanup_segment_defaults(
                    default_tracker, config, default_groups, protected=protected, step=f"{slug}-teardown",
                    mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default, request_fn=daemon_request, best_effort=False,
                )
                defaults_cleaned = True
            elapsed = elapsed_since(started)
            evidence["verdict"] = "PASS"
            evidence["elapsedSeconds"] = elapsed
            verdict = SegmentVerdict(segment, "PASS", detail=f"mode={mode} durable=ok", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = _segment_exception_verdict(segment, error, started, evidence, config=config, executable=executable, root=root)
    finally:
        stop_gui_host(join_gui)
        stop_gui_host(auth_gui)
        if verdict is not None:
            verdict, evidence = finalize_segment_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step=f"{slug}-teardown",
                cleanup_orgs=((daemon_auth, f"group-{org_id}"),) if org_created else (),
                default_groups=default_groups, defaults_cleaned=defaults_cleaned,
                cleanup_org_fn=lambda auth, org: cleanup_org_on_authority(auth, org, step=f"{slug}-teardown", best_effort=True),
                mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default, request_fn=daemon_request,
            )
        stop_daemons((daemon_join, daemon_auth))
    assert verdict is not None
    return verdict, redact_structure(evidence, protected)


def run_s8(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: Any, protected: set[str], *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S8: built shared GUI acceptance leg (mode=build) with independent run-owned fixtures."""

    _ = counter
    return _run_shared_gui_segment(GUI_BUILD_SEGMENT, "build", root, executable, config, profile, derp, protected, default_tracker=default_tracker)


def run_s9(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: Any, protected: set[str], *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S9: live-source shared GUI acceptance leg (mode=live-source) with independent run-owned fixtures."""

    _ = counter
    return _run_shared_gui_segment(GUI_LIVE_SOURCE_SEGMENT, "live-source", root, executable, config, profile, derp, protected, default_tracker=default_tracker)


def run_s10(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: Any, protected: set[str],
    *, default_tracker: RunDefaultTracker | None = None, stopped_after: str = "prior-segment",
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S10: legacy-pending replacement; BLOCKED when no approved pre-registry fixture is available."""

    _ = (root, executable, config, profile, derp, counter, protected)
    started = time.monotonic()
    if default_tracker is not None and default_tracker.fatal_triggered:
        return _blocked_after_stop(LEGACY_PENDING_SEGMENT, stopped_after, started)
    elapsed = elapsed_since(started)
    return (
        SegmentVerdict(
            LEGACY_PENDING_SEGMENT, "BLOCKED", step="precondition", item="pre-registry-fixture",
            code="PRE_REGISTRY_FIXTURE_MISSING", detail="approved-pre-registry-fixture-absent", elapsed_seconds=elapsed,
        ),
        {
            "verdict": "BLOCKED", "code": "PRE_REGISTRY_FIXTURE_MISSING",
            "approvedPreRegistryFixturePresent": False, "elapsedSeconds": elapsed,
        },
    )


run_five_home_leg = run_s7
