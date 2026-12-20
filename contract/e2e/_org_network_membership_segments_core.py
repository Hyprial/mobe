# Decision record (F2 core staging segments S1, S4, S5, 2026-12-14):
# - Implements S1 (two-device same-UID root + inherited-child join for owner U1
#   and non-owner U2 with per-home baseline network sets, seat preservation,
#   exact network deltas, and hard FAIL on MEMBER_CONFLICT), S4 (UUID group
#   locator with strict mobe-org:v2 validation, BetterAuth locator match, join
#   probes, and synthetic mobe-org:v1 boundary refusal), and S5 (S5a removal
#   before redemption via stopped-authority REQUEST_PENDING hold, S5b
#   concurrent child and root org.remove vs org.request with bounded retry on
#   MEMBERSHIP_SIDECAR_TIMEOUT).
# - Every daemon_request call uses a literal declared method name and a dict
#   literal with declared schema keys only.
# - Runner-owned teardown closes backends, disables request policy, deletes
#   child before root orgs, and stops all daemons on every exit path.
"""Core F2 staging acceptance segments S1, S4, and S5 for E2E-034."""

from __future__ import annotations

import secrets
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mobe.core.app.configuration.network_profile import NetworkProfile
from mobe.kernel import RequestPortError

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    PreconditionConfig,
    PrerequisiteUnavailable,
    ScenarioFailure,
    SegmentVerdict,
    assert_joined_membership_control,
    classify_s1_join_error,
    extract_peer_derived_keys,
    inspect_local_membership_state,
    read_authority_member_state,
    staging_login_account,
    unexpected_error_code,
)
from _org_network_membership_control import assert_pair_slot_control  # noqa: E402
from _org_network_membership_device_start import configure_and_start_daemon  # noqa: E402
from _org_network_membership_fixtures import fixture_home  # noqa: E402
from _org_network_membership_login_reason import sanitize_upper_code  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    PROBE_WINDOW_SECONDS,
    ProbeCounter,
    ScenarioTimeout,
    assert_post_restart_detached,
    cleanup_org_on_authority,
    create_accepting_root_org,
    daemon_request,
    elapsed_since,
    expose_and_connect_echo,
    join_via_org_request,
    probe_neighbors_reachable,
    probe_neighbors_unreachable,
    stop_daemons,
)
from _org_network_membership_registry import (  # noqa: E402
    RunDefaultTracker,
    cleanup_segment_defaults,
    finalize_segment_teardown,
    mint_mobe_access_token,
    registry_get_default,
    registry_get_join_address,
    scenario_registry_token,
    wait_for_s1_default_pair,
)
from _org_network_membership_topology import (  # noqa: E402
    assert_network_delta,
    assert_network_set_unchanged,
    assert_s5a_issuance_withdrawn,
    assert_s5a_negative_used_approved_reply,
    assert_seat_preserved,
    assert_target_group_absent,
    assert_v2_address_matches,
    build_synthetic_v1_address,
    capture_home_baseline,
    create_accepting_child_org,
    is_canonical_uuid4,
    read_b2_pending_request_id,
    read_org_seat_snapshot,
    remove_preview_and_confirm,
    wait_s5a_committed_issuance_and_reply,
)
from _org_network_membership_unexpected import (  # noqa: E402
    build_segment_exception_verdict,
)
from _service_grant_fixture import EchoBackend  # noqa: E402
from _service_grant_runtime import checked_result  # noqa: E402

S5_ISSUANCE_OBSERVE_WINDOW_SECONDS = 30.0


def segment_exception_verdict(
    segment: str,
    error: BaseException,
    started: float,
    evidence: dict[str, Any],
    *,
    config: PreconditionConfig,
    executable: Path,
    root: Path,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return build_segment_exception_verdict(
        segment, error, started, evidence, config=config, executable=executable, root=root,
        elapsed_fn=elapsed_since, prereq_cls=PrerequisiteUnavailable,
        failure_cls=ScenarioFailure, verdict_cls=SegmentVerdict, unexpected_code_fn=unexpected_error_code,
    )


def _member_present_in_orgfs(daemon: IsolatedDaemon, space_id: str, owner: str) -> bool:
    resp = daemon_request(daemon, "orgfs.members", {"spaceId": space_id})
    members = resp.get("members") if isinstance(resp, Mapping) else None
    if not isinstance(members, list):
        return False
    accepted = {owner, f"user:{owner}"}
    return any(isinstance(row, Mapping) and row.get("user") in accepted for row in members)


def _cleanup_segment_defaults(
    tracker: RunDefaultTracker | None,
    config: PreconditionConfig,
    account_groups: tuple[tuple[int, list[tuple[str, IsolatedDaemon]]], ...],
    *,
    protected: set[str],
    step: str,
    best_effort: bool = False,
) -> dict[str, Any]:
    return cleanup_segment_defaults(
        tracker, config, account_groups, protected=protected, step=step,
        mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
        request_fn=daemon_request, best_effort=best_effort,
    )


def _login_and_start(
    daemon: IsolatedDaemon,
    listen: str,
    account: Any,
    *,
    profile: NetworkProfile,
    config: PreconditionConfig,
    derp: dict[str, Any],
    protected: set[str],
) -> Any:
    ident = staging_login_account(
        daemon, profile, config.tailcat_binary, account,
        checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
    )
    configure_and_start_daemon(
        daemon, ident, listen=listen, binary=config.tailcat_binary,
        derp=derp, issuer=config.staging_issuer, protected=protected,
    )
    return ident


def _finalize_core_teardown(
    verdict: SegmentVerdict,
    evidence: dict[str, Any],
    *,
    tracker: RunDefaultTracker | None,
    config: PreconditionConfig,
    protected: set[str],
    step: str,
    cleanup_orgs: tuple[tuple[IsolatedDaemon, str], ...],
    default_groups: tuple[tuple[int, list[tuple[str, IsolatedDaemon]]], ...],
    defaults_cleaned: bool,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return finalize_segment_teardown(
        verdict, evidence, tracker=tracker, config=config, protected=protected, step=step,
        cleanup_orgs=cleanup_orgs, default_groups=default_groups, defaults_cleaned=defaults_cleaned,
        cleanup_org_fn=lambda auth, org: cleanup_org_on_authority(auth, org, step=step, best_effort=True),
        mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default, request_fn=daemon_request,
    )


def run_s1(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    *,
    default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S1: two-device same-UID join into root and inherited child for owner U1 and non-owner U2."""

    started = time.monotonic()
    evidence: dict[str, Any] = {"ownerAccountIndex": 0, "memberAccountIndex": 1}
    root_org = f"group-s1-{secrets.token_hex(4)}"
    child_org = f"group-s1c-{secrets.token_hex(4)}"
    a1_listen, a2_listen = free_tcp_endpoint(), free_tcp_endpoint()
    b1_listen, b2_listen = free_tcp_endpoint(), free_tcp_endpoint()
    daemon_a1 = IsolatedDaemon(executable, root / "s1-a1", "s1-a1", listen=a1_listen, tailcat_forwarding=True)
    daemon_a2 = IsolatedDaemon(executable, root / "s1-a2", "s1-a2", listen=a2_listen, tailcat_forwarding=True)
    daemon_b1 = IsolatedDaemon(executable, root / "s1-b1", "s1-b1", listen=b1_listen, tailcat_forwarding=True)
    daemon_b2 = IsolatedDaemon(executable, root / "s1-b2", "s1-b2", listen=b2_listen, tailcat_forwarding=True)
    backends: list[EchoBackend] = []
    root_created = False
    child_created = False
    defaults_cleaned = False
    verdict: SegmentVerdict | None = None
    try:
        if default_tracker is not None:
            for acc_idx in (0, 1):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected, step="step1-prelogin",
                    mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        id_a1 = _login_and_start(daemon_a1, a1_listen, config.accounts[0], profile=profile, config=config, derp=derp, protected=protected)
        id_a2 = _login_and_start(daemon_a2, a2_listen, config.accounts[0], profile=profile, config=config, derp=derp, protected=protected)
        id_b1 = _login_and_start(daemon_b1, b1_listen, config.accounts[1], profile=profile, config=config, derp=derp, protected=protected)
        id_b2 = _login_and_start(daemon_b2, b2_listen, config.accounts[1], profile=profile, config=config, derp=derp, protected=protected)
        evidence["ownerUidEqual"] = id_a1.user_id == id_a2.user_id
        evidence["ownerDeviceIdDiffers"] = id_a1.device_id != id_a2.device_id
        evidence["memberUidEqual"] = id_b1.user_id == id_b2.user_id
        evidence["memberDeviceIdDiffers"] = id_b1.device_id != id_b2.device_id
        evidence["uidsDistinctFromU1"] = id_a1.user_id != id_b1.user_id
        if not (
            evidence["ownerUidEqual"]
            and evidence["ownerDeviceIdDiffers"]
            and evidence["memberUidEqual"]
            and evidence["memberDeviceIdDiffers"]
            and evidence["uidsDistinctFromU1"]
        ):
            raise ScenarioFailure(
                "S1 identity invariants failed",
                step="step1-identity",
                item="identities",
                code="IDENTITY_INVARIANT_FAILED",
            )

        if default_tracker is not None:
            wait_for_s1_default_pair(default_tracker, config.staging_issuer, config.accounts[0], id_a1.user_id, (daemon_a1, daemon_a2), protected=protected)
            wait_for_s1_default_pair(default_tracker, config.staging_issuer, config.accounts[1], id_b1.user_id, (daemon_b1, daemon_b2), protected=protected)

        base_a1 = capture_home_baseline(daemon_a1)
        base_a2 = capture_home_baseline(daemon_a2)
        base_b1 = capture_home_baseline(daemon_b1)
        base_b2 = capture_home_baseline(daemon_b2)
        evidence["preJoinStateA1"] = assert_target_group_absent(
            daemon_a1, base_a1, target_org_name=root_org,
            target_peer_device_ids=(id_b1.device_id, id_b2.device_id),
            step="step1-prejoin", item="device-a1",
        )
        evidence["preJoinStateA2"] = assert_target_group_absent(
            daemon_a2, base_a2, target_org_name=root_org,
            target_peer_device_ids=(id_b1.device_id, id_b2.device_id),
            step="step1-prejoin", item="device-a2",
        )
        evidence["preJoinStateB1"] = assert_target_group_absent(
            daemon_b1, base_b1, target_org_name=root_org,
            target_peer_device_ids=(id_a1.device_id, id_a2.device_id),
            step="step1-prejoin", item="device-b1",
        )
        evidence["preJoinStateB2"] = assert_target_group_absent(
            daemon_b2, base_b2, target_org_name=root_org,
            target_peer_device_ids=(id_a1.device_id, id_a2.device_id),
            step="step1-prejoin", item="device-b2",
        )
        evidence["preJoinProbeA1B1"] = probe_neighbors_unreachable(
            daemon_a1, daemon_b1, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-a1-to-b1",
        )
        evidence["preJoinProbeB1A1"] = probe_neighbors_unreachable(
            daemon_b1, daemon_a1, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-b1-to-a1",
        )
        if base_a1.tailnet_ids.isdisjoint(base_a2.tailnet_ids):
            evidence["preJoinProbeA1A2"] = probe_neighbors_unreachable(
                daemon_a1, daemon_a2, counter, window_seconds=PROBE_WINDOW_SECONDS,
                step="step1-prejoin", item="probe-a1-to-a2",
            )
            evidence["preJoinProbeA2A1"] = probe_neighbors_unreachable(
                daemon_a2, daemon_a1, counter, window_seconds=PROBE_WINDOW_SECONDS,
                step="step1-prejoin", item="probe-a2-to-a1",
            )
        else:
            evidence["sameUidPreJoinSharedBaseline"] = True

        root_space_id, root_addr = create_accepting_root_org(
            daemon_a1, root_org, protected=protected, step="step2-owner-root",
        )
        root_org = f"group-{root_space_id}"
        root_created = True
        if not is_canonical_uuid4(root_space_id):
            raise ScenarioFailure(
                "root org spaceId is not canonical UUID4",
                step="step2-owner-root",
                item="root.spaceId",
                code="ROOT_UUID_INVALID",
            )
        assert_v2_address_matches(
            root_addr,
            expected_org_id=root_space_id,
            expected_issuer=config.staging_issuer,
            step="step2-owner-root",
            item="root.org.address",
        )
        u1_root_before = read_org_seat_snapshot(
            daemon_a1, root_org, root_space_id, id_a1.owner,
            step="step2-owner-root", item="u1-root-before",
        )

        joined_a2, _, err_a2 = join_via_org_request(daemon_a2, root_addr)
        if not joined_a2:
            classified = classify_s1_join_error(err_a2 or "UNCLASSIFIED")
            evidence["joinCode"] = classified.code
            raise ScenarioFailure(
                "S1 same-account join rejected",
                step=classified.step,
                item=classified.item,
                code=classified.code,
                detail=classified.detail,
            )

        evidence["ownerRootNetworkDelta"] = assert_network_delta(
            daemon_a2.root / "home", base_a2, expected_added_space_id=root_space_id,
            step="step2-owner-root", item="a2-root-network",
        )
        evidence["ownerRootProbeA1A2"] = probe_neighbors_reachable(
            daemon_a1, daemon_a2, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step2-owner-root", item="neighbors-a1-to-a2",
        )
        evidence["ownerRootProbeA2A1"] = probe_neighbors_reachable(
            daemon_a2, daemon_a1, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step2-owner-root", item="neighbors-a2-to-a1",
        )
        be_a1, _, _ = expose_and_connect_echo(
            root, daemon_a1, daemon_a2, id_a2, root_org, "s1-a1-to-a2", step="step2-owner-root",
        )
        backends.append(be_a1)
        be_a2, _, _ = expose_and_connect_echo(
            root, daemon_a2, daemon_a1, id_a1, root_org, "s1-a2-to-a1", step="step2-owner-root",
        )
        backends.append(be_a2)
        a2_keys_on_a1 = extract_peer_derived_keys(daemon_a1.root / "home", root_space_id, id_a2.device_id)
        a1_keys_on_a2 = extract_peer_derived_keys(daemon_a2.root / "home", root_space_id, id_a1.device_id)
        ps_a1 = daemon_a1.ps()
        ps_a2 = daemon_a2.ps()
        evidence["probeControlA1"] = assert_joined_membership_control(
            daemon_a1.root / "home", ps_a1, space_id=root_space_id,
            registered_peer_device_id=id_a2.device_id,
            registered_peer_derived_keys=a2_keys_on_a1,
            baseline_tailnet_ids=base_a1.tailnet_ids,
        )
        evidence["probeControlA2"] = assert_joined_membership_control(
            daemon_a2.root / "home", ps_a2, space_id=root_space_id,
            registered_peer_device_id=id_a1.device_id,
            registered_peer_derived_keys=a1_keys_on_a2,
            baseline_tailnet_ids=base_a2.tailnet_ids,
        )
        evidence["probeControlPairA1A2"] = assert_pair_slot_control(
            ps_a1, id_a1.device_id, ps_a2, id_a2.device_id,
        )
        u1_root_after = read_org_seat_snapshot(
            daemon_a1, root_org, root_space_id, id_a1.owner,
            step="step2-owner-root", item="u1-root-after",
        )
        evidence["ownerRootSeatPreserved"] = assert_seat_preserved(
            u1_root_before, u1_root_after, min_devices=2,
            step="step2-owner-root", item="u1-root-seat",
        )

        child_space_id, child_addr, child_topo = create_accepting_child_org(
            daemon_a1, child_org, root_org, root_space_id,
            expected_issuer=config.staging_issuer, protected=protected, step="step3-owner-child",
        )
        child_org = f"group-{child_space_id}"
        child_created = True
        evidence["ownerChildTopology"] = child_topo
        u1_child_before = read_org_seat_snapshot(
            daemon_a1, child_org, child_space_id, id_a1.owner,
            step="step3-owner-child", item="u1-child-before",
        )
        joined_a2_child, _, err_a2_child = join_via_org_request(daemon_a2, child_addr)
        if not joined_a2_child:
            raise ScenarioFailure(
                "A2 child org join failed",
                step="step3-owner-child",
                item="child.org.request",
                code=err_a2_child or "CHILD_JOIN_FAILED",
            )
        evidence["ownerChildNetworkSet"] = assert_network_set_unchanged(
            daemon_a2.root / "home", base_a2.tailnet_ids | {root_space_id},
            step="step3-owner-child", item="a2-child-networks",
        )
        u1_child_after = read_org_seat_snapshot(
            daemon_a1, child_org, child_space_id, id_a1.owner,
            step="step3-owner-child", item="u1-child-after",
        )
        evidence["ownerChildSeatPreserved"] = assert_seat_preserved(
            u1_child_before, u1_child_after, min_devices=2,
            step="step3-owner-child", item="u1-child-seat",
        )
        if not _member_present_in_orgfs(daemon_a2, child_space_id, id_a1.owner):
            raise ScenarioFailure(
                "A2 could not read replicated child directory membership",
                step="step3-owner-child",
                item="a2-child-orgfs",
                code="CHILD_REPLICA_UNREADABLE",
            )

        joined_b1, _, err_b1 = join_via_org_request(daemon_b1, root_addr)
        if not joined_b1:
            raise ScenarioFailure(
                "B1 root join failed", step="step4-non-owner", item="b1.root", code=err_b1 or "JOIN_FAILED",
            )
        joined_b1_child, _, err_b1_child = join_via_org_request(daemon_b1, child_addr)
        if not joined_b1_child:
            raise ScenarioFailure(
                "B1 child join failed", step="step4-non-owner", item="b1.child", code=err_b1_child or "JOIN_FAILED",
            )
        u2_root_before = read_org_seat_snapshot(
            daemon_a1, root_org, root_space_id, id_b1.owner,
            step="step4-non-owner", item="u2-root-before",
        )
        u2_child_before = read_org_seat_snapshot(
            daemon_a1, child_org, child_space_id, id_b1.owner,
            step="step4-non-owner", item="u2-child-before",
        )

        joined_b2, _, err_b2 = join_via_org_request(daemon_b2, root_addr)
        if not joined_b2:
            raise ScenarioFailure(
                "B2 root same-UID join failed",
                step="step4-non-owner",
                item="b2.root",
                code=err_b2 or "JOIN_FAILED",
            )
        evidence["nonOwnerRootNetworkDelta"] = assert_network_delta(
            daemon_b2.root / "home", base_b2, expected_added_space_id=root_space_id,
            step="step4-non-owner", item="b2-root-network",
        )
        joined_b2_child, _, err_b2_child = join_via_org_request(daemon_b2, child_addr)
        if not joined_b2_child:
            raise ScenarioFailure(
                "B2 child same-UID join failed",
                step="step4-non-owner",
                item="b2.child",
                code=err_b2_child or "JOIN_FAILED",
            )
        evidence["nonOwnerChildNetworkSet"] = assert_network_set_unchanged(
            daemon_b2.root / "home", base_b2.tailnet_ids | {root_space_id},
            step="step4-non-owner", item="b2-child-networks",
        )
        u2_root_after = read_org_seat_snapshot(
            daemon_a1, root_org, root_space_id, id_b1.owner,
            step="step4-non-owner", item="u2-root-after",
        )
        u2_child_after = read_org_seat_snapshot(
            daemon_a1, child_org, child_space_id, id_b1.owner,
            step="step4-non-owner", item="u2-child-after",
        )
        evidence["nonOwnerRootSeatPreserved"] = assert_seat_preserved(
            u2_root_before, u2_root_after, min_devices=2,
            step="step4-non-owner", item="u2-root-seat",
        )
        evidence["nonOwnerChildSeatPreserved"] = assert_seat_preserved(
            u2_child_before, u2_child_after, min_devices=2,
            step="step4-non-owner", item="u2-child-seat",
        )
        for label, d_left, d_right in (
            ("A1->B2", daemon_a1, daemon_b2),
            ("B2->A1", daemon_b2, daemon_a1),
            ("B1->B2", daemon_b1, daemon_b2),
            ("B2->B1", daemon_b2, daemon_b1),
        ):
            evidence[f"probe_{label}"] = probe_neighbors_reachable(
                d_left, d_right, counter, timeout=PROBE_WINDOW_SECONDS,
                step="step4-non-owner", item=f"probe-{label}",
            )

        if child_created:
            cleanup_org_on_authority(daemon_a1, child_org)
            child_created = False
        if root_created:
            cleanup_org_on_authority(daemon_a1, root_org)
            root_created = False
        if default_tracker is not None:
            evidence["defaultCleanup"] = _cleanup_segment_defaults(
                default_tracker, config,
                ((0, [("a1", daemon_a1), ("a2", daemon_a2)]), (1, [("b1", daemon_b1), ("b2", daemon_b2)])),
                protected=protected, step="step5-teardown",
            )
            defaults_cleaned = True
        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict("S1", "PASS", detail="root-and-child-same-uid=ok", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = segment_exception_verdict(
            "S1", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        for backend in backends:
            try:
                backend.close()
            except Exception:
                pass
        if verdict is not None:
            orgs_to_clean = tuple(
                pair for flag, pair in ((child_created, (daemon_a1, child_org)), (root_created, (daemon_a1, root_org))) if flag
            )
            verdict, evidence = _finalize_core_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step="step5-teardown",
                cleanup_orgs=orgs_to_clean,
                default_groups=((0, [("a1", daemon_a1), ("a2", daemon_a2)]), (1, [("b1", daemon_b1), ("b2", daemon_b2)])),
                defaults_cleaned=defaults_cleaned,
            )
        stop_daemons((daemon_b2, daemon_b1, daemon_a2, daemon_a1))
    assert verdict is not None
    return verdict, evidence


def run_s4(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    *,
    default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S4: UUID group locator validation, ordinary v2 join, and mobe-org:v1 boundary refusal."""

    started = time.monotonic()
    evidence: dict[str, Any] = {"authorityAccountIndex": 0, "joinerAccountIndex": 2}
    org_name = f"group-s4-{secrets.token_hex(4)}"
    a1_listen, c1_listen = free_tcp_endpoint(), free_tcp_endpoint()
    daemon_a1 = IsolatedDaemon(executable, fixture_home(root, "s4-a1", "s1-a1"), "s4-a1", listen=a1_listen, tailcat_forwarding=True)
    daemon_c1 = IsolatedDaemon(executable, fixture_home(root, "s4-c1", "fixture-c1"), "s4-c1", listen=c1_listen, tailcat_forwarding=True)
    backends: list[EchoBackend] = []
    org_created = False
    defaults_cleaned = False
    verdict: SegmentVerdict | None = None
    try:
        if default_tracker is not None:
            for acc_idx in (0, 2):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected, step="step1-prelogin",
                    mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        id_a1 = staging_login_account(
            daemon_a1, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        id_c1 = staging_login_account(
            daemon_c1, profile, config.tailcat_binary, config.accounts[2],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        if id_a1.user_id == id_c1.user_id:
            raise PrerequisiteUnavailable("accounts[0] and accounts[2] are not distinct")
        configure_and_start_daemon(
            daemon_a1, id_a1, listen=a1_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        configure_and_start_daemon(
            daemon_c1, id_c1, listen=c1_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        space_id, address = create_accepting_root_org(
            daemon_a1, org_name, protected=protected, step="step1-publish",
        )
        org_name = f"group-{space_id}"
        org_created = True
        decoded = assert_v2_address_matches(
            address,
            expected_org_id=space_id,
            expected_issuer=config.staging_issuer,
            step="step1-publish",
            item="org.address",
        )
        evidence["v2AddressMatchesSpaceId"] = True

        u1_token = scenario_registry_token(default_tracker, config, 0, protected=protected, mint_fn=mint_mobe_access_token)
        loc_status, loc_body = registry_get_join_address(config.staging_issuer, u1_token, space_id)
        if loc_status != 200 or loc_body.get("joinAddress") != address:
            raise ScenarioFailure(
                "BetterAuth group locator did not match published mobe-org:v2 address",
                step="step1-publish",
                item="registry.join-address",
                code="REGISTRY_LOCATOR_MISMATCH",
            )
        evidence["registryLocatorMatchesAddress"] = True

        joined, join_result, err_code = join_via_org_request(daemon_c1, address)
        if not joined or not isinstance(join_result, Mapping):
            raise ScenarioFailure(
                "C1 join with v2 locator failed",
                step="step2-join",
                item="org.request",
                code=err_code or "JOIN_FAILED",
            )
        if join_result.get("spaceId") != decoded.org_id:
            raise ScenarioFailure(
                "invited spaceId did not match v2 address UUID",
                step="step2-join",
                item="spaceId",
                code="INVITED_UUID_MISMATCH",
            )
        evidence["invitedSpaceMatchesAddressUuid"] = True

        evidence["postJoinNeighborsAC"] = probe_neighbors_reachable(
            daemon_a1, daemon_c1, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step2-join", item="neighbors-a1-to-c1",
        )
        evidence["postJoinNeighborsCA"] = probe_neighbors_reachable(
            daemon_c1, daemon_a1, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step2-join", item="neighbors-c1-to-a1",
        )
        be_a, _, _ = expose_and_connect_echo(
            root, daemon_a1, daemon_c1, id_c1, org_name, "s4-a1-to-c1", step="step2-join",
        )
        backends.append(be_a)
        be_c, _, _ = expose_and_connect_echo(
            root, daemon_c1, daemon_a1, id_a1, org_name, "s4-c1-to-a1", step="step2-join",
        )
        backends.append(be_c)
        evidence["postJoinTcpBidirectional"] = True

        v1_token = build_synthetic_v1_address(
            org_name,
            config.staging_issuer,
            decoded.mailbox_id,
            decoded.authority_server_public,
        )
        protected.add(v1_token)
        try:
            daemon_request(daemon_c1, "org.request", {"address": v1_token}, timeout=15.0)
        except RequestPortError as error:
            evidence["v1Rejected"] = True
            evidence["v1RejectionCode"] = sanitize_upper_code(error.code)
        else:
            raise ScenarioFailure(
                "synthetic mobe-org:v1 token was not rejected at version boundary",
                step="step3-v1-control",
                item="org.request.v1",
                code="V1_ADDRESS_ACCEPTED",
            )

        if org_created:
            cleanup_org_on_authority(daemon_a1, org_name)
            org_created = False
        if default_tracker is not None:
            evidence["defaultCleanup"] = _cleanup_segment_defaults(
                default_tracker, config,
                ((0, [("a1", daemon_a1)]), (2, [("c1", daemon_c1)])),
                protected=protected, step="step4-teardown",
            )
            defaults_cleaned = True
        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict("S4", "PASS", detail="v2-locator=ok v1-rejected=true", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = segment_exception_verdict(
            "S4", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        for backend in backends:
            try:
                backend.close()
            except Exception:
                pass
        if verdict is not None:
            verdict, evidence = _finalize_core_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step="step4-teardown",
                cleanup_orgs=((daemon_a1, org_name),) if org_created else (),
                default_groups=((0, [("a1", daemon_a1)]), (2, [("c1", daemon_c1)])),
                defaults_cleaned=defaults_cleaned,
            )
        stop_daemons((daemon_c1, daemon_a1))
    assert verdict is not None
    return verdict, evidence


def run_s5(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    *,
    default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S5: removal before redemption (S5a) and concurrent child/root removal during redemption (S5b)."""

    started = time.monotonic()
    evidence: dict[str, Any] = {"authorityAccountIndex": 0, "memberAccountIndex": 1}
    root_org = f"group-s5-{secrets.token_hex(4)}"
    child_org = f"group-s5c-{secrets.token_hex(4)}"
    a1_listen, b1_listen, b2_listen = free_tcp_endpoint(), free_tcp_endpoint(), free_tcp_endpoint()
    daemon_a1 = IsolatedDaemon(executable, fixture_home(root, "s5-a1", "s1-a1"), "s5-a1", listen=a1_listen, tailcat_forwarding=True)
    daemon_b1 = IsolatedDaemon(executable, fixture_home(root, "s5-b1", "s1-b1"), "s5-b1", listen=b1_listen, tailcat_forwarding=True)
    daemon_b2 = IsolatedDaemon(executable, fixture_home(root, "s5-b2", "s1-b2"), "s5-b2", listen=b2_listen, tailcat_forwarding=True)
    root_created = False
    child_created = False
    defaults_cleaned = False
    verdict: SegmentVerdict | None = None
    try:
        if default_tracker is not None:
            for acc_idx in (0, 1):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected, step="s5a-prelogin",
                    mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        id_a1 = _login_and_start(daemon_a1, a1_listen, config.accounts[0], profile=profile, config=config, derp=derp, protected=protected)
        id_b1 = _login_and_start(daemon_b1, b1_listen, config.accounts[1], profile=profile, config=config, derp=derp, protected=protected)
        id_b2 = _login_and_start(daemon_b2, b2_listen, config.accounts[1], profile=profile, config=config, derp=derp, protected=protected)
        if id_b1.user_id != id_b2.user_id or id_b1.device_id == id_b2.device_id or id_a1.user_id == id_b1.user_id:
            raise PrerequisiteUnavailable("S5 account/device invariants unmet")

        root_space_id, root_addr = create_accepting_root_org(
            daemon_a1, root_org, protected=protected, step="s5a-setup",
        )
        root_org = f"group-{root_space_id}"
        root_created = True
        assert_v2_address_matches(
            root_addr,
            expected_org_id=root_space_id,
            expected_issuer=config.staging_issuer,
            step="s5a-setup",
            item="root.org.address",
        )
        child_space_id, child_addr, _ = create_accepting_child_org(
            daemon_a1, child_org, root_org, root_space_id,
            expected_issuer=config.staging_issuer, protected=protected, step="s5a-setup",
        )
        child_org = f"group-{child_space_id}"
        child_created = True

        joined_b1, _, err_b1 = join_via_org_request(daemon_b1, root_addr)
        if not joined_b1:
            raise ScenarioFailure(
                "B1 initial root join failed", step="s5a-setup", item="b1.join", code=err_b1 or "JOIN_FAILED",
            )
        a1_keys_on_b2 = extract_peer_derived_keys(daemon_b1.root / "home", root_space_id, id_a1.device_id)

        daemon_a1.stop()
        daemon_a1.wait_stopped()
        pending_err: RequestPortError | None = None
        try:
            daemon_request(daemon_b2, "org.request", {"address": root_addr}, timeout=30.0)
        except RequestPortError as err:
            if err.code == "REQUEST_PENDING":
                pending_err = err
        if pending_err is None:
            raise ScenarioFailure(
                "B2 did not hold pending request while authority stopped",
                step="s5a-hold",
                item="b2.request-pending",
                code="PENDING_HOLD_FAILED",
            )
        b2_request_id = read_b2_pending_request_id(
            daemon_b2.root / "home", pending_err, protected=protected, step="s5a-hold",
        )
        daemon_b2.stop()
        daemon_b2.wait_stopped()

        daemon_a1.start()
        s5a_match, s5a_issuance = wait_s5a_committed_issuance_and_reply(
            daemon_a1.root / "home",
            space_id=root_space_id,
            request_id=b2_request_id,
            owner=id_b1.owner,
            user_id=id_b1.user_id,
            timeout=S5_ISSUANCE_OBSERVE_WINDOW_SECONDS,
            protected=protected,
            step="s5a-issue",
        )
        rm_s5a = remove_preview_and_confirm(
            daemon_a1, root_org, id_b1.owner, step="s5a-remove", retry_on_timeout=True,
        )
        s5a_withdrawal = assert_s5a_issuance_withdrawn(s5a_match, step="s5a-remove")

        daemon_b2.start()
        joined_b2_s5a, _, err_b2_s5a = join_via_org_request(daemon_b2, root_addr, timeout=30.0)
        if joined_b2_s5a:
            raise ScenarioFailure(
                "B2 redeemed withdrawn invitation after org.remove",
                step="s5a-redeem",
                item="b2.redeem",
                code="WITHDRAWN_INVITE_REDEEMED",
            )
        s5a_reply_used = assert_s5a_negative_used_approved_reply(
            daemon_b2.root / "home",
            request_id=b2_request_id,
            expected_reply_ciphertext=str(s5a_match["replyCiphertext"]),
            error_code=err_b2_s5a,
            step="s5a-redeem",
        )
        b2_state_s5a = assert_post_restart_detached(
            daemon_b2, root_space_id, id_a1.device_id, a1_keys_on_b2,
            step="s5a-redeem", item="device-b2",
        )
        b1_auth_s5a = read_authority_member_state(daemon_a1.root / "home", root_space_id, id_b1.device_id)
        if b1_auth_s5a != "revoked":
            raise ScenarioFailure(
                "B1 was not revoked on authority after S5a removal",
                step="s5a-redeem",
                item="authority-b1",
                code="AUTHORITY_NOT_REVOKED",
            )
        unreach_a1_b1 = probe_neighbors_unreachable(
            daemon_a1, daemon_b1, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="s5a-redeem", item="probe-a1-b1", require_settled_unreachable=True,
        )
        unreach_a1_b2 = probe_neighbors_unreachable(
            daemon_a1, daemon_b2, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="s5a-redeem", item="probe-a1-b2", require_settled_unreachable=True,
        )
        evidence["s5aBeforeRedemption"] = {
            "issuanceProof": s5a_issuance,
            "withdrawalRecorded": s5a_withdrawal["withdrawalRecorded"],
            "approvedReplyUsed": s5a_reply_used["approvedReplyUsed"],
            "redemptionRejected": True,
            "rejectionCode": sanitize_upper_code(err_b2_s5a),
            "removeRetried": rm_s5a["retried"],
            "b1AuthorityState": b1_auth_s5a,
            "b2Detached": b2_state_s5a,
            "probeA1B1": unreach_a1_b1,
            "probeA1B2": unreach_a1_b2,
        }

        joined_b1_r, _, err_b1_r = join_via_org_request(daemon_b1, root_addr)
        if not joined_b1_r:
            raise ScenarioFailure(
                "B1 root rejoin for S5b failed", step="s5b-setup", item="b1.root", code=err_b1_r or "JOIN_FAILED",
            )
        joined_b1_c, _, err_b1_c = join_via_org_request(daemon_b1, child_addr)
        if not joined_b1_c:
            raise ScenarioFailure(
                "B1 child join for S5b failed", step="s5b-setup", item="b1.child", code=err_b1_c or "JOIN_FAILED",
            )

        child_barrier = threading.Barrier(2)
        child_req_outcome: dict[str, Any] = {}
        child_rm_outcome: dict[str, Any] = {}

        def _req_child() -> None:
            child_barrier.wait(timeout=15.0)
            ok, _, code = join_via_org_request(daemon_b2, child_addr, timeout=30.0)
            child_req_outcome["joined"] = ok
            child_req_outcome["code"] = code

        def _rm_child() -> None:
            child_barrier.wait(timeout=15.0)
            try:
                child_rm_outcome["receipt"] = remove_preview_and_confirm(
                    daemon_a1, child_org, id_b1.owner, step="s5b-child-remove", retry_on_timeout=True,
                )
            except BaseException as exc:
                child_rm_outcome["error"] = exc

        t_req_c = threading.Thread(target=_req_child, daemon=True)
        t_rm_c = threading.Thread(target=_rm_child, daemon=True)
        t_req_c.start()
        t_rm_c.start()
        t_req_c.join(timeout=60.0)
        t_rm_c.join(timeout=60.0)
        if "error" in child_rm_outcome:
            raise child_rm_outcome["error"]
        if _member_present_in_orgfs(daemon_a1, child_space_id, id_b1.owner):
            raise ScenarioFailure(
                "U2 child seat remained active after S5b child removal",
                step="s5b-child-remove",
                item="child-seat",
                code="CHILD_SEAT_SURVIVED",
            )
        if not _member_present_in_orgfs(daemon_a1, root_space_id, id_b1.owner):
            raise ScenarioFailure(
                "U2 root seat disappeared during S5b child removal",
                step="s5b-child-remove",
                item="root-seat",
                code="ROOT_SEAT_LOST",
            )
        evidence["s5bChildRemoval"] = {
            "childSeatRemoved": True,
            "rootMembershipPreserved": True,
            "redemptionWonBeforeWithdraw": bool(child_req_outcome.get("joined")),
        }

        root_barrier = threading.Barrier(2)
        root_req_outcome: dict[str, Any] = {}
        root_rm_outcome: dict[str, Any] = {}

        def _req_root() -> None:
            root_barrier.wait(timeout=15.0)
            ok, _, code = join_via_org_request(daemon_b2, root_addr, timeout=30.0)
            root_req_outcome["joined"] = ok
            root_req_outcome["code"] = code

        def _rm_root() -> None:
            root_barrier.wait(timeout=15.0)
            try:
                root_rm_outcome["receipt"] = remove_preview_and_confirm(
                    daemon_a1, root_org, id_b1.owner, step="s5b-root-remove", retry_on_timeout=True,
                )
            except BaseException as exc:
                root_rm_outcome["error"] = exc

        t_req_r = threading.Thread(target=_req_root, daemon=True)
        t_rm_r = threading.Thread(target=_rm_root, daemon=True)
        t_req_r.start()
        t_rm_r.start()
        t_req_r.join(timeout=60.0)
        t_rm_r.join(timeout=60.0)
        if "error" in root_rm_outcome:
            raise root_rm_outcome["error"]
        if _member_present_in_orgfs(daemon_a1, root_space_id, id_b1.owner):
            raise ScenarioFailure(
                "U2 root seat remained active after S5b root removal",
                step="s5b-root-remove",
                item="root-seat",
                code="ROOT_SEAT_SURVIVED",
            )
        for label, dev_id in (("b1", id_b1.device_id), ("b2", id_b2.device_id)):
            if read_authority_member_state(daemon_a1.root / "home", root_space_id, dev_id) == "active":
                raise ScenarioFailure(
                    f"{label} remained active on authority after S5b root removal",
                    step="s5b-root-remove",
                    item=f"authority-{label}",
                    code="DEVICE_STILL_ACTIVE",
                )
        s5b_unreach_b1 = probe_neighbors_unreachable(
            daemon_a1, daemon_b1, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="s5b-root-remove", item="probe-a1-b1", require_settled_unreachable=True,
        )
        s5b_unreach_b2 = probe_neighbors_unreachable(
            daemon_a1, daemon_b2, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="s5b-root-remove", item="probe-a1-b2", require_settled_unreachable=True,
        )
        b2_local = inspect_local_membership_state(
            daemon_b2.root / "home", daemon_b2.ps(),
            space_id=root_space_id, registered_peer_device_id=id_a1.device_id,
        )
        evidence["s5bRootRemoval"] = {
            "rootSeatsAbsent": True,
            "redemptionWonBeforeWithdraw": bool(root_req_outcome.get("joined")),
            "b2RosterPresent": b2_local["rosterPresent"],
            "probeA1B1": s5b_unreach_b1,
            "probeA1B2": s5b_unreach_b2,
        }

        if child_created:
            cleanup_org_on_authority(daemon_a1, child_org)
            child_created = False
        if root_created:
            cleanup_org_on_authority(daemon_a1, root_org)
            root_created = False
        if default_tracker is not None:
            evidence["defaultCleanup"] = _cleanup_segment_defaults(
                default_tracker, config,
                ((0, [("a1", daemon_a1)]), (1, [("b1", daemon_b1), ("b2", daemon_b2)])),
                protected=protected, step="s5-teardown",
            )
            defaults_cleaned = True
        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict("S5", "PASS", detail="s5a-and-s5b=ok", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = segment_exception_verdict(
            "S5", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if verdict is not None:
            orgs_to_clean = tuple(
                pair for flag, pair in ((child_created, (daemon_a1, child_org)), (root_created, (daemon_a1, root_org))) if flag
            )
            verdict, evidence = _finalize_core_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step="s5-teardown",
                cleanup_orgs=orgs_to_clean,
                default_groups=((0, [("a1", daemon_a1)]), (1, [("b1", daemon_b1), ("b2", daemon_b2)])),
                defaults_cleaned=defaults_cleaned,
            )
        stop_daemons((daemon_b2, daemon_b1, daemon_a1))
    assert verdict is not None
    return verdict, evidence
