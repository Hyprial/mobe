# Companion helpers for windows_cross_version_probe.py:
# - Projects autoupdate-last.json `autoRestart` into structured, non-sensitive
#   fields (`scheduled`, `reasonCategory`, `busyCount`, and per-item
#   `pendingCount` + `hasOpenTurn`; never raw `reason` text or names).
# - Classifies manual `mobe daemon upgrade --json` reasons into enum categories.
# - Runs the `scheduled-unread-deferred` flow: waits for scheduled install to
#   defer restart while 1 unread message remains, records `autoRestart` and a
#   manual `mobe daemon upgrade --json` observation, acks the unread message
#   via product CLI, runs `mobe daemon upgrade apply --json`, and verifies the
#   daemon restarts onto the target version.
"""Deferred auto-restart projection and verification helpers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import time
from typing import Any

import autoupdate_probe as ap
import windows_update_recovery_probe as wr

DEFER_OBSERVE_GRACE_SECONDS = 20.0
APPLY_TIMEOUT_SECONDS = 240.0


def classify_auto_restart_reason(auto_restart: dict[str, Any]) -> str:
    if auto_restart.get("scheduled") is True:
        return "scheduled"
    raw = auto_restart.get("reason")
    if not isinstance(raw, str) or not raw.strip():
        return "missing"
    lowered = raw.lower()
    if "open turn" in lowered or "queued messages" in lowered or isinstance(auto_restart.get("busy"), list):
        return "busy_agents"
    if "no pending restart" in lowered:
        return "no_pending_restart"
    if "unreadable" in lowered or "top.snapshot" in lowered:
        return "activity_unreadable"
    if "could not start" in lowered:
        return "spawn_failed"
    return "other"


def project_auto_restart(last_run_raw: Any) -> dict[str, Any]:
    if not isinstance(last_run_raw, dict):
        return {"present": False, "scheduled": None, "reasonCategory": "missing", "busyCount": 0, "busyItems": []}
    ar = last_run_raw.get("autoRestart")
    if not isinstance(ar, dict):
        return {"present": False, "scheduled": None, "reasonCategory": "missing", "busyCount": 0, "busyItems": []}
    raw_busy = ar.get("busy")
    busy_items: list[dict[str, Any]] = []
    if isinstance(raw_busy, list):
        for row in raw_busy:
            if not isinstance(row, dict):
                continue
            pending = row.get("pendingCount")
            busy_items.append({
                "pendingCount": pending if isinstance(pending, int) and not isinstance(pending, bool) else None,
                "hasOpenTurn": row.get("openTurnStartedAtMs") is not None,
            })
    scheduled = ar.get("scheduled") if isinstance(ar.get("scheduled"), bool) else None
    return {
        "present": True,
        "scheduled": scheduled,
        "reasonCategory": classify_auto_restart_reason(ar),
        "busyCount": len(busy_items),
        "busyItems": busy_items,
    }


def classify_manual_upgrade_reason(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict):
        return "no_payload"
    if payload.get("upgraded") is True:
        return "upgraded"
    if payload.get("declinedDowngrade") is True:
        return "declined_downgrade"
    if payload.get("skipped") is True:
        return "skipped"
    raw = payload.get("reason")
    if not isinstance(raw, str) or not raw.strip():
        return "none"
    lowered = raw.lower()
    if "already at the track" in lowered:
        return "already_at_track_wheel"
    if "older than the installed" in lowered or "downgrade" in lowered:
        return "declined_downgrade"
    if "no-op" in lowered:
        return "no_op"
    return "other"


def run_scheduled_unread_deferred(
    *,
    mobe_bin: Path,
    cli_env: dict[str, str],
    state_dir: Path,
    target: ap.TargetWheel,
    baseline_version: str,
    operator_identity: str,
    initial_pid: Any,
    initial_epoch: Any,
    daemon_started_mono: float,
    seeded_messages: list[dict[str, Any]],
    result: dict[str, Any],
    cli_error_fields: Callable[[ap.CmdResult, dict[str, Any] | None], dict[str, Any]],
    poll_manual_post_upgrade: Callable[..., tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any], dict[str, bool]]],
    step_box: dict[str, str],
) -> tuple[dict[str, bool], bool]:
    deadline = daemon_started_mono + ap.WAIT_TIMEOUT_SECONDS
    receipt_file = ap._receipt_path(cli_env)
    last_run_file = state_dir / "autoupdate-last.json"
    last_run_raw: Any = None
    events_snapshot: dict[str, Any] = {}
    observed_install_mono: float | None = None

    step_box["step"] = "wait_scheduled_deferred_install"
    while time.monotonic() < deadline:
        now_mono = time.monotonic()
        events_snapshot = ap._find_scheduler_events(state_dir)
        last_run_raw = ap._read_json_file(last_run_file)
        receipt_proj = ap._project_receipt(ap._read_json_file(receipt_file))
        receipt_ready = isinstance(receipt_proj, dict) and receipt_proj.get("version") == target.version and receipt_proj.get("sha256") == target.sha256
        last_ok = isinstance(last_run_raw, dict) and last_run_raw.get("ok") is True and last_run_raw.get("skipped") is not True
        run_failed = (isinstance(last_run_raw, dict) and last_run_raw.get("ok") is False) or bool(events_snapshot.get("skipped")) or bool(events_snapshot.get("failed"))
        if (receipt_ready and last_ok and isinstance(last_run_raw.get("autoRestart"), dict)) or run_failed:
            observed_install_mono = observed_install_mono or now_mono
            if (now_mono - observed_install_mono) >= DEFER_OBSERVE_GRACE_SECONDS:
                break
        time.sleep(ap.FILE_POLL_INTERVAL_SECONDS)

    result["times"]["elapsedSeconds"] = round(time.monotonic() - daemon_started_mono, 2)
    result["schedulerEvents"] = events_snapshot
    result["autoupdateLast"] = ap._project_last_run(last_run_raw)
    auto_restart = project_auto_restart(last_run_raw)
    result["autoRestart"] = auto_restart

    scheduler_ok = events_snapshot.get("startedSchedule") is not None
    last_ok = isinstance(result["autoupdateLast"], dict) and result["autoupdateLast"].get("ok") is True and result["autoupdateLast"].get("skipped") is not True
    auto_restart_deferred = (
        auto_restart["present"] is True
        and auto_restart["scheduled"] is False
        and auto_restart["reasonCategory"] == "busy_agents"
        and auto_restart["busyCount"] >= 1
    )

    step_box["step"] = "observe_deferred_state"
    d0_res, d0_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    daemon_before_apply = ap._extract_daemon_info(d0_payload) if d0_res.returncode == 0 else {}
    result["daemonWhileDeferred"] = daemon_before_apply
    if d0_res.returncode != 0:
        result["daemonWhileDeferredError"] = cli_error_fields(d0_res, d0_payload)
    daemon_stayed_baseline = (
        daemon_before_apply.get("running") is True
        and daemon_before_apply.get("version") == baseline_version
        and daemon_before_apply.get("pid") == initial_pid
    )

    step_box["step"] = "manual_upgrade_while_deferred"
    mu_res, mu_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "--json"], env=cli_env, timeout=wr.UPGRADE_TIMEOUT_SECONDS)
    ms_res, ms_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "status", "--json"], env=cli_env, timeout=30.0)
    ms_info = ap._extract_daemon_info(ms_payload) if ms_res.returncode == 0 else {}
    result["manualUpgradeWhileDeferred"] = {
        **cli_error_fields(mu_res, mu_payload),
        "upgraded": mu_payload.get("upgraded") if isinstance(mu_payload, dict) else None,
        "restartRequired": mu_payload.get("restartRequired") if isinstance(mu_payload, dict) else None,
        "reasonCategory": classify_manual_upgrade_reason(mu_payload),
        "daemonVersion": ms_info.get("version"),
        "daemonRunning": ms_info.get("running"),
        "daemonPid": ms_info.get("pid"),
    }

    step_box["step"] = "ack_deferred_unread"
    ack_items: list[dict[str, Any]] = []
    ack_all_ok = True
    for spec in seeded_messages:
        if not spec.get("expectedPending"):
            continue
        msg_id = spec["messageId"]
        k_res, k_payload = wr._safe_mobe_json(
            mobe_bin,
            ["message", "ack", msg_id, "--from", operator_identity, "--on-behalf-of", spec["recipient"], "--json"],
            env=cli_env,
            timeout=30.0,
        )
        acked = k_res.returncode == 0 and isinstance(k_payload, dict) and k_payload.get("acknowledged") is True
        st_res, st_payload = wr._safe_mobe_json(
            mobe_bin, ["message", "status", "--from", operator_identity, "--message-id", msg_id, "--json"], env=cli_env, timeout=30.0
        )
        new_state = st_payload.get("state") if isinstance(st_payload, dict) else None
        ok_item = acked and st_res.returncode == 0 and isinstance(new_state, str)
        if ok_item:
            spec["expectedPending"] = False
            spec["stateBefore"] = new_state
        else:
            ack_all_ok = False
        ack_items.append({
            "messageId": msg_id, "ok": ok_item, "acknowledged": acked, "stateAfterAck": new_state,
            **({} if acked else {"ackError": cli_error_fields(k_res, k_payload)}),
            **({} if st_res.returncode == 0 else {"statusError": cli_error_fields(st_res, st_payload)}),
        })
    result["ackDeferredMessages"] = {"ok": ack_all_ok and len(ack_items) > 0, "count": len(ack_items), "items": ack_items}

    step_box["step"] = "apply_pending_restart"
    ap_res, ap_payload = wr._safe_mobe_json(mobe_bin, ["daemon", "upgrade", "apply", "--json"], env=cli_env, timeout=APPLY_TIMEOUT_SECONDS)
    nested_restart = ap_payload.get("restart") if isinstance(ap_payload, dict) and isinstance(ap_payload.get("restart"), dict) else {}
    restarted_flag = nested_restart.get("restarted") if "restarted" in nested_restart else (ap_payload.get("restarted") if isinstance(ap_payload, dict) else None)
    result["applyPendingRestart"] = {
        **cli_error_fields(ap_res, ap_payload),
        "confirmedRestart": ap_payload.get("confirmedRestart") if isinstance(ap_payload, dict) else None,
        "restartRequired": ap_payload.get("restartRequired") if isinstance(ap_payload, dict) else None,
        "restarted": restarted_flag,
    }
    apply_ok = ap_res.returncode == 0 and isinstance(ap_payload, dict) and ap_payload.get("ok") is True and restarted_flag is True

    final_receipt, final_version, final_daemon, post_checks = poll_manual_post_upgrade(
        mobe_bin=mobe_bin, cli_env=cli_env, target=target, initial_pid=initial_pid, initial_epoch=initial_epoch,
    )
    result.update(finalReceipt=final_receipt, finalVersion=final_version, finalDaemon=final_daemon)

    checks = {
        "schedulerStartedWithSchedule": scheduler_ok,
        "autoupdateLastOk": last_ok,
        "autoRestartDeferred": auto_restart_deferred,
        "daemonStayedOnBaseline": daemon_stayed_baseline,
        "deferredAckOk": result["ackDeferredMessages"]["ok"] is True,
        "applyCommandOk": apply_ok,
        **post_checks,
    }
    return checks, all(checks.values())
