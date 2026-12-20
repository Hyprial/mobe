#!/usr/bin/env python3
# Decision record (E2E-034 F2 org network staging acceptance, 2026-12-14):
# - Implements the six F2 unattended staging acceptance segments (S1..S6):
#   S1 same-UID distinct-device root + inherited-child join for owner U1 and
#   non-owner U2 with per-home baseline network sets and unchanged seat/role
#   (MEMBER_CONFLICT is now a hard FAIL; the temporary FAIL(KP-365) / revisit=P6
#   exemption is removed), S2 fresh-claim versus shared-default reuse with
#   actual registry status checkpoints and reservation preservation, S3 created/human-member discovery
#   with creator=null redaction and agent exclusion, S4 UUID group locator and
#   synthetic mobe-org:v1 refusal control, S5 removal before and during
#   redemption (child preserving root, root revoking all member devices, bounded
#   retry on MEMBERSHIP_SIDECAR_TIMEOUT), and S6 preserved distinct-account N1b
#   and mandatory authority-offline then authority-online N2 controls plus
#   independent cross-account registry authorization controls.
# - Reuses IsolatedDaemon (_daemon_runner.py), labrelay and Tailcat sidecar
#   configuration (run-tailcat-org-invite-join.py), EchoBackend / TCP echo
#   probes (_service_grant_fixture.py), and checked_result
#   (_service_grant_runtime.py).
# - Uses the exact sweep period constant 30.0 s (cited from
#   src/mobe/core/app/application/netendpoints/forwarding.py
#   _ORG_LEAVE_INTERVAL_SECONDS) without importing product internals, giving a
#   60.0 s sweep window for authority revocation sweeps.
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
#   emails (not even the local part), passwords, codes, invite links,
#   mobe-org:v1/v2 locators, tokens, private keys, raw status output, or
#   unfiltered logs.
"""E2E-034: F2 org network membership, registry, locator, and removal staging acceptance (S1..S6)."""

from __future__ import annotations

import inspect
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (  # noqa: E402
    IsolatedDaemon as IsolatedDaemon,
    artifacts_root,
    free_tcp_endpoint as free_tcp_endpoint,
    mobe_executable,
    short_temp_root,
)
from _org_network_membership_auth import (  # noqa: E402
    SEGMENT_NAMES,
    PreconditionConfig,
    PrerequisiteUnavailable,
    RegistryFatalFailure,
    ScenarioFailure as ScenarioFailure,
    SegmentVerdict,
    approve_device_code as approve_device_code,
    assert_authority_member_active_control as assert_authority_member_active_control,
    assert_joined_membership_control as assert_joined_membership_control,
    blocked_for_prerequisite as blocked_for_prerequisite,
    classify_s1_join_error as classify_s1_join_error,
    compute_exit_code,
    extract_peer_derived_keys as extract_peer_derived_keys,
    format_result_line,
    inspect_local_membership_state as inspect_local_membership_state,
    read_authority_member_state as read_authority_member_state,
    redact_structure,
    staging_login_account as staging_login_account,
    unexpected_error_code,
    validate_preconditions,
)
from _org_network_membership_control import assert_pair_slot_control as assert_pair_slot_control  # noqa: E402
from _org_network_membership_device_start import configure_and_start_daemon as configure_and_start_daemon  # noqa: E402
from _org_network_membership_fixtures import active_fixture_run, staging_fixture_run  # noqa: E402
from _org_network_membership_probes import (  # noqa: E402
    AUTHORITY_SWEEP_PERIOD_SECONDS,
    MEMBER_PROBE_WINDOW_SECONDS as MEMBER_PROBE_WINDOW_SECONDS,
    PROBE_WINDOW_SECONDS as PROBE_WINDOW_SECONDS,
    SWEEP_WINDOW_SECONDS,
    TAILCAT,
    ProbeCounter,
    ScenarioTimeout,
    assert_no_peer_state as assert_no_peer_state,
    assert_post_restart_detached as assert_post_restart_detached,
    cleanup_org_on_authority as cleanup_org_on_authority,
    create_accepting_root_org as create_accepting_root_org,
    daemon_request,
    elapsed_since as elapsed_since,
    expose_and_connect_echo as expose_and_connect_echo,
    held_connection_closed_outcome as held_connection_closed_outcome,
    join_via_org_request as join_via_org_request,
    leave_preview_and_confirm,
    leave_record_present as leave_record_present,
    probe_neighbors_reachable as probe_neighbors_reachable,
    probe_neighbors_unreachable as probe_neighbors_unreachable,
    stop_daemons as stop_daemons,
    wait_authority_revoked_and_leave_deleted as wait_authority_revoked_and_leave_deleted,
    wait_leave_record_present as wait_leave_record_present,
    wait_until as wait_until,
)
from _org_network_membership_agent_run import (  # noqa: E402
    run_s7,
    run_s8,
    run_s9,
    run_s10,
)
from _org_network_membership_registry import (  # noqa: E402
    RunDefaultTracker,
    _promote_teardown_fatal,
    mint_mobe_access_token,
    parse_default_read_uuid,
    registry_get_default,
)
from _org_network_membership_defaults import (  # noqa: E402
    find_verified_default_authority,
    prepare_staging_defaults,
    verify_final_defaults,
)
from _org_network_membership_segments_core import (  # noqa: E402
    run_s1,
    run_s4,
    run_s5,
    segment_exception_verdict,
)
from _org_network_membership_segments_registry import (  # noqa: E402
    run_s2,
    run_s3,
    run_s6,
)
from _org_network_membership_unexpected import (  # noqa: E402
    PathContext,
    format_unexpected_error_detail,
)
from _service_grant_fixture import (  # noqa: E402
    EchoBackend as EchoBackend,
    echo_outcome as echo_outcome,
    open_echo as open_echo,
    probe_echo as probe_echo,
)
from _service_grant_runtime import checked_result as checked_result  # noqa: E402
from mobe.core.domain.cells.kinds.org.interface import CLIENT_AUDIENCE  # noqa: E402
from mobe.core.app.configuration.network_profile import NetworkProfile  # noqa: E402

SCENARIO = "E2E-034"
OVERALL_TIMEOUT_SECONDS = 1800
EXECUTION_ORDER = ("S2", "S1", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10")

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


def _run_s1(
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
    return run_s1(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s2(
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
    return run_s2(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s3(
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
    return run_s3(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _prepare_third_account_device(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], protected: set[str], tracker: RunDefaultTracker,
) -> dict[str, Any]:
    step = "fixture-account2"
    account = config.accounts[2]
    listen = free_tcp_endpoint()
    daemon = IsolatedDaemon(executable, root / "fixture-c1", "fixture-c1", listen=listen, tailcat_forwarding=True)
    candidates = [("c1", daemon)]
    token = tracker.token_for(config.staging_issuer, account, protected=protected, mint_fn=mint_mobe_access_token)
    tracker.ensure_account_before_login(config.staging_issuer, account, protected=protected, step=step)

    def visible_default() -> tuple[str, Any, str] | None:
        status, row = registry_get_default(config.staging_issuer, token, step=step)
        space_id = parse_default_read_uuid(status, row, step=step, item="default-org", protected=protected)
        return find_verified_default_authority(candidates, space_id, request_fn=daemon_request) if space_id else None

    try:
        try:
            identity = staging_login_account(
                daemon, profile, config.tailcat_binary, account, checked_result_fn=checked_result,
                protected=protected, derp=derp, keep_running=True,
            )
            configure_and_start_daemon(
                daemon, identity, listen=listen, binary=config.tailcat_binary,
                derp=derp, issuer=config.staging_issuer, protected=protected,
            )
            wait_until(
                "third account fixture default authority", visible_default, bool,
                timeout=90.0, step=step, item="default-org", code="DEFAULT_AUTHORITY_UNAVAILABLE",
            )
        finally:
            cleanup = tracker.cleanup_run_created_default(
                config.staging_issuer, account, candidates, protected=protected, step=step,
                request_fn=daemon_request,
            )
        return {"accountIndex": account.index, "deviceLoggedIn": True, "defaultCleanup": cleanup}
    finally:
        stop_daemons((daemon,))


def _run_s4(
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
    fixture_evidence: dict[str, Any] = {}
    fixtures = active_fixture_run()
    if fixtures is not None and default_tracker is not None and len(config.accounts) >= 3:
        started = time.monotonic()
        try:
            fixture_evidence = _prepare_third_account_device(root, executable, config, profile, derp, protected, default_tracker)
        except ScenarioTimeout:
            raise
        except Exception as error:
            fixtures.identities.pop(root / "fixture-c1", None)
            return segment_exception_verdict("S4", error, started, {}, config=config, executable=executable, root=root)
    verdict, evidence = run_s4(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)
    if fixture_evidence:
        evidence["fixtureProvisioning"] = fixture_evidence
    return verdict, evidence


def _run_s5(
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
    return run_s5(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s6(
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
    return run_s6(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s7(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: ProbeCounter, protected: set[str],
    *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return run_s7(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s8(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: ProbeCounter, protected: set[str],
    *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return run_s8(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s9(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: ProbeCounter, protected: set[str],
    *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return run_s9(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _run_s10(
    root: Path, executable: Path, config: PreconditionConfig, profile: NetworkProfile,
    derp: dict[str, Any], counter: ProbeCounter, protected: set[str],
    *, default_tracker: RunDefaultTracker | None = None,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    return run_s10(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)


def _invoke_segment(
    fn: Callable[..., tuple[SegmentVerdict, dict[str, Any]]],
    root: Path,
    executable: Path,
    config: PreconditionConfig,
    profile: NetworkProfile,
    derp: dict[str, Any],
    counter: ProbeCounter,
    protected: set[str],
    default_tracker: RunDefaultTracker,
) -> tuple[SegmentVerdict, dict[str, Any]]:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)
    params = sig.parameters
    accepts_tracker = "default_tracker" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_tracker:
        return fn(root, executable, config, profile, derp, counter, protected, default_tracker=default_tracker)
    return fn(root, executable, config, profile, derp, counter, protected)


@contextmanager
def _scrubbed_accounts_env() -> Iterator[None]:
    previous = os.environ.pop("MOBE_STAGING_ACCOUNTS_JSON", None)
    try:
        yield
    finally:
        if previous is not None:
            os.environ["MOBE_STAGING_ACCOUNTS_JSON"] = previous


def _default_startup_failure(
    error: RegistryFatalFailure,
    evidence: dict[str, Any],
    protected: set[str],
) -> tuple[list[SegmentVerdict], dict[str, Any], set[str]]:
    evidence["S2"] = {
        "verdict": "FAIL", "code": error.code, "step": error.step, "item": error.item,
        "stopRun": True, "stopReason": "registry_unavailable", "cleanupIncomplete": True,
    }
    evidence["stoppedEarlyAfter"] = "S2"
    evidence["stopReason"] = "registry_unavailable"
    verdicts = [
        SegmentVerdict(
            "S2", "FAIL", step=error.step, item=error.item, code=error.code, detail=error.detail,
            extra={"stopRun": True, "stopReason": "registry_unavailable"},
        )
        if segment == "S2"
        else SegmentVerdict(
            segment, "BLOCKED", step="precondition", item="org-registry",
            code="REGISTRY_UNAVAILABLE", detail="stopped-after=S2",
        )
        for segment in SEGMENT_NAMES
    ]
    for segment in SEGMENT_NAMES:
        if segment != "S2":
            evidence[segment] = {"verdict": "BLOCKED", "code": "REGISTRY_UNAVAILABLE", "stoppedAfter": "S2"}
    return verdicts, redact_structure(evidence, protected), protected


def _execute_staging(
    config: PreconditionConfig,
) -> tuple[list[SegmentVerdict], dict[str, Any], set[str]]:
    executable = mobe_executable()
    _run_context["executable"] = executable
    profile = NetworkProfile(org="e2e-034", issuer=config.staging_issuer, client_id=CLIENT_AUDIENCE)
    protected: set[str] = set(config.secret_literals())
    with _scrubbed_accounts_env(), staging_fixture_run() as fixtures:
        default_tracker = RunDefaultTracker()
        evidence: dict[str, Any] = {
            "scenario": SCENARIO,
            "sha": _git_sha(),
            "executionOrder": list(EXECUTION_ORDER),
            "sweepPeriodSeconds": AUTHORITY_SWEEP_PERIOD_SECONDS,
            "sweepWindowSeconds": SWEEP_WINDOW_SECONDS,
        }
        try:
            evidence["defaultStartup"] = prepare_staging_defaults(default_tracker, config, protected=protected)
        except RegistryFatalFailure as error:
            return _default_startup_failure(error, evidence, protected)
        labrelay, derp = TAILCAT["_start_labrelay"](config.labrelay_binary)
        counter = ProbeCounter()
        completed: dict[str, SegmentVerdict] = {}
        segment_runners: tuple[tuple[str, Callable[..., tuple[SegmentVerdict, dict[str, Any]]]], ...] = (
            ("S2", _run_s2),
            ("S1", _run_s1),
            ("S3", _run_s3),
            ("S4", _run_s4),
            ("S5", _run_s5),
            ("S6", _run_s6),
            ("S7", _run_s7),
            ("S8", _run_s8),
            ("S9", _run_s9),
            ("S10", _run_s10),
        )
        try:
            with tempfile.TemporaryDirectory(
                prefix=f"mobe-{SCENARIO.lower()}-",
                dir=short_temp_root(),
            ) as temporary:
                root = Path(temporary)
                _run_context["run_root"] = root
                for idx, (seg_name, fn) in enumerate(segment_runners):
                    verdict, seg_evidence = _invoke_segment(
                        fn, root, executable, config, profile, derp, counter, protected, default_tracker,
                    )
                    completed[seg_name] = verdict
                    evidence[seg_name] = seg_evidence
                    if verdict.extra.get("stopRun") is True or seg_evidence.get("stopRun") is True:
                        stop_reason = str(
                            verdict.extra.get("stopReason")
                            or seg_evidence.get("stopReason")
                            or "registry_unavailable"
                        )
                        if stop_reason == "teardown_outcome_unknown":
                            rem_item, rem_code = "teardown", "TEARDOWN_OUTCOME_UNKNOWN"
                        elif stop_reason == "registry_outcome_unknown":
                            rem_item, rem_code = "org-registry", "REGISTRY_OUTCOME_UNKNOWN"
                        else:
                            stop_reason = "registry_unavailable"
                            rem_item, rem_code = "org-registry", "REGISTRY_UNAVAILABLE"
                        evidence["stoppedEarlyAfter"] = seg_name
                        evidence["stopReason"] = stop_reason
                        for rem_name, _rem_fn in segment_runners[idx + 1 :]:
                            completed[rem_name] = SegmentVerdict(
                                rem_name,
                                "BLOCKED",
                                step="precondition",
                                item=rem_item,
                                code=rem_code,
                                detail=f"stopped-after={seg_name}",
                            )
                            evidence[rem_name] = {
                                "verdict": "BLOCKED",
                                "code": rem_code,
                                "stoppedAfter": seg_name,
                            }
                        break
                if not default_tracker.fatal_triggered and "stoppedEarlyAfter" not in evidence:
                    try:
                        evidence["defaultFinalVerification"] = verify_final_defaults(default_tracker, config, protected=protected)
                    except ScenarioFailure as error:
                        completed["S2"], evidence["S2"] = _promote_teardown_fatal(
                            completed["S2"], evidence["S2"], error,
                        )
                        evidence["cleanupIncomplete"] = True
                        evidence["stopReason"] = "registry_unavailable"
                evidence["fixtureAuthorizations"] = {
                    "deviceLoginAttempts": len(fixtures.attempted),
                    "deviceLoginCompletions": len(fixtures.login_windows),
                    "deviceFlowStarts": fixtures.pacer.total_started,
                }
                ordered_verdicts = [completed[seg] for seg in SEGMENT_NAMES]
            return ordered_verdicts, redact_structure(evidence, protected), protected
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
    """Validate staging preconditions, run S1..S10, emit ten RESULT lines and filtered evidence."""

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
                for seg in SEGMENT_NAMES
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
                for seg in SEGMENT_NAMES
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
            for seg in SEGMENT_NAMES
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
