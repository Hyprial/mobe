#!/usr/bin/env python3
# Decision record (E2E-034 org network membership staging acceptance, 2026-12-11):
# - Implements the N1a, N1b, and N2 staging acceptance runner specified in
#   docs/design/org-network-staging-handoff-2026-12-11.md
#   ("执行位置与证据", "账号形态与已知限制", "N1：加入前互不可达，加入后互通",
#   "N2：退组后不可达，authority 端撤销").
# - Reuses IsolatedDaemon (_daemon_runner.py), labrelay and Tailcat sidecar
#   configuration (run-tailcat-org-invite-join.py), EchoBackend / TCP echo
#   probes (_service_grant_fixture.py), and checked_result
#   (_service_grant_runtime.py).
# - Uses the exact sweep period constant 30.0 s (cited from
#   src/mobe/core/app/application/netendpoints/forwarding.py
#   _ORG_LEAVE_INTERVAL_SECONDS) without importing product internals, giving a
#   60.0 s sweep window for N2 steps 3 and 7.
# - Every "must be unreachable" probe uses the same org.fetch(requestMode=
#   "neighbors") form with fresh random publisher nonces that is also proven to
#   succeed post-join; pre-join holds for 10.0 s with every answer clean, and
#   post-leave requires 3 consecutive clean answers. Post-join N1b and N2
#   additionally verify brand-new per-challenge TCP streams and a held TCP
#   connection via network.expose + service.grant + service.connect.
# - N2 runs the mandatory authority-offline catch-up leg first (steps 1-3,
#   with B remaining online as the OrgFS peer carrying C's leave record) and
#   the authority-online leg second (steps 4-7, with held connection closure).
#   N2 member-to-member pre-probes (B->C, C->B) use MEMBER_PROBE_WINDOW_SECONDS
#   (60 s sidecar roster refresh + 30 s probe window), while forwarding slot
#   positive controls run per pair (probeControlPairAB/AC/BC) via
#   _org_network_membership_control.py.
# - Every segment and main() catch foreign exceptions so raw subprocess
#   stdout/stderr or tracebacks never reach logs; each unexpected-error
#   handler attaches redacted detail tokens (errno=, role= for OSError, plus
#   where= and optional at= carrying tb_lineno) formatted by
#   _org_network_membership_unexpected.py to both the RESULT line and the
#   evidence detail field without printing paths. ScenarioTimeout unwinds
#   through segments so completed verdicts are preserved and unfinished
#   segments become FAIL OVERALL_TIMEOUT.
# - Uses a plain tempfile.TemporaryDirectory under short_temp_root() rather
#   than scenario_tempdir / preserve_failure_state: disposable homes hold
#   staging credentials and must be deleted on every exit path (including
#   ScenarioTimeout and unexpected errors), no unredacted daemon-launch.log is
#   preserved, and no skipped file paths are printed; failed runs are diagnosed
#   from the RESULT lines and the filtered e2e-034-evidence-*.json artifact.
# - Never references any IMAP secret; never prints or writes usernames,
#   emails (not even the local part), passwords, codes, invite links, tokens,
#   private keys, raw status output, or unfiltered logs.
"""E2E-034: org network membership and leave cutoff staging acceptance (N1a, N1b, N2)."""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (  # noqa: E402
    IsolatedDaemon,
    artifacts_root,
    free_tcp_endpoint,
    mobe_executable,
    short_temp_root,
)
from _org_network_membership_auth import (  # noqa: E402
    PreconditionConfig,
    PrerequisiteUnavailable,
    ScenarioFailure,
    SegmentVerdict,
    approve_device_code as approve_device_code,
    assert_authority_member_active_control,
    assert_joined_membership_control,
    blocked_for_prerequisite,
    classify_n1a_join_error,
    compute_exit_code,
    extract_peer_derived_keys,
    format_result_line,
    inspect_local_membership_state as inspect_local_membership_state,
    read_authority_member_state as read_authority_member_state,
    redact_structure,
    staging_login_account,
    unexpected_error_code,
    validate_preconditions,
)
from _org_network_membership_control import assert_pair_slot_control  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    AUTHORITY_SWEEP_PERIOD_SECONDS,
    MEMBER_PROBE_WINDOW_SECONDS,
    PROBE_WINDOW_SECONDS,
    SWEEP_WINDOW_SECONDS,
    TAILCAT,
    ProbeCounter,
    ScenarioTimeout,
    assert_no_peer_state,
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
    leave_record_present as leave_record_present,
    probe_neighbors_reachable,
    probe_neighbors_unreachable,
    stop_daemons,
    wait_authority_revoked_and_leave_deleted,
    wait_leave_record_present,
    wait_until,
)
from _org_network_membership_unexpected import (  # noqa: E402
    PathContext,
    format_unexpected_error_detail,
)
from _service_grant_fixture import (  # noqa: E402
    EchoBackend,
    echo_outcome,
    open_echo,
    probe_echo,
)
from _service_grant_runtime import checked_result  # noqa: E402
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE  # noqa: E402
from mobe.daemon import NetworkProfile  # noqa: E402

SCENARIO = "E2E-034"
OVERALL_TIMEOUT_SECONDS = 1200

_daemon_request = daemon_request
_leave_preview_and_confirm = leave_preview_and_confirm
_run_context: dict[str, Path] = {}


def _build_path_context(
    *,
    config: PreconditionConfig | None = None,
    executable: Path | None = None,
    run_root: Path | None = None,
) -> PathContext:
    sidecar = config.tailcat_binary if config is not None else (os.environ.get("MOBE_TAILCAT_BINARY", "").strip() or None)
    labrelay = config.labrelay_binary if config is not None else (os.environ.get("MOBE_TAILCAT_LABRELAY", "").strip() or None)
    evidence_dir = os.environ.get("MOBE_E2E_ARTIFACTS", "").strip() or None
    return PathContext(
        sidecar_binary=sidecar,
        labrelay_binary=labrelay,
        mobe_binary=executable,
        evidence_dir=evidence_dir,
        run_root=run_root,
    )


def _git_sha() -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        sha = completed.stdout.strip()
        if len(sha) == 40:
            return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _run_n1a(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
) -> tuple[SegmentVerdict, dict[str, Any]]:
    started = time.monotonic()
    evidence: dict[str, Any] = {"accountIndex": 0}
    org_name = f"group-n1a-{secrets.token_hex(4)}"
    a_listen = free_tcp_endpoint()
    b_listen = free_tcp_endpoint()
    daemon_a = IsolatedDaemon(executable, root / "n1a-a", "n1a-a", listen=a_listen, tailcat_forwarding=True)
    daemon_b = IsolatedDaemon(executable, root / "n1a-b", "n1a-b", listen=b_listen, tailcat_forwarding=True)
    org_created = False
    try:
        id_a = staging_login_account(
            daemon_a, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected,
        )
        id_b = staging_login_account(
            daemon_b, profile, config.tailcat_binary, config.accounts[0],
            checked_result_fn=checked_result, protected=protected,
        )
        uid_equal = id_a.user_id == id_b.user_id
        device_differs = id_a.device_id != id_b.device_id
        evidence["uidEqual"] = uid_equal
        evidence["deviceIdDiffers"] = device_differs
        if not uid_equal or not device_differs:
            raise ScenarioFailure(
                "same-account devices did not produce equal uid and differing device id",
                step="step1-identity",
                item="uidEqual/deviceIdDiffers",
                code="IDENTITY_INVARIANT_FAILED",
            )
        configure_and_start_daemon(
            daemon_a, id_a, listen=a_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        configure_and_start_daemon(
            daemon_b, id_b, listen=b_listen, binary=config.tailcat_binary,
            derp=derp, issuer=config.staging_issuer, protected=protected,
        )
        evidence["preJoinStateA"] = assert_no_peer_state(daemon_a, step="step1-prejoin", item="device-a")
        evidence["preJoinStateB"] = assert_no_peer_state(daemon_b, step="step1-prejoin", item="device-b")
        evidence["preJoinProbeAB"] = probe_neighbors_unreachable(
            daemon_a, daemon_b, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-a-to-b",
        )
        evidence["preJoinProbeBA"] = probe_neighbors_unreachable(
            daemon_b, daemon_a, counter, window_seconds=PROBE_WINDOW_SECONDS,
            step="step1-prejoin", item="probe-b-to-a",
        )

        _, address = create_accepting_root_org(daemon_a, org_name, protected=protected, step="step2-join")
        org_created = True
        joined, _, err_code = join_via_org_request(daemon_b, address)
        if not joined:
            verdict = classify_n1a_join_error(err_code or "UNCLASSIFIED")
            evidence["joinCode"] = verdict.code
            evidence["verdict"] = verdict.status
            evidence["elapsedSeconds"] = elapsed_since(started)
            return SegmentVerdict(
                segment=verdict.segment,
                status=verdict.status,
                step=verdict.step,
                item=verdict.item,
                code=verdict.code,
                detail=verdict.detail,
                elapsed_seconds=evidence["elapsedSeconds"],
            ), evidence

        evidence["postJoinProbeAB"] = probe_neighbors_reachable(
            daemon_a, daemon_b, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-postjoin", item="probe-a-to-b",
        )
        evidence["postJoinProbeBA"] = probe_neighbors_reachable(
            daemon_b, daemon_a, counter, timeout=PROBE_WINDOW_SECONDS,
            step="step3-postjoin", item="probe-b-to-a",
        )
        elapsed = elapsed_since(started)
        evidence["verdict"] = "PASS"
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict(
            "N1a", "PASS", detail="uidEqual=true deviceIdDiffers=true", elapsed_seconds=elapsed,
        ), evidence
    except ScenarioTimeout:
        raise
    except PrerequisiteUnavailable as error:
        elapsed = elapsed_since(started)
        blocked_item = error.item or "login"
        evidence["verdict"] = "BLOCKED"
        evidence["failedItem"] = blocked_item
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict(
            "N1a", "BLOCKED", step="precondition", item=blocked_item, detail=str(error), elapsed_seconds=elapsed,
        ), evidence
    except ScenarioFailure as error:
        elapsed = elapsed_since(started)
        evidence["verdict"] = "FAIL"
        evidence["failedStep"] = error.step
        evidence["failedItem"] = error.item
        evidence["code"] = error.code
        if error.detail:
            evidence["detail"] = error.detail
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict(
            "N1a", "FAIL", step=error.step, item=error.item, code=error.code,
            detail=error.detail, elapsed_seconds=elapsed,
        ), evidence
    except Exception as error:
        elapsed = elapsed_since(started)
        code = unexpected_error_code(error)
        detail = format_unexpected_error_detail(
            error,
            _build_path_context(config=config, executable=executable, run_root=root),
        )
        evidence["verdict"] = "FAIL"
        evidence["failedStep"] = "execution"
        evidence["failedItem"] = "unexpected"
        evidence["code"] = code
        evidence["detail"] = detail
        evidence["elapsedSeconds"] = elapsed
        return SegmentVerdict(
            "N1a", "FAIL", step="execution", item="unexpected", code=code,
            detail=detail, elapsed_seconds=elapsed,
        ), evidence
    finally:
        if org_created:
            cleanup_org_on_authority(daemon_a, org_name)
        stop_daemons((daemon_b, daemon_a))


def _run_n1b_and_n2(
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    *,
    completed_verdicts: dict[str, SegmentVerdict] | None = None,
    live_evidence: dict[str, Any] | None = None,
) -> tuple[SegmentVerdict, SegmentVerdict, dict[str, Any], dict[str, Any]]:
    n1b_started = time.monotonic()
    n1b_evidence: dict[str, Any] = {"authorityAccountIndex": 0, "memberAccountIndex": 1}
    n2_evidence: dict[str, Any] = {
        "authorityAccountIndex": 0,
        "onlineMemberAccountIndex": 1,
        "offlineLeaverAccountIndex": 2,
        "sweepPeriodSeconds": AUTHORITY_SWEEP_PERIOD_SECONDS,
        "sweepWindowSeconds": SWEEP_WINDOW_SECONDS,
    }
    org_name = f"group-n1b-{secrets.token_hex(4)}"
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
        try:
            id_a = staging_login_account(
                daemon_a, profile, config.tailcat_binary, config.accounts[0],
                checked_result_fn=checked_result, protected=protected,
            )
            id_b = staging_login_account(
                daemon_b, profile, config.tailcat_binary, config.accounts[1],
                checked_result_fn=checked_result, protected=protected,
            )
            n1b_evidence["uidsDistinct"] = id_a.user_id != id_b.user_id
            n1b_evidence["devicesDistinct"] = id_a.device_id != id_b.device_id
            if not n1b_evidence["uidsDistinct"] or not n1b_evidence["devicesDistinct"]:
                raise PrerequisiteUnavailable("accounts[0] and accounts[1] are not distinct")

            configure_and_start_daemon(
                daemon_a, id_a, listen=a_listen, binary=config.tailcat_binary,
                derp=derp, issuer=config.staging_issuer, protected=protected,
            )
            configure_and_start_daemon(
                daemon_b, id_b, listen=b_listen, binary=config.tailcat_binary,
                derp=derp, issuer=config.staging_issuer, protected=protected,
            )
            n1b_evidence["preJoinStateA"] = assert_no_peer_state(daemon_a, step="step1-prejoin", item="device-a")
            n1b_evidence["preJoinStateB"] = assert_no_peer_state(daemon_b, step="step1-prejoin", item="device-b")
            n1b_evidence["preJoinProbeAB"] = probe_neighbors_unreachable(
                daemon_a, daemon_b, counter, window_seconds=PROBE_WINDOW_SECONDS,
                step="step1-prejoin", item="probe-a-to-b",
            )
            n1b_evidence["preJoinProbeBA"] = probe_neighbors_unreachable(
                daemon_b, daemon_a, counter, window_seconds=PROBE_WINDOW_SECONDS,
                step="step1-prejoin", item="probe-b-to-a",
            )

            space_id, address = create_accepting_root_org(
                daemon_a, org_name, protected=protected, step="step2-join",
            )
            org_created = True
            joined_b, _, err_b = join_via_org_request(daemon_b, address)
            if not joined_b:
                raise ScenarioFailure(
                    "B join via org.request failed",
                    step="step2-join",
                    item="org.request",
                    code=err_b or "JOIN_FAILED",
                )

            n1b_evidence["postJoinNeighborsAB"] = probe_neighbors_reachable(
                daemon_a, daemon_b, counter, timeout=PROBE_WINDOW_SECONDS,
                step="step3-postjoin", item="neighbors-a-to-b",
            )
            n1b_evidence["postJoinNeighborsBA"] = probe_neighbors_reachable(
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
            n1b_evidence["postJoinTcpBidirectional"] = True
            b_keys_on_a = extract_peer_derived_keys(daemon_a.root / "home", space_id, id_b.device_id)
            a_keys_on_b = extract_peer_derived_keys(daemon_b.root / "home", space_id, id_a.device_id)
            ps_a = daemon_a.ps()
            ps_b = daemon_b.ps()
            n1b_evidence["probeControlA"] = assert_joined_membership_control(
                daemon_a.root / "home",
                ps_a,
                space_id=space_id,
                registered_peer_device_id=id_b.device_id,
                registered_peer_derived_keys=b_keys_on_a,
            )
            n1b_evidence["probeControlB"] = assert_joined_membership_control(
                daemon_b.root / "home",
                ps_b,
                space_id=space_id,
                registered_peer_device_id=id_a.device_id,
                registered_peer_derived_keys=a_keys_on_b,
            )
            n1b_evidence["probeControlPairAB"] = assert_pair_slot_control(
                ps_a, id_a.device_id, ps_b, id_b.device_id,
            )
            n1b_elapsed = elapsed_since(n1b_started)
            n1b_evidence["verdict"] = "PASS"
            n1b_evidence["elapsedSeconds"] = n1b_elapsed
            n1b_verdict = SegmentVerdict("N1b", "PASS", detail="bidirectional=ok", elapsed_seconds=n1b_elapsed)
            if completed_verdicts is not None:
                completed_verdicts["N1b"] = n1b_verdict
            if live_evidence is not None:
                live_evidence["N1b"] = n1b_evidence
        except ScenarioTimeout:
            raise
        except PrerequisiteUnavailable as error:
            n1b_elapsed = elapsed_since(n1b_started)
            blocked_item = error.item or "login"
            n1b_evidence["verdict"] = "BLOCKED"
            n1b_evidence["failedItem"] = blocked_item
            n1b_evidence["elapsedSeconds"] = n1b_elapsed
            n1b_verdict = SegmentVerdict(
                "N1b", "BLOCKED", step="precondition", item=blocked_item, detail=str(error), elapsed_seconds=n1b_elapsed,
            )
            n2_verdict = blocked_for_prerequisite("N2", "N1b")
            n2_evidence["verdict"] = "BLOCKED"
            return n1b_verdict, n2_verdict, n1b_evidence, n2_evidence
        except ScenarioFailure as error:
            n1b_elapsed = elapsed_since(n1b_started)
            n1b_evidence["verdict"] = "FAIL"
            n1b_evidence["failedStep"] = error.step
            n1b_evidence["failedItem"] = error.item
            n1b_evidence["code"] = error.code
            if error.detail:
                n1b_evidence["detail"] = error.detail
            n1b_evidence["elapsedSeconds"] = n1b_elapsed
            n1b_verdict = SegmentVerdict(
                "N1b", "FAIL", step=error.step, item=error.item, code=error.code,
                detail=error.detail, elapsed_seconds=n1b_elapsed,
            )
            n2_verdict = blocked_for_prerequisite("N2", "N1b")
            n2_evidence["verdict"] = "BLOCKED"
            return n1b_verdict, n2_verdict, n1b_evidence, n2_evidence
        except Exception as error:
            n1b_elapsed = elapsed_since(n1b_started)
            code = unexpected_error_code(error)
            detail = format_unexpected_error_detail(
                error,
                _build_path_context(config=config, executable=executable, run_root=root),
            )
            n1b_evidence["verdict"] = "FAIL"
            n1b_evidence["failedStep"] = "execution"
            n1b_evidence["failedItem"] = "unexpected"
            n1b_evidence["code"] = code
            n1b_evidence["detail"] = detail
            n1b_evidence["elapsedSeconds"] = n1b_elapsed
            n1b_verdict = SegmentVerdict(
                "N1b", "FAIL", step="execution", item="unexpected", code=code,
                detail=detail, elapsed_seconds=n1b_elapsed,
            )
            n2_verdict = blocked_for_prerequisite("N2", "N1b")
            n2_evidence["verdict"] = "BLOCKED"
            return n1b_verdict, n2_verdict, n1b_evidence, n2_evidence

        n2_started = time.monotonic()
        try:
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
                    orgs_list = daemon_request(d_node, "org.list", {}).get("orgs")
                    if not isinstance(orgs_list, list) or len(orgs_list) != 1:
                        raise PrerequisiteUnavailable(f"node {label} has unexpected extra orgs")
                a_keys_on_c = extract_peer_derived_keys(daemon_c.root / "home", space_id, id_a.device_id)
                ps_a_n2 = daemon_a.ps()
                ps_b_n2 = daemon_b.ps()
                ps_c_n2 = daemon_c.ps()
                n2_evidence["probeControlC"] = assert_joined_membership_control(
                    daemon_c.root / "home",
                    ps_c_n2,
                    space_id=space_id,
                    registered_peer_device_id=id_a.device_id,
                    registered_peer_derived_keys=a_keys_on_c,
                )
                n2_evidence["probeControlPairAC"] = assert_pair_slot_control(
                    ps_a_n2, id_a.device_id, ps_c_n2, id_c.device_id,
                )
                n2_evidence["probeControlPairBC"] = assert_pair_slot_control(
                    ps_b_n2, id_b.device_id, ps_c_n2, id_c.device_id,
                )
                n2_evidence["probeControlAuthorityC"] = assert_authority_member_active_control(
                    daemon_a.root / "home", space_id, id_c.device_id,
                )
            except ScenarioTimeout:
                raise
            except ScenarioFailure as pre_err:
                suffix = f" {pre_err.detail}" if pre_err.detail else ""
                raise PrerequisiteUnavailable(
                    f"precondition {pre_err.item} failed ({pre_err.code}){suffix}"
                ) from pre_err

            n2_evidence["preconditionsMet"] = True

            daemon_a.stop()
            daemon_a.wait_stopped()
            n2_evidence["step1OfflineLeaveC"] = leave_preview_and_confirm(
                daemon_c, org_name, step="step1-offline-leave-c",
            )
            n2_evidence["step1LeaveRecordOnB"] = wait_leave_record_present(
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
            n2_evidence["step2RestartC"] = assert_post_restart_detached(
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
            n2_evidence["step3AuthoritySweepC"] = wait_authority_revoked_and_leave_deleted(
                daemon_a, space_id, id_c.device_id, id_c.owner,
                step="step3-sweep-c", item="authority-revoke-c",
            )
            n2_evidence["offlineLegCompleted"] = True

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

            n2_evidence["probeControlAuthorityB"] = assert_authority_member_active_control(
                daemon_a.root / "home", space_id, id_b.device_id,
            )
            n2_evidence["step4OnlineLeaveB"] = leave_preview_and_confirm(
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
            n2_evidence["step5Cutoff"] = {
                "heldConnectionClosed": True,
                "heldClosureSeconds": elapsed_since(held_closed_started),
                "freshTcpOutcome": fresh_tcp,
                "probeAB": unreach_ab,
                "probeBA": unreach_ba,
            }

            daemon_b.stop()
            daemon_b.wait_stopped()
            daemon_b.start()
            n2_evidence["step6RestartB"] = assert_post_restart_detached(
                daemon_b, space_id, id_a.device_id, a_keys_on_b, step="step6-restart-b", item="device-b",
            )

            n2_evidence["step7AuthoritySweepB"] = wait_authority_revoked_and_leave_deleted(
                daemon_a, space_id, id_b.device_id, id_b.owner,
                step="step7-sweep-b", item="authority-revoke-b",
            )

            if n2_evidence.get("offlineLegCompleted") is not True:
                raise ScenarioFailure(
                    "mandatory authority-offline leg did not complete",
                    step="step1-3-offline-leg",
                    item="offlineLegCompleted",
                    code="OFFLINE_LEG_MISSING",
                )

            n2_elapsed = elapsed_since(n2_started)
            n2_evidence["verdict"] = "PASS"
            n2_evidence["elapsedSeconds"] = n2_elapsed
            n2_verdict = SegmentVerdict(
                "N2", "PASS", detail="offline-leg=ok online-leg=ok", elapsed_seconds=n2_elapsed,
            )
            return n1b_verdict, n2_verdict, n1b_evidence, n2_evidence
        except ScenarioTimeout:
            raise
        except PrerequisiteUnavailable as error:
            n2_elapsed = elapsed_since(n2_started)
            blocked_item = error.item or "setup"
            n2_evidence["verdict"] = "BLOCKED"
            n2_evidence["failedItem"] = blocked_item
            n2_evidence["elapsedSeconds"] = n2_elapsed
            return (
                n1b_verdict,
                SegmentVerdict(
                    "N2", "BLOCKED", step="precondition", item=blocked_item,
                    detail=str(error), elapsed_seconds=n2_elapsed,
                ),
                n1b_evidence,
                n2_evidence,
            )
        except ScenarioFailure as error:
            n2_elapsed = elapsed_since(n2_started)
            n2_evidence["verdict"] = "FAIL"
            n2_evidence["failedStep"] = error.step
            n2_evidence["failedItem"] = error.item
            n2_evidence["code"] = error.code
            if error.detail:
                n2_evidence["detail"] = error.detail
            n2_evidence["elapsedSeconds"] = n2_elapsed
            return (
                n1b_verdict,
                SegmentVerdict(
                    "N2", "FAIL", step=error.step, item=error.item,
                    code=error.code, detail=error.detail, elapsed_seconds=n2_elapsed,
                ),
                n1b_evidence,
                n2_evidence,
            )
        except Exception as error:
            n2_elapsed = elapsed_since(n2_started)
            code = unexpected_error_code(error)
            detail = format_unexpected_error_detail(
                error,
                _build_path_context(config=config, executable=executable, run_root=root),
            )
            n2_evidence["verdict"] = "FAIL"
            n2_evidence["failedStep"] = "execution"
            n2_evidence["failedItem"] = "unexpected"
            n2_evidence["code"] = code
            n2_evidence["detail"] = detail
            n2_evidence["elapsedSeconds"] = n2_elapsed
            return (
                n1b_verdict,
                SegmentVerdict(
                    "N2", "FAIL", step="execution", item="unexpected",
                    code=code, detail=detail, elapsed_seconds=n2_elapsed,
                ),
                n1b_evidence,
                n2_evidence,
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


def _execute_staging(
    config: PreconditionConfig,
) -> tuple[list[SegmentVerdict], dict[str, Any], set[str]]:
    executable = mobe_executable()
    _run_context["executable"] = executable
    profile = NetworkProfile(org="e2e-034", issuer=config.staging_issuer, client_id=CLIENT_AUDIENCE)
    protected: set[str] = set(config.secret_literals())
    labrelay, derp = TAILCAT["_start_labrelay"](config.labrelay_binary)
    counter = ProbeCounter()
    evidence: dict[str, Any] = {
        "scenario": SCENARIO,
        "sha": _git_sha(),
        "sweepPeriodSeconds": AUTHORITY_SWEEP_PERIOD_SECONDS,
        "sweepWindowSeconds": SWEEP_WINDOW_SECONDS,
    }
    completed: dict[str, SegmentVerdict] = {}
    try:
        with tempfile.TemporaryDirectory(
            prefix=f"mobe-{SCENARIO.lower()}-",
            dir=short_temp_root(),
        ) as temporary:
            root = Path(temporary)
            _run_context["run_root"] = root
            v_n1a, ev_n1a = _run_n1a(root, executable, config, profile, derp, counter, protected)
            completed["N1a"] = v_n1a
            evidence["N1a"] = ev_n1a
            v_n1b, v_n2, ev_n1b, ev_n2 = _run_n1b_and_n2(
                root,
                executable,
                config,
                profile,
                derp,
                counter,
                protected,
                completed_verdicts=completed,
                live_evidence=evidence,
            )
        completed["N1b"] = v_n1b
        completed["N2"] = v_n2
        evidence["N1b"] = ev_n1b
        evidence["N2"] = ev_n2
        return [v_n1a, v_n1b, v_n2], redact_structure(evidence, protected), protected
    except ScenarioTimeout as timeout_err:
        timeout_err.completed_verdicts = dict(completed)  # type: ignore[attr-defined]
        timeout_err.partial_evidence = redact_structure(evidence, protected)  # type: ignore[attr-defined]
        timeout_err.extra_protected = set(protected)  # type: ignore[attr-defined]
        raise
    finally:
        TAILCAT["_stop_labrelay"](labrelay)


def _write_evidence(evidence: Mapping[str, Any], forbidden: Sequence[str]) -> Path | None:
    try:
        target = artifacts_root()
        target.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = target / f"e2e-034-evidence-{stamp}.json"
        sanitized = redact_structure(dict(evidence), forbidden)
        path.write_text(json.dumps(sanitized, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return path
    except OSError:
        return None


def _with_deadline(seconds: int, body: Callable[[], int]) -> int:
    def expired(_signum: int, _frame: object) -> None:
        raise ScenarioTimeout(
            f"{SCENARIO} exceeded its {seconds}s overall deadline",
            step="deadline",
            item="overall",
            code="OVERALL_TIMEOUT",
        )

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)
    try:
        return body()
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def main(argv: Sequence[str] | None = None) -> int:
    """Validate staging preconditions, run N1a/N1b/N2, emit three RESULT lines and evidence."""

    _ = argv
    forbidden: list[str] = []
    raw_accounts = os.environ.get("MOBE_STAGING_ACCOUNTS_JSON", "")
    if raw_accounts:
        try:
            parsed = json.loads(raw_accounts)
            if isinstance(parsed, dict) and isinstance(parsed.get("accounts"), list):
                for entry in parsed["accounts"]:
                    if isinstance(entry, dict):
                        for key in ("email", "password", "username"):
                            val = entry.get(key)
                            if isinstance(val, str) and val:
                                forbidden.append(val)
                                if key == "email" and "@" in val:
                                    local, _, domain = val.partition("@")
                                    if local:
                                        forbidden.append(local)
                                    if domain:
                                        forbidden.append(domain)
        except ValueError:
            pass

    validated_config: PreconditionConfig | None = None
    _run_context.clear()
    try:
        try:
            config = validate_preconditions(os.environ)
        except PrerequisiteUnavailable as error:
            reason = str(error)
            verdicts = [
                SegmentVerdict(seg, "BLOCKED", step="precondition", item="startup", detail=reason)
                for seg in ("N1a", "N1b", "N2")
            ]
            for verdict in verdicts:
                print(format_result_line(verdict, forbidden=forbidden), flush=True)
            _write_evidence(
                {
                    "scenario": SCENARIO,
                    "sha": _git_sha(),
                    "preconditionBlocked": reason,
                    "verdicts": {v.segment: v.status for v in verdicts},
                },
                forbidden,
            )
            return 3

        validated_config = config
        forbidden.extend(config.secret_literals())

        def _run_bounded() -> int:
            outcome = _execute_staging(config)
            if len(outcome) == 3:
                verdicts, evidence, extra_protected = outcome
                forbidden.extend(extra_protected)
            else:
                verdicts, evidence = outcome
            sanitized_evidence = redact_structure(evidence, forbidden)
            for verdict in verdicts:
                print(format_result_line(verdict, forbidden=forbidden), flush=True)
            _write_evidence(sanitized_evidence, forbidden)
            return compute_exit_code(verdicts)

        try:
            return _with_deadline(OVERALL_TIMEOUT_SECONDS, _run_bounded)
        except ScenarioTimeout as error:
            completed_map = getattr(error, "completed_verdicts", {})
            extra = getattr(error, "extra_protected", ())
            forbidden.extend(extra)
            partial = getattr(error, "partial_evidence", {})
            verdicts = [
                completed_map[seg]
                if isinstance(completed_map, Mapping) and seg in completed_map
                else SegmentVerdict(
                    seg, "FAIL", step=error.step, item=error.item,
                    code=error.code, detail=error.detail,
                )
                for seg in ("N1a", "N1b", "N2")
            ]
            for verdict in verdicts:
                print(format_result_line(verdict, forbidden=forbidden), flush=True)
            timeout_evidence: dict[str, Any] = dict(partial) if isinstance(partial, Mapping) else {}
            timeout_evidence["scenario"] = SCENARIO
            timeout_evidence["sha"] = _git_sha()
            timeout_evidence["timeout"] = error.code
            timeout_evidence["verdicts"] = {v.segment: v.status for v in verdicts}
            _write_evidence(timeout_evidence, forbidden)
            return 1
    except Exception as error:
        code = unexpected_error_code(error)
        detail = format_unexpected_error_detail(
            error,
            _build_path_context(
                config=validated_config,
                executable=_run_context.get("executable"),
                run_root=_run_context.get("run_root"),
            ),
        )
        verdicts = [
            SegmentVerdict(seg, "FAIL", step="execution", item="unexpected", code=code, detail=detail)
            for seg in ("N1a", "N1b", "N2")
        ]
        for verdict in verdicts:
            print(format_result_line(verdict, forbidden=forbidden), flush=True)
        _write_evidence(
            {
                "scenario": SCENARIO,
                "sha": _git_sha(),
                "unexpectedErrorCode": code,
                "detail": detail,
                "verdicts": {v.segment: v.status for v in verdicts},
            },
            forbidden,
        )
        return 1
    finally:
        _run_context.clear()


if __name__ == "__main__":
    raise SystemExit(main())
