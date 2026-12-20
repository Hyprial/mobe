# Decision record (F2 registry and control staging segments S2, S3, S6, 2026-12-14):
# - Implements S2 (fresh-claim versus shared-default reuse behind a start barrier,
#   bounded registry/local convergence, actual HTTP status checkpoints, a single
#   canonical account-owned UUID4, and non-destructive reservation verification),
#   S3 (creator vs human-member discovery, creator=null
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
from collections.abc import Callable, Mapping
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
    RegistryFatalFailure,
    ScenarioFailure,
    SegmentVerdict,
    assert_authority_member_active_control,
    assert_joined_membership_control,
    extract_peer_derived_keys,
    staging_login_account,
)
from _org_network_membership_control import assert_pair_slot_control  # noqa: E402
from _org_network_membership_device_start import configure_and_start_daemon  # noqa: E402
from _org_network_membership_fixtures import active_fixture_run, fixture_home  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    AUTHORITY_SWEEP_PERIOD_SECONDS,
    MEMBER_PROBE_WINDOW_SECONDS,
    PROBE_WINDOW_SECONDS,
    SWEEP_WINDOW_SECONDS,
    ProbeCounter,
    ScenarioTimeout,
    assert_post_restart_detached,
    cleanup_org_on_authority,
    create_accepting_root_org,
    daemon_request,
    elapsed_since,
    expose_and_connect_echo,
    held_connection_closed_outcome,
    is_daemon_registry_fatal,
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
    RunDefaultTracker,
    assert_cross_account_registry_controls,
    cleanup_segment_defaults,
    finalize_segment_teardown,
    find_converged_default_authority,
    mint_mobe_access_token,
    parse_default_read_uuid,
    registry_get_default,
    registry_list_orgs,
    scenario_registry_token,
    verify_live_default_isolation,
)
from _org_network_membership_seat import wait_for_authority_account_seat  # noqa: E402
from _org_network_membership_segments_core import (  # noqa: E402
    segment_exception_verdict as _segment_exception_verdict,
)
from _org_network_membership_topology import (  # noqa: E402
    assert_target_group_absent,
    assert_v2_address_matches,
    capture_home_baseline,
    create_accepting_child_org,
    is_canonical_uuid4,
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


def _start_node(
    daemon: IsolatedDaemon, ident: Any, listen: str, config: PreconditionConfig, derp: dict[str, Any], protected: set[str],
) -> None:
    configure_and_start_daemon(
        daemon, ident, listen=listen, binary=config.tailcat_binary,
        derp=derp, issuer=config.staging_issuer, protected=protected,
    )


def _cleanup_reg_defaults(
    tracker: RunDefaultTracker | None, config: PreconditionConfig,
    account_groups: tuple[tuple[int, list[tuple[str, IsolatedDaemon]]], ...],
    *, protected: set[str], step: str, best_effort: bool = False,
) -> dict[str, Any]:
    return cleanup_segment_defaults(
        tracker, config, account_groups, protected=protected, step=step,
        mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
        request_fn=daemon_request, best_effort=best_effort,
    )


def _finalize_reg_teardown(
    verdict: SegmentVerdict, evidence: dict[str, Any], *,
    tracker: RunDefaultTracker | None, config: PreconditionConfig, protected: set[str], step: str,
    cleanup_orgs: tuple[tuple[IsolatedDaemon, str], ...],
    default_groups: tuple[tuple[int, list[tuple[str, IsolatedDaemon]]], ...],
    defaults_cleaned: bool, expected_uuid: str | None = None,
    get_default_fn: Callable[..., tuple[int, dict[str, Any] | None]] | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return finalize_segment_teardown(
        verdict, evidence, tracker=tracker, config=config, protected=protected, step=step,
        cleanup_orgs=cleanup_orgs, default_groups=default_groups, defaults_cleaned=defaults_cleaned,
        expected_uuid=expected_uuid,
        cleanup_org_fn=lambda auth, org: cleanup_org_on_authority(auth, org, step=step, best_effort=True),
        mint_fn=mint_mobe_access_token, get_default_fn=get_default_fn, request_fn=daemon_request,
    )


def _s2_registry_read(
    evidence: dict[str, Any], issuer: str, token: str, *, checkpoint: str, step: str, item: str,
) -> tuple[int, dict[str, Any] | None]:
    def observe(status: int) -> None:
        evidence.setdefault("registryCheckpoints", []).append({"checkpoint": checkpoint, "httpStatus": status})
    return registry_get_default(issuer, token, step=step, item=item, on_status=observe)


def run_s2(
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
    """S2: prove fresh default convergence and tear down the verified authority."""

    started = time.monotonic()
    evidence: dict[str, Any] = {"accountIndex": 0, "freshClaimConfigurationVerified": False}
    tracker = default_tracker if default_tracker is not None else RunDefaultTracker()
    d1_listen, d2_listen = free_tcp_endpoint(), free_tcp_endpoint()
    daemon_d1 = IsolatedDaemon(executable, root / "s2-d1", "s2-d1", listen=d1_listen, tailcat_forwarding=True)
    daemon_d2 = IsolatedDaemon(executable, root / "s2-d2", "s2-d2", listen=d2_listen, tailcat_forwarding=True)
    winning_uuid: str | None = None
    default_cleaned = False
    verdict: SegmentVerdict | None = None

    def _teardown_get(issuer: str, token: str, *, step: str, item: str) -> tuple[int, dict[str, Any] | None]:
        return _s2_registry_read(evidence, issuer, token, checkpoint="step4-teardown", step=step, item=item)

    try:
        u1_token = tracker.token_for(config.staging_issuer, config.accounts[0], protected=protected, mint_fn=mint_mobe_access_token)
        pre_status, pre_default = _s2_registry_read(
            evidence, config.staging_issuer, u1_token, checkpoint="precondition", step="precondition", item="default-org",
        )
        pre_id = parse_default_read_uuid(pre_status, pre_default, step="precondition", item="default-org", protected=protected)
        if pre_id is not None:
            raise RegistryFatalFailure(
                "startup left a default before fresh claims", step="precondition", item="default-org", code="DEFAULT_ORG_LEFTOVER",
            )
        tracker.record_preexisting(0, None)
        evidence["claimMode"] = "fresh-claim"

        barrier = threading.Barrier(2)
        login_results: dict[str, Any] = {}
        login_errors: list[BaseException] = []
        errors_lock = threading.Lock()
        windows: dict[str, tuple[float, float]] = {}

        def _concurrent_login(slot: str, daemon: IsolatedDaemon) -> None:
            try:
                barrier.wait(timeout=15.0)
                t0 = time.monotonic()
                ident = staging_login_account(
                    daemon, profile, config.tailcat_binary, config.accounts[0],
                    checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
                )
                t1 = time.monotonic()
                windows[slot] = (t0, t1)
                login_results[slot] = ident
            except BaseException as exc:
                with errors_lock:
                    login_errors.append(exc)

        t1 = threading.Thread(target=_concurrent_login, args=("d1", daemon_d1), daemon=True)
        t2 = threading.Thread(target=_concurrent_login, args=("d2", daemon_d2), daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=200.0)
        t2.join(timeout=200.0)
        if login_errors or "d1" not in login_results or "d2" not in login_results:
            fatal_login = next((exc for exc in login_errors if is_daemon_registry_fatal(exc)), None)
            if fatal_login is not None:
                raise fatal_login
            try:
                _s2_registry_read(
                    evidence, config.staging_issuer, u1_token, checkpoint="step2-registry", step="step2-registry", item="default-org",
                )
            except Exception as observation_error:
                if is_daemon_registry_fatal(observation_error):
                    raise observation_error
            if login_errors:
                raise login_errors[0]
            raise ScenarioFailure(
                "concurrent login threads did not both complete",
                step="step1-login", item="concurrent-login", code="CONCURRENT_LOGIN_INCOMPLETE",
            )
        id_d1, id_d2 = login_results["d1"], login_results["d2"]
        evidence["uidEqual"] = id_d1.user_id == id_d2.user_id
        evidence["deviceIdDiffers"] = id_d1.device_id != id_d2.device_id
        if not evidence["uidEqual"] or not evidence["deviceIdDiffers"]:
            raise ScenarioFailure(
                "S2 devices failed uid/device invariants", step="step1-login", item="identity", code="IDENTITY_INVARIANT_FAILED",
            )
        fixtures = active_fixture_run()
        w1, w2 = (windows["d1"], windows["d2"]) if fixtures is None else (
            fixtures.login_windows.get(daemon_d1.root), fixtures.login_windows.get(daemon_d2.root),
        )
        evidence["concurrentOverlapObserved"] = bool(w1 and w2 and max(w1[0], w2[0]) <= min(w1[1], w2[1]))

        _start_node(daemon_d1, id_d1, d1_listen, config, derp, protected)
        _start_node(daemon_d2, id_d2, d2_listen, config, derp, protected)

        _, winning_org = wait_until(
            "canonical default org registry convergence",
            lambda: _s2_registry_read(
                evidence, config.staging_issuer, u1_token,
                checkpoint="step2-registry", step="step2-registry", item="default-org",
            ),
            lambda observed: observed[0] == 200 and isinstance(observed[1], Mapping),
            timeout=90.0, step="step2-registry", item="default-org", code="DEFAULT_ORG_MISSING",
        )
        assert isinstance(winning_org, Mapping)
        winning_raw = winning_org.get("id")
        if not is_canonical_uuid4(winning_raw):
            raise ScenarioFailure(
                "winning default org id is not canonical UUID4", step="step2-registry", item="winningUuid", code="WINNING_UUID_INVALID",
            )
        if winning_org.get("type") != "personal" or winning_org.get("creator") != id_d1.user_id:
            raise ScenarioFailure(
                "default org did not belong to the verified account", step="step2-registry", item="default-account", code="DEFAULT_ACCOUNT_MISMATCH",
            )
        evidence["defaultAccountVerified"] = True
        assert isinstance(winning_raw, str)
        winning_uuid = winning_raw
        protected.add(winning_uuid)
        all_rows = registry_list_orgs(config.staging_issuer, u1_token, step="step2-registry")
        personal_rows = [r for r in all_rows if r.get("type") == "personal"]
        evidence["defaultCount"] = len(personal_rows)
        evidence["winningUuidValid"] = True
        if len(personal_rows) != 1 or personal_rows[0].get("id") != winning_uuid:
            raise ScenarioFailure(
                "registry did not hold exactly one winning personal org", step="step2-registry", item="defaultCount", code="DUPLICATE_DEFAULT_ORG",
            )
        if personal_rows[0].get("creator") != id_d1.user_id:
            raise ScenarioFailure(
                "canonical personal org creator did not match the verified account", step="step2-registry", item="default-account", code="DEFAULT_ACCOUNT_MISMATCH",
            )

        if fixtures is not None:
            verify_live_default_isolation(
                tracker, config, winning_uuid, protected=protected,
                list_fn=registry_list_orgs, get_default_fn=registry_get_default,
            )
            fixtures.creator_default_hidden = True
            evidence["crossAccountDefaultIsolation"] = True

        found_auth = wait_until(
            "D1 and D2 default org and active Tailnet convergence",
            lambda: find_converged_default_authority(daemon_d1, daemon_d2, winning_uuid, request_fn=daemon_request),
            lambda value: value is not None,
            timeout=90.0, step="step3-convergence", item="orgIdEqual", code="DEFAULT_ORG_DIVERGED",
        )
        evidence["orgIdEqual"] = True
        auth_slot, auth_daemon, default_org_name = found_auth
        evidence["authorityVerified"] = True
        evidence["authorityScope"] = "local"
        evidence["winningAuthoritySlot"] = auth_slot
        wait_for_authority_account_seat(
            auth_daemon, winning_uuid, id_d1.owner, {id_d1.device_id: "d1", id_d2.device_id: "d2"},
            evidence, request_fn=daemon_request,
        )
        read_org_seat_snapshot(
            auth_daemon, default_org_name, winning_uuid, id_d1.owner,
            step="step3-convergence", item=f"{auth_slot}-seat", request_fn=daemon_request,
        )
        evidence["probeD1D2"] = probe_neighbors_reachable(
            daemon_d1, daemon_d2, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-convergence", item="probe-d1-to-d2",
        )
        evidence["probeD2D1"] = probe_neighbors_reachable(
            daemon_d2, daemon_d1, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-convergence", item="probe-d2-to-d1",
        )
        evidence["defaultCleanup"] = tracker.cleanup_run_created_default(
            config.staging_issuer, config.accounts[0], [("d1", daemon_d1), ("d2", daemon_d2)],
            protected=protected, step="step4-teardown",
            mint_fn=mint_mobe_access_token, get_default_fn=_teardown_get,
            request_fn=daemon_request, expected_uuid=winning_uuid,
        )
        default_cleaned = True
        evidence["freshClaimConfigurationVerified"] = True

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict(
            "S2", "PASS",
            detail=f"defaultCount=1 orgIdEqual=true claimMode={evidence['claimMode']} "
            f"freshClaimConfigurationVerified={str(evidence['freshClaimConfigurationVerified']).lower()}",
            elapsed_seconds=elapsed,
        )
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = _segment_exception_verdict(
            "S2", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if verdict is not None:
            verdict, evidence = _finalize_reg_teardown(
                verdict, evidence, tracker=tracker, config=config, protected=protected, step="step4-teardown",
                cleanup_orgs=(), default_groups=((0, [("d1", daemon_d1), ("d2", daemon_d2)]),),
                defaults_cleaned=default_cleaned, expected_uuid=winning_uuid,
                get_default_fn=_teardown_get,
            )
        stop_daemons((daemon_d2, daemon_d1))
    assert verdict is not None
    return verdict, evidence


def run_s3(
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
    """S3: discovery for created and joined human organizations with redaction and agent exclusion."""

    _ = counter
    started = time.monotonic()
    evidence: dict[str, Any] = {"creatorAccountIndex": 0, "memberAccountIndex": 1}
    group_org = f"group-s3-{secrets.token_hex(4)}"
    child_org = f"group-s3c-{secrets.token_hex(4)}"
    agent_name = f"s3-agent-{secrets.token_hex(3)}"
    a1_listen, b1_listen, b2_listen = free_tcp_endpoint(), free_tcp_endpoint(), free_tcp_endpoint()
    daemon_a1 = IsolatedDaemon(executable, fixture_home(root, "s3-a1", "s1-a1"), "s3-a1", listen=a1_listen, tailcat_forwarding=True)
    daemon_b1 = IsolatedDaemon(executable, fixture_home(root, "s3-b1", "s1-b1"), "s3-b1", listen=b1_listen, tailcat_forwarding=True)
    daemon_b2 = IsolatedDaemon(executable, fixture_home(root, "s3-b2", "s1-b2"), "s3-b2", listen=b2_listen, tailcat_forwarding=True)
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
        id_a1 = staging_login_account(
            daemon_a1, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        id_b1 = staging_login_account(
            daemon_b1, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        if id_a1.user_id == id_b1.user_id:
            raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct")

        _start_node(daemon_a1, id_a1, a1_listen, config, derp, protected)
        _start_node(daemon_b1, id_b1, b1_listen, config, derp, protected)

        group_space_id, group_addr = create_accepting_root_org(daemon_a1, group_org, protected=protected, step="step1-setup")
        group_org = f"group-{group_space_id}"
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
        child_org = f"group-{child_space_id}"
        child_created = True

        joined_b1, _, err_b1 = join_via_org_request(daemon_b1, group_addr)
        if not joined_b1:
            raise ScenarioFailure(
                "B1 join to discovery group failed", step="step1-setup", item="b1.join", code=err_b1 or "JOIN_FAILED",
            )

        u1_token = scenario_registry_token(default_tracker, config, 0, protected=protected, mint_fn=mint_mobe_access_token)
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
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        _start_node(daemon_b2, id_b2, b2_listen, config, derp, protected)
        u2_token = scenario_registry_token(default_tracker, config, 1, protected=protected, mint_fn=mint_mobe_access_token)
        u2_rows = registry_list_orgs(config.staging_issuer, u2_token, step="step3-member-discovery")
        u2_by_id = {str(r.get("id")): r for r in u2_rows if isinstance(r.get("id"), str)}
        fixtures = active_fixture_run()
        if fixtures is not None and fixtures.creator_default_hidden is not True:
            raise PrerequisiteUnavailable("no live creator default isolation witness from S2")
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
        u2_rows_after_rm = registry_list_orgs(config.staging_issuer, u2_token, step="step4-post-removal")
        if any(r.get("id") == group_space_id for r in u2_rows_after_rm):
            raise ScenarioFailure(
                "removed group remained in U2 discovery after removal",
                step="step4-post-removal",
                item="post-removal",
                code="STALE_DISCOVERY_AFTER_REMOVAL",
            )
        evidence["postRemovalDiscoveryAbsent"] = True
        if child_created:
            cleanup_org_on_authority(daemon_a1, child_org)
            child_created = False
        if root_created:
            cleanup_org_on_authority(daemon_a1, group_org)
            root_created = False
        if default_tracker is not None:
            evidence["defaultCleanup"] = _cleanup_reg_defaults(
                default_tracker, config,
                ((0, [("a1", daemon_a1)]), (1, [("b1", daemon_b1)])),
                protected=protected, step="step5-teardown",
            )
            defaults_cleaned = True

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict("S3", "PASS", detail="discovery-and-redaction=ok", elapsed_seconds=elapsed)
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = _segment_exception_verdict(
            "S3", error, started, evidence, config=config, executable=executable, root=root,
        )
    finally:
        if verdict is not None:
            orgs_to_clean = tuple(
                pair for flag, pair in ((child_created, (daemon_a1, child_org)), (root_created, (daemon_a1, group_org))) if flag
            )
            verdict, evidence = _finalize_reg_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step="step5-teardown",
                cleanup_orgs=orgs_to_clean,
                default_groups=((0, [("a1", daemon_a1)]), (1, [("b1", daemon_b1)])),
                defaults_cleaned=defaults_cleaned,
            )
        stop_daemons((daemon_b2, daemon_b1, daemon_a1))
    assert verdict is not None
    return verdict, evidence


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
    default_tracker: RunDefaultTracker | None = None,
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
    a_listen, b_listen, c_listen = free_tcp_endpoint(), free_tcp_endpoint(), free_tcp_endpoint()
    daemon_a = IsolatedDaemon(executable, fixture_home(root, "shared-a", "s1-a1"), "shared-a", listen=a_listen, tailcat_forwarding=True)
    daemon_b = IsolatedDaemon(executable, fixture_home(root, "shared-b", "s1-b1"), "shared-b", listen=b_listen, tailcat_forwarding=True)
    daemon_c = IsolatedDaemon(executable, fixture_home(root, "shared-c", "fixture-c1"), "shared-c", listen=c_listen, tailcat_forwarding=True)
    backends: list[EchoBackend] = []
    held_conn: socket.socket | None = None
    org_created = False
    defaults_cleaned = False
    verdict: SegmentVerdict | None = None

    try:
        if default_tracker is not None:
            for acc_idx in (0, 1, 2):
                default_tracker.ensure_account_before_login(
                    config.staging_issuer, config.accounts[acc_idx], protected=protected, step="step1-prelogin",
                    mint_fn=mint_mobe_access_token, get_default_fn=registry_get_default,
                )
        id_a = staging_login_account(
            daemon_a, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        id_b = staging_login_account(
            daemon_b, profile, config.tailcat_binary, config.accounts[1],
            checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
        )
        evidence["uidsDistinct"] = id_a.user_id != id_b.user_id
        evidence["devicesDistinct"] = id_a.device_id != id_b.device_id
        if not evidence["uidsDistinct"] or not evidence["devicesDistinct"]:
            raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct")

        _start_node(daemon_a, id_a, a_listen, config, derp, protected)
        _start_node(daemon_b, id_b, b_listen, config, derp, protected)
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
        org_name = f"group-{space_id}"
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
            fixtures = active_fixture_run()
            if fixtures is not None and fixtures.creator_default_hidden is not True:
                raise PrerequisiteUnavailable("no live creator default isolation witness from S2")
            u1_token, u2_token, u3_token = (
                scenario_registry_token(default_tracker, config, index, protected=protected, mint_fn=mint_mobe_access_token)
                for index in (0, 1, 2)
            )
            u1_default_id = None
            if fixtures is None:
                def_status, def_org = registry_get_default(config.staging_issuer, u1_token, step="step3-registry")
                u1_default_id = parse_default_read_uuid(
                    def_status, def_org, step="step3-registry", item="u1.default-org", protected=protected,
                )
            evidence["crossAccountRegistryControls"] = assert_cross_account_registry_controls(
                config.staging_issuer,
                u1_token=u1_token,
                u2_token=u2_token,
                u3_token=u3_token,
                u1_default_id=u1_default_id,
                group_id=space_id,
                group_address=address,
                u2_uid=id_b.user_id,
                default_isolation_verified=fixtures is not None,
            )

        try:
            id_c = staging_login_account(
                daemon_c, profile, config.tailcat_binary, config.accounts[2],
                checked_result_fn=checked_result, protected=protected, derp=derp, keep_running=True,
            )
            if len({id_a.user_id, id_b.user_id, id_c.user_id}) != 3:
                raise PrerequisiteUnavailable("accounts[0..2] do not map to 3 distinct users")
            _start_node(daemon_c, id_c, c_listen, config, derp, protected)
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

        if org_created:
            cleanup_org_on_authority(daemon_a, org_name)
            org_created = False
        if default_tracker is not None:
            evidence["defaultCleanup"] = _cleanup_reg_defaults(
                default_tracker, config,
                ((0, [("a", daemon_a)]), (1, [("b", daemon_b)]), (2, [("c", daemon_c)])),
                protected=protected, step="step8-teardown",
            )
            defaults_cleaned = True

        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        verdict = SegmentVerdict(
            "S6", "PASS", detail="distinct-uid=ok offline-leg=ok online-leg=ok", elapsed_seconds=elapsed,
        )
    except ScenarioTimeout:
        raise
    except Exception as error:
        verdict, evidence = _segment_exception_verdict(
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
        if verdict is not None:
            verdict, evidence = _finalize_reg_teardown(
                verdict, evidence, tracker=default_tracker, config=config, protected=protected, step="step8-teardown",
                cleanup_orgs=((daemon_a, org_name),) if org_created else (),
                default_groups=((0, [("a", daemon_a)]), (1, [("b", daemon_b)]), (2, [("c", daemon_c)])),
                defaults_cleaned=defaults_cleaned,
            )
        stop_daemons((daemon_c, daemon_b, daemon_a))
    assert verdict is not None
    return verdict, evidence
