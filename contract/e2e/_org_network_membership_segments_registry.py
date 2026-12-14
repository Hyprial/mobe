# Decision record (F2 registry and control staging segments S2, S3, S6, 2026-12-14):
# - Implements S2 (concurrent default-org claims behind a start barrier with
#   DEFAULT_ORG_PREEXISTING -> BLOCKED guard, single winning canonical UUID4,
#   and convergence probes), S3 (creator vs human-member discovery, creator=null
#   redaction, default-org isolation, agent exclusion from BetterAuth org_member,
#   device-only detach preservation, and post-removal absence), and S6 (preserved
#   baseline-aware N1b distinct-UID control, preserved mandatory authority-offline
#   then authority-online N2 leave/revocation cutoff, and independent U3
#   cross-account registry authorization controls).
# - Every daemon_request call uses a literal declared method name and a dict
#   literal with declared schema keys only.
# - Runner-owned teardown cleans up created orgs, closes backends and held
#   sockets, and stops all daemons on every exit path.
"""Registry and distinct-account control segments S2, S3, and S6 for E2E-034."""

from __future__ import annotations

import secrets
import socket
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mobe.daemon import NetworkProfile

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, free_tcp_endpoint  # noqa: E402
from _org_network_membership_auth import (  # noqa: E402
    PreconditionConfig,
    PrerequisiteUnavailable,
    ScenarioFailure,
    SegmentVerdict,
    assert_authority_member_active_control,
    assert_joined_membership_control,
    extract_peer_derived_keys,
    read_membership_store,
    staging_login_account,
)
from _org_network_membership_control import assert_pair_slot_control  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    AUTHORITY_SWEEP_PERIOD_SECONDS,
    MEMBER_PROBE_WINDOW_SECONDS,
    PROBE_WINDOW_SECONDS,
    SWEEP_WINDOW_SECONDS,
    ProbeCounter,
    ScenarioTimeout,
    assert_post_restart_detached,
    cleanup_org_on_authority,
    configure_and_start_daemon,
    create_accepting_root_org,
    daemon_request,
    elapsed_since,
    expose_and_connect_echo,
    held_connection_closed_outcome,
    join_via_org_request,
    leave_preview_and_confirm,
    probe_neighbors_reachable,
    probe_neighbors_unreachable,
    stop_daemons,
    wait_authority_revoked_and_leave_deleted,
    wait_leave_record_present,
    wait_until,
)
from _org_network_membership_registry import (  # noqa: E402
    assert_cross_account_registry_controls,
    mint_mobe_access_token,
    registry_get_default,
    registry_list_orgs,
)
from _org_network_membership_segments_core import (  # noqa: E402
    segment_exception_verdict as _segment_exception_verdict,
)
from _org_network_membership_topology import (  # noqa: E402
    assert_target_group_absent,
    assert_v2_address_matches,
    capture_home_baseline,
    create_accepting_child_org,
    is_canonical_uuid4,
    read_org_list_row,
    read_org_seat_snapshot,
    remove_preview_and_confirm,
)
from _service_grant_fixture import (  # noqa: E402
    EchoBackend,
    echo_outcome,
    open_echo,
    probe_echo,
)
from _service_grant_runtime import checked_result  # noqa: E402


def _detach_device_only(daemon: IsolatedDaemon) -> None:
    daemon.stop()
    daemon.wait_stopped()


def _orgs_referencing_tailnet(daemon: IsolatedDaemon, target_space_id: str) -> int:
    orgs = daemon_request(daemon, "org.list", {}).get("orgs")
    if not isinstance(orgs, list):
        return -1
    count = 0
    for row in orgs:
        if not isinstance(row, Mapping):
            continue
        sid = row.get("spaceId")
        tid = row.get("tailnetId") or sid
        if sid == target_space_id or tid == target_space_id:
            count += 1
    return count


def run_s2(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S2: concurrent default-org claims yielding one canonical UUID root."""

    started = time.monotonic()
    evidence: dict[str, Any] = {"accountIndex": 0}
    d1_listen = free_tcp_endpoint()
    d2_listen = free_tcp_endpoint()
    daemon_d1 = IsolatedDaemon(executable, root / "s2-d1", "s2-d1", listen=d1_listen, tailcat_forwarding=True)
    daemon_d2 = IsolatedDaemon(executable, root / "s2-d2", "s2-d2", listen=d2_listen, tailcat_forwarding=True)
    default_org_name: str | None = None
    try:
        u1_token = mint_mobe_access_token(
            config.staging_issuer, config.accounts[0], account_index=0, protected=protected,
        )
        pre_status, pre_default = registry_get_default(
            config.staging_issuer, u1_token, step="precondition", item="default-org",
        )
        if pre_status == 200 and isinstance(pre_default, Mapping):
            pre_id = pre_default.get("id")
            if isinstance(pre_id, str) and pre_id:
                protected.add(pre_id)
            elapsed = elapsed_since(started)
            evidence["verdict"] = "BLOCKED"
            evidence["code"] = "DEFAULT_ORG_PREEXISTING"
            evidence["elapsedSeconds"] = elapsed
            return (
                SegmentVerdict(
                    "S2",
                    "BLOCKED",
                    step="precondition",
                    item="default-org",
                    code="DEFAULT_ORG_PREEXISTING",
                    detail="existing-default-org-preserved",
                    elapsed_seconds=elapsed,
                ),
                evidence,
            )

        barrier = threading.Barrier(2)
        login_results: dict[str, Any] = {}
        login_errors: list[BaseException] = []
        windows: dict[str, tuple[float, float]] = {}

        def _concurrent_login(slot: str, daemon: IsolatedDaemon) -> None:
            try:
                barrier.wait(timeout=15.0)
                t0 = time.monotonic()
                ident = staging_login_account(
                    daemon, profile, config.tailcat_binary, config.accounts[0],
                    checked_result_fn=checked_result, protected=protected,
                )
                t1 = time.monotonic()
                windows[slot] = (t0, t1)
                login_results[slot] = ident
            except BaseException as exc:
                login_errors.append(exc)

        t1 = threading.Thread(target=_concurrent_login, args=("d1", daemon_d1), daemon=True)
        t2 = threading.Thread(target=_concurrent_login, args=("d2", daemon_d2), daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=200.0)
        t2.join(timeout=200.0)
        if login_errors:
            raise login_errors[0]
        if "d1" not in login_results or "d2" not in login_results:
            raise ScenarioFailure(
                "concurrent login threads did not both complete",
                step="step1-login",
                item="concurrent-login",
                code="CONCURRENT_LOGIN_INCOMPLETE",
            )
        id_d1 = login_results["d1"]
        id_d2 = login_results["d2"]
        evidence["uidEqual"] = id_d1.user_id == id_d2.user_id
        evidence["deviceIdDiffers"] = id_d1.device_id != id_d2.device_id
        if not evidence["uidEqual"] or not evidence["deviceIdDiffers"]:
            raise ScenarioFailure(
                "S2 devices failed uid/device invariants",
                step="step1-login",
                item="identity",
                code="IDENTITY_INVARIANT_FAILED",
            )
        w1 = windows["d1"]
        w2 = windows["d2"]
        evidence["concurrentOverlapObserved"] = max(w1[0], w2[0]) <= min(w1[1], w2[1])

        configure_and_start_daemon(
            daemon_d1, id_d1, listen=d1_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        configure_and_start_daemon(
            daemon_d2, id_d2, listen=d2_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )

        post_status, winning_org = registry_get_default(
            config.staging_issuer, u1_token, step="step2-registry", item="default-org",
        )
        if post_status != 200 or not isinstance(winning_org, Mapping):
            raise ScenarioFailure(
                "no active default org found after concurrent logins",
                step="step2-registry",
                item="default-org",
                code="DEFAULT_ORG_MISSING",
            )
        winning_uuid = winning_org.get("id")
        if not is_canonical_uuid4(winning_uuid):
            raise ScenarioFailure(
                "winning default org id is not canonical UUID4",
                step="step2-registry",
                item="winningUuid",
                code="WINNING_UUID_INVALID",
            )
        assert isinstance(winning_uuid, str)
        protected.add(winning_uuid)
        all_rows = registry_list_orgs(config.staging_issuer, u1_token, step="step2-registry")
        personal_rows = [r for r in all_rows if r.get("type") == "personal"]
        evidence["defaultCount"] = len(personal_rows)
        evidence["winningUuidValid"] = True
        if len(personal_rows) != 1 or personal_rows[0].get("id") != winning_uuid:
            raise ScenarioFailure(
                "registry did not hold exactly one winning personal org",
                step="step2-registry",
                item="defaultCount",
                code="DUPLICATE_DEFAULT_ORG",
            )

        row_d1 = read_org_list_row(daemon_d1, space_id=winning_uuid)
        row_d2 = read_org_list_row(daemon_d2, space_id=winning_uuid)
        if row_d1 is None or row_d2 is None:
            raise ScenarioFailure(
                "D1 and D2 did not converge on winning default org UUID",
                step="step3-convergence",
                item="orgIdEqual",
                code="DEFAULT_ORG_DIVERGED",
            )
        evidence["orgIdEqual"] = True
        default_org_name = str(row_d1.get("org") or row_d1.get("name") or "")

        for label, d_node in (("d1", daemon_d1), ("d2", daemon_d2)):
            store = read_membership_store(d_node.root / "home")
            tailnets = store.get("tailnets")
            if not isinstance(tailnets, dict) or winning_uuid not in tailnets:
                raise ScenarioFailure(
                    f"{label} active Tailnet did not match winning default UUID",
                    step="step3-convergence",
                    item=f"{label}.tailnet",
                    code="DEFAULT_TAILNET_MISMATCH",
                )
        seat_d1 = read_org_seat_snapshot(
            daemon_d1, default_org_name, winning_uuid, id_d1.owner,
            step="step3-convergence", item="d1-seat",
        )
        evidence["singleSeatPreserved"] = seat_d1.seat_count == 1 and seat_d1.active_device_count >= 2
        if not evidence["singleSeatPreserved"]:
            raise ScenarioFailure(
                "converged default org seat or device count invalid",
                step="step3-convergence",
                item="seat",
                code="DEFAULT_SEAT_INVALID",
            )
        evidence["probeD1D2"] = probe_neighbors_reachable(
            daemon_d1, daemon_d2, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-convergence", item="probe-d1-to-d2",
        )
        evidence["probeD2D1"] = probe_neighbors_reachable(
            daemon_d2, daemon_d1, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-convergence", item="probe-d2-to-d1",
        )

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict("S2", "PASS", detail="defaultCount=1 orgIdEqual=true", elapsed_seconds=elapsed), evidence
    except ScenarioTimeout:
        raise
    except Exception as error:
        return _segment_exception_verdict(
            "S2", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if default_org_name:
            cleanup_org_on_authority(daemon_d1, default_org_name)
        stop_daemons((daemon_d2, daemon_d1))


def run_s3(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S3: discovery for created and joined human organizations with redaction and agent exclusion."""

    _ = counter
    started = time.monotonic()
    evidence: dict[str, Any] = {"creatorAccountIndex": 0, "memberAccountIndex": 1}
    group_org = f"group-s3-{secrets.token_hex(4)}"
    child_org = f"group-s3c-{secrets.token_hex(4)}"
    agent_name = f"s3-agent-{secrets.token_hex(3)}"
    a1_listen = free_tcp_endpoint()
    a3_listen = free_tcp_endpoint()
    b1_listen = free_tcp_endpoint()
    b2_listen = free_tcp_endpoint()
    b3_listen = free_tcp_endpoint()
    daemon_a1 = IsolatedDaemon(executable, root / "s3-a1", "s3-a1", listen=a1_listen, tailcat_forwarding=True)
    daemon_a3 = IsolatedDaemon(executable, root / "s3-a3", "s3-a3", listen=a3_listen, tailcat_forwarding=True)
    daemon_b1 = IsolatedDaemon(executable, root / "s3-b1", "s3-b1", listen=b1_listen, tailcat_forwarding=True)
    daemon_b2 = IsolatedDaemon(executable, root / "s3-b2", "s3-b2", listen=b2_listen, tailcat_forwarding=True)
    daemon_b3 = IsolatedDaemon(executable, root / "s3-b3", "s3-b3", listen=b3_listen, tailcat_forwarding=True)
    root_created = False
    child_created = False
    try:
        id_a1 = staging_login_account(
            daemon_a1, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected,
        )
        id_b1 = staging_login_account(
            daemon_b1, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected,
        )
        if id_a1.user_id == id_b1.user_id:
            raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct")

        configure_and_start_daemon(
            daemon_a1, id_a1, listen=a1_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        configure_and_start_daemon(
            daemon_b1, id_b1, listen=b1_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )

        group_space_id, group_addr = create_accepting_root_org(
            daemon_a1, group_org, protected=protected, step="step1-setup",
        )
        root_created = True
        assert_v2_address_matches(
            group_addr,
            expected_org_id=group_space_id,
            expected_issuer=config.staging_issuer,
            step="step1-setup",
            item="group.org.address",
        )
        child_space_id, child_addr, _ = create_accepting_child_org(
            daemon_a1, child_org, group_org, group_space_id,
            expected_issuer=config.staging_issuer, protected=protected, step="step1-setup",
        )
        child_created = True

        joined_b1, _, err_b1 = join_via_org_request(daemon_b1, group_addr)
        if not joined_b1:
            raise ScenarioFailure(
                "B1 join to discovery group failed", step="step1-setup", item="b1.join", code=err_b1 or "JOIN_FAILED",
            )

        staging_login_account(
            daemon_a3, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected,
        )
        u1_token = mint_mobe_access_token(
            config.staging_issuer, config.accounts[0], account_index=0, protected=protected,
        )
        u1_rows = registry_list_orgs(config.staging_issuer, u1_token, step="step2-creator-discovery")
        u1_by_id = {str(r.get("id")): r for r in u1_rows if isinstance(r.get("id"), str)}
        u1_default_ids = {
            str(r.get("id")) for r in u1_rows if r.get("type") == "personal" and isinstance(r.get("id"), str)
        }
        for uid_val in u1_default_ids:
            protected.add(uid_val)
        group_row_u1 = u1_by_id.get(group_space_id)
        child_row_u1 = u1_by_id.get(child_space_id)
        if (
            group_row_u1 is None
            or group_row_u1.get("joinAddress") != group_addr
            or group_row_u1.get("creator") != id_a1.user_id
        ):
            raise ScenarioFailure(
                "creator discovery missing group row or locator",
                step="step2-creator-discovery",
                item="creator.group",
                code="CREATOR_DISCOVERY_MISMATCH",
            )
        if child_row_u1 is None or child_row_u1.get("joinAddress") != child_addr:
            raise ScenarioFailure(
                "creator discovery missing child row or locator",
                step="step2-creator-discovery",
                item="creator.child",
                code="CREATOR_CHILD_DISCOVERY_MISMATCH",
            )
        evidence["creatorDiscoveryIncludesGroup"] = True
        evidence["creatorDiscoveryIncludesChild"] = True

        id_b2 = staging_login_account(
            daemon_b2, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected,
        )
        configure_and_start_daemon(
            daemon_b2, id_b2, listen=b2_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        u2_token = mint_mobe_access_token(
            config.staging_issuer, config.accounts[1], account_index=1, protected=protected,
        )
        u2_rows = registry_list_orgs(config.staging_issuer, u2_token, step="step3-member-discovery")
        u2_by_id = {str(r.get("id")): r for r in u2_rows if isinstance(r.get("id"), str)}
        if u1_default_ids & set(u2_by_id.keys()):
            raise ScenarioFailure(
                "non-creator discovery leaked U1 default org",
                step="step3-member-discovery",
                item="default-leak",
                code="DEFAULT_ORG_LEAKED",
            )
        group_row_u2 = u2_by_id.get(group_space_id)
        if group_row_u2 is None:
            raise ScenarioFailure(
                "human member discovery missing joined group",
                step="step3-member-discovery",
                item="member.group",
                code="MEMBER_DISCOVERY_MISSING",
            )
        if group_row_u2.get("creator") is not None:
            raise ScenarioFailure(
                "non-creator discovery did not redact creator as null",
                step="step3-member-discovery",
                item="creator-redaction",
                code="CREATOR_NOT_REDACTED",
            )
        discovered_locator = group_row_u2.get("joinAddress")
        assert_v2_address_matches(
            discovered_locator,
            expected_org_id=group_space_id,
            expected_issuer=config.staging_issuer,
            step="step3-member-discovery",
            item="discovered.joinAddress",
        )
        assert isinstance(discovered_locator, str)
        protected.add(discovered_locator)
        joined_b2, _, err_b2 = join_via_org_request(daemon_b2, discovered_locator)
        if not joined_b2:
            raise ScenarioFailure(
                "B2 join via discovered v2 locator failed",
                step="step3-member-discovery",
                item="b2.join",
                code=err_b2 or "DISCOVERED_JOIN_FAILED",
            )
        evidence["memberDiscoveryIncludesGroup"] = True
        evidence["memberDiscoveryExcludesCreatorDefault"] = True
        evidence["memberDiscoveryCreatorRedactedNull"] = True
        evidence["memberJoinedViaDiscoveredLocator"] = True

        daemon_request(daemon_a1, "agent.create", {"name": agent_name}, timeout=20.0)
        daemon_request(daemon_a1, "org.publish", {}, timeout=20.0)
        for token in (u1_token, u2_token):
            rows_after_agent = registry_list_orgs(config.staging_issuer, token, step="step4-agent-control")
            for row in rows_after_agent:
                if agent_name in str(row.get("id", "")) or "agent" in str(row.get("type", "")).lower():
                    raise ScenarioFailure(
                        "agent record appeared in BetterAuth org discovery",
                        step="step4-agent-control",
                        item="agent-exclusion",
                        code="AGENT_IN_REGISTRY",
                    )
        evidence["agentExcludedFromRegistry"] = True

        _detach_device_only(daemon_b2)
        u2_rows_after_detach = registry_list_orgs(config.staging_issuer, u2_token, step="step4-detach")
        if not any(r.get("id") == group_space_id for r in u2_rows_after_detach):
            raise ScenarioFailure(
                "device-only detach dropped human org_member discovery row",
                step="step4-detach",
                item="detach-preserve",
                code="DETACH_DROPPED_DISCOVERY",
            )
        evidence["deviceDetachPreservedDiscovery"] = True

        remove_preview_and_confirm(
            daemon_a1, group_org, id_b1.owner, step="step4-remove", retry_on_timeout=True,
        )
        staging_login_account(
            daemon_b3, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected,
        )
        u2_rows_after_rm = registry_list_orgs(config.staging_issuer, u2_token, step="step4-post-removal")
        if any(r.get("id") == group_space_id for r in u2_rows_after_rm):
            raise ScenarioFailure(
                "removed group remained in U2 discovery after removal",
                step="step4-post-removal",
                item="post-removal",
                code="STALE_DISCOVERY_AFTER_REMOVAL",
            )
        evidence["postRemovalDiscoveryAbsent"] = True

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict("S3", "PASS", detail="discovery-and-redaction=ok", elapsed_seconds=elapsed), evidence
    except ScenarioTimeout:
        raise
    except Exception as error:
        return _segment_exception_verdict(
            "S3", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if child_created:
            cleanup_org_on_authority(daemon_a1, child_org)
        if root_created:
            cleanup_org_on_authority(daemon_a1, group_org)
        stop_daemons((daemon_b3, daemon_b2, daemon_b1, daemon_a3, daemon_a1))


def run_s6(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    *,
    include_registry_controls: bool = True,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    """S6: preserved distinct-account N1b + N2 controls and cross-account registry controls."""

    started = time.monotonic()
    evidence: dict[str, Any] = {
        "authorityAccountIndex": 0,
        "onlineMemberAccountIndex": 1,
        "offlineLeaverAccountIndex": 2,
        "sweepPeriodSeconds": AUTHORITY_SWEEP_PERIOD_SECONDS,
        "sweepWindowSeconds": SWEEP_WINDOW_SECONDS,
    }
    org_name = f"group-s6-{secrets.token_hex(4)}"
    a_listen = free_tcp_endpoint()
    b_listen = free_tcp_endpoint()
    c_listen = free_tcp_endpoint()
    daemon_a = IsolatedDaemon(executable, root / "shared-a", "shared-a", listen=a_listen, tailcat_forwarding=True)
    daemon_b = IsolatedDaemon(executable, root / "shared-b", "shared-b", listen=b_listen, tailcat_forwarding=True)
    daemon_c = IsolatedDaemon(executable, root / "shared-c", "shared-c", listen=c_listen, tailcat_forwarding=True)
    backends: list[EchoBackend] = []
    held_conn: socket.socket | None = None
    org_created = False

    try:
        id_a = staging_login_account(
            daemon_a, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected,
        )
        id_b = staging_login_account(
            daemon_b, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected,
        )
        evidence["uidsDistinct"] = id_a.user_id != id_b.user_id
        evidence["devicesDistinct"] = id_a.device_id != id_b.device_id
        if not evidence["uidsDistinct"] or not evidence["devicesDistinct"]:
            raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct")

        configure_and_start_daemon(
            daemon_a, id_a, listen=a_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        configure_and_start_daemon(
            daemon_b, id_b, listen=b_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        base_a = capture_home_baseline(daemon_a)
        base_b = capture_home_baseline(daemon_b)
        evidence["preJoinStateA"] = assert_target_group_absent(
            daemon_a, base_a, target_org_name=org_name,
            target_peer_device_ids=(id_b.device_id,),
            step="step1-prejoin", item="device-a",
        )
        evidence["preJoinStateB"] = assert_target_group_absent(
            daemon_b, base_b, target_org_name=org_name,
            target_peer_device_ids=(id_a.device_id,),
            step="step1-prejoin", item="device-b",
        )
        evidence["preJoinProbeAB"] = probe_neighbors_unreachable(
            daemon_a, daemon_b, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-a-to-b",
        )
        evidence["preJoinProbeBA"] = probe_neighbors_unreachable(
            daemon_b, daemon_a, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-b-to-a",
        )

        space_id, address = create_accepting_root_org(
            daemon_a, org_name, protected=protected, step="step2-join",
        )
        org_created = True
        assert_v2_address_matches(
            address,
            expected_org_id=space_id,
            expected_issuer=config.staging_issuer,
            step="step2-join",
            item="org.address",
        )
        joined_b, _, err_b = join_via_org_request(daemon_b, address)
        if not joined_b:
            raise ScenarioFailure(
                "B join via org.request failed",
                step="step2-join",
                item="org.request",
                code=err_b or "JOIN_FAILED",
            )

        evidence["postJoinNeighborsAB"] = probe_neighbors_reachable(
            daemon_a, daemon_b, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-postjoin", item="neighbors-a-to-b",
        )
        evidence["postJoinNeighborsBA"] = probe_neighbors_reachable(
            daemon_b, daemon_a, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-postjoin", item="neighbors-b-to-a",
        )
        backend_a, _, b_port_to_a = expose_and_connect_echo(
            root, daemon_a, daemon_b, id_b, org_name, "probe-a-to-b", step="step3-postjoin",
        )
        backends.append(backend_a)
        backend_b, _, _ = expose_and_connect_echo(
            root, daemon_b, daemon_a, id_a, org_name, "probe-b-to-a", step="step3-postjoin",
        )
        backends.append(backend_b)
        evidence["postJoinTcpBidirectional"] = True
        b_keys_on_a = extract_peer_derived_keys(daemon_a.root / "home", space_id, id_b.device_id)
        a_keys_on_b = extract_peer_derived_keys(daemon_b.root / "home", space_id, id_a.device_id)
        ps_a = daemon_a.ps()
        ps_b = daemon_b.ps()
        evidence["probeControlA"] = assert_joined_membership_control(
            daemon_a.root / "home",
            ps_a,
            space_id=space_id,
            registered_peer_device_id=id_b.device_id,
            registered_peer_derived_keys=b_keys_on_a,
            baseline_tailnet_ids=base_a.tailnet_ids,
        )
        evidence["probeControlB"] = assert_joined_membership_control(
            daemon_b.root / "home",
            ps_b,
            space_id=space_id,
            registered_peer_device_id=id_a.device_id,
            registered_peer_derived_keys=a_keys_on_b,
            baseline_tailnet_ids=base_b.tailnet_ids,
        )
        evidence["probeControlPairAB"] = assert_pair_slot_control(
            ps_a, id_a.device_id, ps_b, id_b.device_id,
        )

        if include_registry_controls:
            u1_token = mint_mobe_access_token(
                config.staging_issuer, config.accounts[0], account_index=0, protected=protected,
            )
            u2_token = mint_mobe_access_token(
                config.staging_issuer, config.accounts[1], account_index=1, protected=protected,
            )
            u3_token = mint_mobe_access_token(
                config.staging_issuer, config.accounts[2], account_index=2, protected=protected,
            )
            def_status, def_org = registry_get_default(config.staging_issuer, u1_token, step="step3-registry")
            u1_default_id = (
                str(def_org["id"])
                if def_status == 200 and isinstance(def_org, Mapping) and isinstance(def_org.get("id"), str)
                else None
            )
            if u1_default_id:
                protected.add(u1_default_id)
            evidence["crossAccountRegistryControls"] = assert_cross_account_registry_controls(
                config.staging_issuer,
                u1_token=u1_token,
                u2_token=u2_token,
                u3_token=u3_token,
                u1_default_id=u1_default_id,
                group_id=space_id,
                group_address=address,
                u2_uid=id_b.user_id,
            )

        try:
            id_c = staging_login_account(
                daemon_c, profile, config.tailcat_binary, config.accounts[2],
                checked_result_fn=checked_result, protected=protected,
            )
            if len({id_a.user_id, id_b.user_id, id_c.user_id}) != 3:
                raise PrerequisiteUnavailable("accounts[0..2] do not map to 3 distinct users")
            configure_and_start_daemon(
                daemon_c, id_c, listen=c_listen, binary=config.tailcat_binary,
                derp=derp, issuer=config.staging_issuer, protected=protected,
            )
            base_c = capture_home_baseline(daemon_c)
            joined_c, _, err_c = join_via_org_request(daemon_c, address)
            if not joined_c:
                raise PrerequisiteUnavailable(f"accounts[2] join failed ({err_c})")

            for label, d_left, d_right, probe_timeout in (
                ("A->C", daemon_a, daemon_c, PROBE_WINDOW_SECONDS),
                ("C->A", daemon_c, daemon_a, PROBE_WINDOW_SECONDS),
                ("B->C", daemon_b, daemon_c, MEMBER_PROBE_WINDOW_SECONDS),
                ("C->B", daemon_c, daemon_b, MEMBER_PROBE_WINDOW_SECONDS),
                ("A->B", daemon_a, daemon_b, PROBE_WINDOW_SECONDS),
                ("B->A", daemon_b, daemon_a, PROBE_WINDOW_SECONDS),
            ):
                probe_neighbors_reachable(
                    d_left, d_right, counter, timeout=probe_timeout,
                    step="precondition", item=f"pre-probe-{label}",
                )
            for label, d_node in (("A", daemon_a), ("B", daemon_b), ("C", daemon_c)):
                if _orgs_referencing_tailnet(d_node, space_id) != 1:
                    raise PrerequisiteUnavailable(f"node {label} has unexpected extra orgs on target tailnet")
            a_keys_on_c = extract_peer_derived_keys(daemon_c.root / "home", space_id, id_a.device_id)
            ps_a_n2 = daemon_a.ps()
            ps_b_n2 = daemon_b.ps()
            ps_c_n2 = daemon_c.ps()
            evidence["probeControlC"] = assert_joined_membership_control(
                daemon_c.root / "home",
                ps_c_n2,
                space_id=space_id,
                registered_peer_device_id=id_a.device_id,
                registered_peer_derived_keys=a_keys_on_c,
                baseline_tailnet_ids=base_c.tailnet_ids,
            )
            evidence["probeControlPairAC"] = assert_pair_slot_control(
                ps_a_n2, id_a.device_id, ps_c_n2, id_c.device_id,
            )
            evidence["probeControlPairBC"] = assert_pair_slot_control(
                ps_b_n2, id_b.device_id, ps_c_n2, id_c.device_id,
            )
            evidence["probeControlAuthorityC"] = assert_authority_member_active_control(
                daemon_a.root / "home", space_id, id_c.device_id,
            )
        except ScenarioTimeout:
            raise
        except ScenarioFailure as pre_err:
            suffix = f" {pre_err.detail}" if pre_err.detail else ""
            raise PrerequisiteUnavailable(
                f"precondition {pre_err.item} failed ({pre_err.code}){suffix}"
            ) from pre_err

        evidence["leavePreconditionsMet"] = True

        daemon_a.stop()
        daemon_a.wait_stopped()
        evidence["step1OfflineLeaveC"] = leave_preview_and_confirm(
            daemon_c, org_name, step="step1-offline-leave-c",
        )
        evidence["step1LeaveRecordOnB"] = wait_leave_record_present(
            daemon_b,
            space_id,
            id_c.owner,
            timeout=PROBE_WINDOW_SECONDS,
            step="step1-offline-leave-c",
            item="leave-record-on-online-member",
        )

        daemon_c.stop()
        daemon_c.wait_stopped()
        daemon_c.start()
        evidence["step2RestartC"] = assert_post_restart_detached(
            daemon_c, space_id, id_a.device_id, a_keys_on_c, step="step2-restart-c", item="device-c",
        )

        daemon_a.start()
        probe_neighbors_reachable(
            daemon_a, daemon_b, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-authority-reconnect", item="reconnect-a-to-b",
        )
        probe_neighbors_reachable(
            daemon_b, daemon_a, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-authority-reconnect", item="reconnect-b-to-a",
        )
        evidence["step3AuthoritySweepC"] = wait_authority_revoked_and_leave_deleted(
            daemon_a, space_id, id_c.device_id, id_c.owner,
            step="step3-sweep-c", item="authority-revoke-c",
        )
        evidence["offlineLegCompleted"] = True

        probe_neighbors_reachable(
            daemon_a, daemon_b, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step4-pre-leave-b", item="probe-a-to-b",
        )
        probe_neighbors_reachable(
            daemon_b, daemon_a, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step4-pre-leave-b", item="probe-b-to-a",
        )
        held_challenge = f"held-{secrets.token_hex(8)}".encode()
        held_conn = wait_until(
            "held active TCP connection between A and B",
            lambda: open_echo(b_port_to_a, held_challenge),
            lambda sock: sock is not None,
            timeout=PROBE_WINDOW_SECONDS,
            step="step4-pre-leave-b",
            item="held-connection",
            code="HELD_CONNECTION_FAILED",
        )

        evidence["probeControlAuthorityB"] = assert_authority_member_active_control(
            daemon_a.root / "home", space_id, id_b.device_id,
        )
        evidence["step4OnlineLeaveB"] = leave_preview_and_confirm(
            daemon_b, org_name, step="step4-online-leave-b",
        )

        held_closed_started = time.monotonic()
        assert held_conn is not None
        wait_until(
            "held TCP connection closure",
            lambda: echo_outcome(held_conn, f"after-{secrets.token_hex(4)}".encode()),
            held_connection_closed_outcome,
            timeout=PROBE_WINDOW_SECONDS,
            step="step5-cutoff",
            item="held-connection-closed",
            code="HELD_CONNECTION_SURVIVED",
        )
        held_conn.close()
        held_conn = None
        fresh_tcp = probe_echo(b_port_to_a, f"fresh-{secrets.token_hex(4)}".encode())
        if fresh_tcp == "echo":
            raise ScenarioFailure(
                "fresh TCP probe succeeded after B left",
                step="step5-cutoff",
                item="fresh-tcp-probe",
                code="STILL_REACHABLE",
            )
        unreach_ab = probe_neighbors_unreachable(
            daemon_a, daemon_b, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step5-cutoff", item="probe-a-to-b", require_settled_unreachable=True,
        )
        unreach_ba = probe_neighbors_unreachable(
            daemon_b, daemon_a, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step5-cutoff", item="probe-b-to-a", require_settled_unreachable=True,
        )
        evidence["step5Cutoff"] = {
            "heldConnectionClosed": True,
            "heldClosureSeconds": elapsed_since(held_closed_started),
            "freshTcpOutcome": fresh_tcp,
            "probeAB": unreach_ab,
            "probeBA": unreach_ba,
        }

        daemon_b.stop()
        daemon_b.wait_stopped()
        daemon_b.start()
        evidence["step6RestartB"] = assert_post_restart_detached(
            daemon_b, space_id, id_a.device_id, a_keys_on_b, step="step6-restart-b", item="device-b",
        )
        evidence["step7AuthoritySweepB"] = wait_authority_revoked_and_leave_deleted(
            daemon_a, space_id, id_b.device_id, id_b.owner,
            step="step7-sweep-b", item="authority-revoke-b",
        )

        if evidence.get("offlineLegCompleted") is not True:
            raise ScenarioFailure(
                "mandatory authority-offline leg did not complete",
                step="step1-3-offline-leg",
                item="offlineLegCompleted",
                code="OFFLINE_LEG_MISSING",
            )

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict(
            "S6", "PASS", detail="distinct-uid=ok offline-leg=ok online-leg=ok", elapsed_seconds=elapsed,
        ), evidence
    except ScenarioTimeout:
        raise
    except Exception as error:
        return _segment_exception_verdict(
            "S6", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if held_conn is not None:
            try:
                held_conn.close()
            except OSError:
                pass
        for backend in backends:
            try:
                backend.close()
            except Exception:
                pass
        if org_created:
            cleanup_org_on_authority(daemon_a, org_name)
        stop_daemons((daemon_c, daemon_b, daemon_a))
