"""``mobe daemon upgrade`` - self-upgrade with restore follow-up."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from collections.abc import Mapping
from typing import Any
from mobe.cli.output import CliResult
from mobe.kernel import ipc_errors
import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.common.pending_restart import (
    _install_channel_wheel,
    _restart_daemon_onto_install,
    _write_pending_restart,
)
from mobe.cli.commands.common.support import JsonObject, _RESTORE_FOLLOWUP_POLL_INTERVAL_SECONDS, _utc_now


def _developer_install_skip(kind: str, hint: str) -> JsonObject:
    """A developer install is reported and left alone; it is not an error."""

    return {
        "ok": True,
        "skipped": True,
        "upgraded": False,
        "installKind": kind,
        "skipReason": hint,
    }


upgrade_app = group(
    help="Upgrade the whole installation and manage automatic upgrades.",
    invoke_without_command=True,
    no_args_is_help=False,
)


def _perform_upgrade_and_report(*args: object, **kwargs: object) -> JsonObject:
    """Upgrade, then check what got installed -- every time.

    R2 (owner ruling 2026-11-19): nothing is sent to any IM; the self-check is
    part of the result.

    ⚠️ The report can never change the upgrade's outcome. It is written outside
    `_perform_upgrade` precisely so it cannot: whatever that raised is re-raised
    untouched, and nothing here raises anything of its own. A self-check that
    could fail an upgrade would turn "we could not verify" into "it did not
    work", and someone would go re-install something that had installed fine.
    """
    from mobe.daemon import UPGRADE_FAILED, UPGRADE_UNCONFIRMED
    services = get_services()

    def report(*, action: str, detail: str, key: str) -> JsonObject:
        from mobe.daemon import run_self_check

        del action, detail, key
        return {"selfCheck": run_self_check().to_json()}

    def _action_for(result: JsonObject) -> str:
        """What the run actually did -- read off the result, never assumed.

        ⚠️ This used to be a hardcoded `True` passed as `upgraded`. Reaching
        the success path and installing something are different facts, and
        `mobe daemon upgrade` runs on a timer where the second is usually false.
        """
        from mobe.daemon import UPGRADE_ALREADY_CURRENT, UPGRADE_AWAITING_RESTART, UPGRADE_DECLINED_DOWNGRADE, UPGRADE_INSTALLED, UPGRADE_UNCONFIRMED

        restart = result.get("restart")
        if isinstance(restart, dict) and restart.get("awaitingConfirmation") is True:
            # Installed on purpose without a restart; the owner confirms.
            return UPGRADE_AWAITING_RESTART
        if isinstance(restart, dict) and restart.get("confirmed") is False:
            # ⭐ Installed, daemon not yet confirmed ready. Checked before
            # `upgraded`, because this run *did* install -- so asking "did
            # anything install?" first would answer `✅ 升级完成` and state
            # something nobody verified. Trading a false alarm for a false
            # all-clear is not an improvement.
            return UPGRADE_UNCONFIRMED
        if result.get("upgraded"):
            return UPGRADE_INSTALLED
        if result.get("declinedDowngrade"):
            return UPGRADE_DECLINED_DOWNGRADE
        return UPGRADE_ALREADY_CURRENT

    try:
        result = services._perform_upgrade(*args, **kwargs)  # type: ignore[arg-type]
    except (services.CliError, ipc_errors.TransientDaemonError) as error:
        try:
            observed = report(
                action=UPGRADE_FAILED,
                detail=f"{error.code}: {error}",
                key=f"upgrade-outcome:failed:{error.code}:{_utc_now()}",
            )
            if isinstance(error.data, dict):
                error.data.update(observed)
        except Exception:  # noqa: BLE001 -- the upgrade error is the message that matters
            pass
        raise
    if result.get("skipped"):
        return result
    try:
        action = _action_for(result)
        result.update(
            report(
                action=action,
                detail=str(result.get("resolvedVersion") or "upgrade completed"),
                key=f"upgrade-outcome:ok:{result.get('resolvedSha256')}:{action}",
            )
        )
        if action == UPGRADE_UNCONFIRMED:
            # 3c116ad2 (P2): the notice above promised a follow-up; deliver
            # it from this same process -- poll ping's phase to reconciliation
            # or the fleet-derived budget, then one closing message.  Inside
            # the guard on purpose: reporting must never undo a good upgrade.
            _follow_up_restore_confirmation(result)
    except Exception:  # noqa: BLE001 -- reporting must not undo a good upgrade
        pass
    return result


def _restart_line(result: Mapping[str, Any]) -> str | None:
    """One line on the background service, in ``_action_for``'s order of truth."""

    restart = result.get("restart")
    if not isinstance(restart, Mapping) or not result.get("upgraded"):
        return None
    after = restart.get("after")
    version = after.get("version") if isinstance(after, Mapping) else None
    on_version = f" on {version}" if version else ""
    if restart.get("awaitingConfirmation") is True:
        return f"Background service: {restart.get('reason')}."
    if restart.get("restarted") is True and restart.get("confirmed") is False:
        follow_up = restart.get("followUp")
        pending = follow_up.get("pendingConnectors") if isinstance(follow_up, Mapping) else None
        waiting = f" ({pending} connectors not back yet)" if pending else ""
        return (
            f"Background service restarted{on_version} and is still starting{waiting}; "
            "check with: mobe daemon status"
        )
    if restart.get("restarted") is True:
        return f"Background service restarted{on_version}."
    if result.get("restartRequired") is True:
        return (
            "Background service still runs the previous version; "
            "restart it with: mobe daemon restart"
        )
    if restart.get("reason"):
        return f"Background service: {restart.get('reason')}."
    return None


def _current_install_summary_lines(result: Mapping[str, Any], on_track: str) -> list[str]:
    installed = result.get("installedVersion") or result.get("resolvedVersion") or "unknown"
    restart = result.get("restart")
    restart = restart if isinstance(restart, Mapping) else {}
    hint = result.get("restartHint") or restart.get("hint")
    if result.get("daemonUnreachable") is True:
        lines = [
            f"mobe {installed} is already installed{on_track}, "
            "but the background service did not respond and may be stopped.",
            "If it is stopped, the next start will use the installed version.",
        ]
        if result.get("restartRequired") is True:
            why = restart.get("deferredReason")
            if isinstance(why, str) and why:
                lines.append(f"Background service restart may still be pending: {why}.")
        if isinstance(hint, str) and hint:
            lines.append(f"Check with: {hint}")
        return lines
    if result.get("daemonVersionUnreadable") is True:
        lines = [
            f"mobe {installed} is already installed{on_track}, "
            "but the running daemon version could not be read."
        ]
        if result.get("restartRequired") is True:
            why = restart.get("reason") or "reason could not be determined"
            lines.append(f"Background service restart may still be pending: {why}.")
        if isinstance(hint, str) and hint:
            lines.append(f"Check with: {hint}")
        return lines
    if result.get("restartRequired") is True:
        running = result.get("daemonVersion") or restart.get("runningVersion")
        if restart.get("sameVersionProcess") is True:
            running_desc = "is still the process started before the install"
        elif isinstance(running, str) and running:
            running_desc = f"is still on {running}"
        else:
            running_desc = "is still running an older version"
        why = restart.get("reason") or "reason could not be determined"
        lines = [
            f"mobe {installed} is already installed{on_track}, but the running daemon {running_desc}.",
            f"Background service has not restarted yet: {why}.",
        ]
        if isinstance(hint, str) and hint:
            lines.append(f"Apply the update with: {hint}")
        return lines
    lines = [f"mobe {installed} is already up to date{on_track}."]
    if result.get("daemonRunning") is False:
        lines.append(
            "Background service is not running; the next start will use the installed version."
        )
    elif isinstance(result.get("daemonVersion"), str) and result["daemonVersion"]:
        lines.append(f"Background service is already running {result['daemonVersion']}.")
    return lines


def render_upgrade_summary(result: Mapping[str, Any]) -> str:
    """The human view of ``mobe daemon upgrade``: the conclusion and the next step.

    Defined in this module on purpose: it runs after the wheel swap, so it may
    import nothing.  Everything else stays in ``--json``.
    """

    track = result.get("track")
    on_track = f" (track {track})" if track else ""
    if result.get("upgraded"):
        lines = [
            f"Upgraded mobe {result.get('installedVersion')} -> "
            f"{result.get('resolvedVersion')}{on_track}."
        ]
    elif result.get("declinedDowngrade"):
        lines = [f"Not upgraded: {result.get('reason')}."]
    else:
        lines = _current_install_summary_lines(result, on_track)
    restart_line = _restart_line(result)
    if restart_line:
        lines.append(restart_line)
    check = result.get("selfCheck")
    if isinstance(check, Mapping) and check.get("ok") is False:
        lines.append(f"Self-check failed: {check.get('detail')}")
    steps = result.get("upgradeSteps")
    pending = steps.get("pending") if isinstance(steps, Mapping) else None
    if pending:
        lines.append(
            f"Upgrade steps still pending: {', '.join(map(str, pending))}; "
            "run: mobe doctor --fix"
        )
    lines.append("Details: mobe daemon upgrade --json")
    return "\n".join(lines)


def _resolve_channel_target(installation: Any, receipt: Any) -> tuple[str, Any, JsonObject]:
    """Find uv and the track's wheel for this platform, or refuse loudly."""
    services = get_services()

    from mobe.daemon import updates

    try:
        uv = updates.locate_uv()
    except updates.UpdateProbeError as error:
        raise services.CliError("UPGRADE_UV_NOT_FOUND", str(error)) from error
    try:
        wheel = updates.resolve_channel_wheel(receipt.track)
    except updates.UpdateProbeError as error:
        raise services.CliError(
            "UPGRADE_CHECK_FAILED", str(error), {"track": receipt.track}
        ) from error
    resolved: JsonObject = {
        "installKind": updates.INSTALL_KIND_SCRIPT,
        "track": receipt.track,
        "source": updates.track_url(receipt.track),
        "installedVersion": installation.version,
        "resolvedVersion": wheel.version,
        "resolvedWheel": wheel.name,
        "resolvedSha256": wheel.sha256,
    }
    return uv, wheel, resolved


def _no_restart(reason: str) -> JsonObject:
    return {
        "attempted": False,
        "restarted": False,
        "supervision": "unsupervised",
        "reason": reason,
    }


def _deferred_restart_explanation(
    last_run: Mapping[str, Any] | None, *, installed_version: str | None
) -> str:
    if not isinstance(last_run, Mapping):
        return "reason could not be determined"
    last_version = last_run.get("resolvedVersion")
    if (
        isinstance(last_version, str)
        and last_version
        and installed_version
        and last_version != installed_version
    ):
        return "reason could not be determined"
    auto_restart = last_run.get("autoRestart")
    if not isinstance(auto_restart, Mapping) or auto_restart.get("scheduled") is not False:
        return "reason could not be determined"
    raw_busy = auto_restart.get("busy")
    if isinstance(raw_busy, list):
        busy_rows = [row for row in raw_busy if isinstance(row, Mapping)]
        if busy_rows:
            open_turns = sum(1 for row in busy_rows if row.get("openTurnStartedAtMs") is not None)
            unread = sum(
                1
                for row in busy_rows
                if isinstance(row.get("pendingCount"), int)
                and not isinstance(row.get("pendingCount"), bool)
                and row["pendingCount"] > 0
            )
            if open_turns and unread:
                return (
                    f"automatic restart was deferred because {len(busy_rows)} agent(s) are busy "
                    f"({open_turns} handling a turn, {unread} with unread messages)"
                )
            if open_turns:
                return (
                    f"automatic restart was deferred because {open_turns} agent(s) "
                    "are currently handling a turn"
                )
            if unread:
                return (
                    f"automatic restart was deferred because {unread} agent(s) "
                    "have unread messages"
                )
            return f"automatic restart was deferred because {len(busy_rows)} agent(s) are busy"
    raw_reason = auto_restart.get("reason")
    if isinstance(raw_reason, str) and raw_reason.strip():
        lowered = raw_reason.lower()
        if "unreadable" in lowered or "top.snapshot" in lowered:
            return "automatic restart was deferred because agent activity could not be checked"
        if "could not start" in lowered:
            return "automatic restart could not be started"
    return "reason could not be determined"


def _pending_matches_installed(
    pending: Mapping[str, Any] | None, installed_version: str | None
) -> bool:
    if not isinstance(pending, Mapping):
        return False
    target = pending.get("version")
    return (
        isinstance(target, str)
        and bool(target)
        and isinstance(installed_version, str)
        and bool(installed_version)
        and target == installed_version
    )


def _unreachable_daemon_result(
    *,
    installed_version: str | None,
    resolved: JsonObject,
    pending: JsonObject | None,
    last_run: Mapping[str, Any] | None,
) -> JsonObject:
    installed_label = installed_version or str(resolved.get("resolvedVersion") or "the installed version")
    apply_valid = _pending_matches_installed(pending, installed_version)
    deferred_reason = (
        _deferred_restart_explanation(last_run, installed_version=installed_version)
        if apply_valid
        else None
    )
    restart_body: JsonObject = {
        **_no_restart(
            "background service did not respond and may be stopped; "
            "if it is stopped, the next start will use the installed version"
        ),
        "unreachable": True,
        "versionUnreadable": True,
        "hint": "mobe daemon status",
        **({"deferredReason": deferred_reason} if deferred_reason is not None else {}),
    }
    return {
        "ok": True,
        "upgraded": False,
        "reason": (
            "already at the track's wheel"
            if pending is None
            else f"{installed_label} is already installed, but the background service did not respond and may be stopped"
        ),
        **resolved,
        "daemonUnreachable": True,
        "daemonVersionUnreadable": True,
        "restartRequired": pending is not None,
        "restartHint": "mobe daemon status",
        "restart": restart_body,
        **({"pendingRestart": pending} if pending is not None else {}),
    }


def _unreadable_daemon_result(
    *,
    installed_version: str | None,
    resolved: JsonObject,
    pending: JsonObject | None,
    last_run: Mapping[str, Any] | None,
) -> JsonObject:
    installed_label = installed_version or str(resolved.get("resolvedVersion") or "the installed version")
    apply_valid = _pending_matches_installed(pending, installed_version)
    why = (
        _deferred_restart_explanation(last_run, installed_version=installed_version)
        if apply_valid
        else "could not read the running daemon version"
    )
    restart_hint = "mobe daemon upgrade apply" if apply_valid else "mobe daemon status"
    return {
        "ok": True,
        "upgraded": False,
        "reason": f"{installed_label} is already installed, but the running daemon version could not be read",
        **resolved,
        "daemonVersionUnreadable": True,
        "restartRequired": pending is not None,
        "restartHint": restart_hint,
        "restart": {
            **_no_restart(why),
            "versionUnreadable": True,
            "hint": restart_hint,
        },
        **({"pendingRestart": pending} if pending is not None else {}),
    }


def _waiting_restart_result(
    *,
    installed_version: str | None,
    running_version: str | None,
    resolved: JsonObject,
    pending: JsonObject | None,
    last_run: Mapping[str, Any] | None,
) -> JsonObject:
    installed_label = installed_version or str(resolved.get("resolvedVersion") or "the installed version")
    apply_valid = _pending_matches_installed(pending, installed_version)
    restart_hint = "mobe daemon upgrade apply" if apply_valid else "mobe daemon restart"
    why = _deferred_restart_explanation(last_run, installed_version=installed_version)
    same_version_process = running_version is None or (
        installed_version is not None and running_version == installed_version
    )
    if same_version_process:
        reason = (
            f"{installed_label} is already installed, "
            "but the running daemon is still the process started before the install"
        )
    else:
        reason = f"{installed_label} is already installed, but the running daemon is still on {running_version}"
    restart_body: JsonObject = {
        **_no_restart(why),
        "installedVersion": installed_label,
        "hint": restart_hint,
        **({"runningVersion": running_version} if running_version is not None else {}),
        **({"sameVersionProcess": True} if same_version_process else {}),
    }
    return {
        "ok": True,
        "upgraded": False,
        "reason": reason,
        **resolved,
        "daemonRunning": True,
        **({"daemonVersion": running_version} if running_version is not None else {}),
        "restartRequired": True,
        "restartHint": restart_hint,
        "restart": restart_body,
        **({"pendingRestart": pending} if pending is not None else {}),
    }


def _current_wheel_result(
    services: Any, *, installed_version: str | None, resolved: JsonObject
) -> JsonObject:
    from mobe.cli.commands.common.pending_restart import (
        _installed_version_from_receipt,
        _pending_restart_verdict,
        _read_pending_restart,
    )
    from mobe.cli.commands.common.support import _probe_reports_running
    from mobe.cli.commands.upgrade.autoupdate import read_last_upgrade_run

    pending = _read_pending_restart()
    receipt_version = _installed_version_from_receipt()
    effective_installed = receipt_version or installed_version
    last_run = read_last_upgrade_run(services._state_dir())
    try:
        probe = services._daemon_probe(timeout=1.0)
    except ipc_errors.DaemonUnavailableError:
        return _unreachable_daemon_result(
            installed_version=effective_installed,
            resolved=resolved,
            pending=pending,
            last_run=last_run,
        )
    except (
        ipc_errors.DaemonDisconnectedError,
        ipc_errors.IpcTimeoutError,
        services.CliError,
    ):
        return _unreadable_daemon_result(
            installed_version=effective_installed,
            resolved=resolved,
            pending=pending,
            last_run=last_run,
        )

    if not _probe_reports_running(probe):
        return {
            "ok": True,
            "upgraded": False,
            "reason": "already at the track's wheel",
            **resolved,
            "daemonRunning": False,
            "restartRequired": False,
            "restart": _no_restart(
                "daemon is not running; the next start will use the installed version"
                if pending is not None
                else "daemon is not running; restart not needed"
            ),
        }

    daemon = probe.get("daemon") if isinstance(probe.get("daemon"), dict) else probe
    raw_version = daemon.get("version")
    running_version = raw_version if isinstance(raw_version, str) and raw_version else None

    if isinstance(pending, dict):
        verdict = _pending_restart_verdict(pending, probe, installed_version=receipt_version)
        if verdict == "applied":
            return {
                "ok": True,
                "upgraded": False,
                "reason": "already at the track's wheel",
                **resolved,
                "daemonRunning": True,
                **({"daemonVersion": running_version} if running_version is not None else {}),
                "restartRequired": False,
                "restart": _no_restart(
                    f"daemon is already running {running_version}; restart not needed"
                ),
            }
        if verdict == "waiting":
            return _waiting_restart_result(
                installed_version=effective_installed,
                running_version=running_version,
                resolved=resolved,
                pending=pending,
                last_run=last_run,
            )
        return _unreadable_daemon_result(
            installed_version=effective_installed,
            resolved=resolved,
            pending=pending,
            last_run=last_run,
        )

    if running_version is None:
        return _unreadable_daemon_result(
            installed_version=effective_installed,
            resolved=resolved,
            pending=pending,
            last_run=last_run,
        )

    if effective_installed and running_version == effective_installed:
        return {
            "ok": True,
            "upgraded": False,
            "reason": "already at the track's wheel",
            **resolved,
            "daemonRunning": True,
            "daemonVersion": running_version,
            "restartRequired": False,
            "restart": _no_restart(
                f"daemon is already running {running_version}; restart not needed"
            ),
        }

    return _waiting_restart_result(
        installed_version=effective_installed,
        running_version=running_version,
        resolved=resolved,
        pending=pending,
        last_run=last_run,
    )


def _perform_upgrade(
    force: bool,
    *,
    allow_downgrade: bool = False,
    restart: bool = True,
    awaiting_confirmation: bool = False,
) -> JsonObject:
    """Install the track's wheel and restart an existing daemon onto it.

    ``awaiting_confirmation`` (the timer's mode): install, never restart here,
    and record a pending restart; the timer applies it when the daemon is idle.
    """
    services = get_services()

    from mobe.daemon import updates

    installation = updates.read_installation()
    receipt = updates.read_install_receipt()
    kind = updates.installation_kind(installation, receipt)
    if kind != updates.INSTALL_KIND_SCRIPT:
        return _developer_install_skip(kind, updates.DEVELOPER_UPGRADE_HINTS[kind])
    services.require_initialized_mobe_home()
    updates.staging.prune_current_installation_staging()
    uv, wheel, resolved = _resolve_channel_target(installation, receipt)
    decision = updates.channel_decision(installation, receipt, wheel)
    if decision == updates.DECISION_DOWNGRADE and not allow_downgrade:
        return {
            "ok": True,
            "upgraded": False,
            "declinedDowngrade": True,
            "reason": (
                f"track {wheel.track} offers {wheel.version}, older than the installed "
                f"{installation.version}; refusing to move backwards "
                "(mobe daemon upgrade --allow-downgrade installs it)"
            ),
            **resolved,
            "restartRequired": False,
            "restart": _no_restart("upgrade was a no-op; restart not needed"),
        }
    if decision == updates.DECISION_CURRENT and not force:
        return _current_wheel_result(
            services, installed_version=installation.version, resolved=resolved
        )
    changed = decision != updates.DECISION_CURRENT or receipt.wheel_sha256 != wheel.sha256
    before = (
        services._running_daemon_before_upgrade(installation.version or "unknown")
        if changed
        else None
    )
    tool_guard = updates.uv_tool_dir_guard(uv=uv)
    if not tool_guard["allowed"]:
        raise services.CliError(
            "UPGRADE_TOOL_DIR_MISMATCH",
            "refusing to run uv tool install: uv would write "
            f"{tool_guard['toolDir']} but this process runs from "
            f"{tool_guard['sysPrefix']}; only the installation this process "
            "is part of may be upgraded in place",
            {**resolved, **tool_guard},
        )
    services._prime_post_install_restart_imports()
    completed, installed = _install_channel_wheel(
        uv=uv, wheel=wheel, resolved=resolved, tool_dir=tool_guard["toolDir"], receipt=receipt
    )
    installed_version = installed.version or wheel.version
    result: JsonObject = {
        "ok": True,
        "upgraded": True,
        **resolved,
        "output": completed.stdout.strip(),
    }
    if not changed:
        result.update(
            {
                "restartRequired": False,
                "restart": _no_restart("reinstalled the same wheel; restart not needed"),
            }
        )
        return result
    if before is None:
        result.update(
            {
                "restartRequired": False,
                "restart": _no_restart("daemon was not running; restart skipped"),
            }
        )
        return result
    if awaiting_confirmation:
        pending = {
            "track": wheel.track,
            "version": installed_version,
            "wheel": wheel.name,
            "sha256": wheel.sha256,
            "before": before,
            "resolved": resolved,
            "installedAt": _utc_now(),
        }
        _write_pending_restart(pending)
        result.update(
            {
                "restartRequired": True,
                "restart": {
                    **_no_restart(
                        "installed; the daemon restarts onto it when no agent turn is open"
                    ),
                    "awaitingConfirmation": True,
                    "before": before,
                },
                "pendingRestart": pending,
            }
        )
        return result
    if not restart:
        result.update(
            {
                "restartRequired": True,
                "restart": {
                    **_no_restart("restart disabled by --no-restart"),
                    "before": before,
                },
            }
        )
        return result

    try:
        return _restart_daemon_onto_install(
            result,
            before=before,
            installed_version=installed_version,
            resolved=resolved,
        )
    except ImportError as error:
        raise services.CliError(
            "UPGRADE_RESTART_FAILED",
            f"upgrade installed {installed_version}, but daemon restart failed: "
            f"{error}. Run `mobe daemon restart` from a new shell command to restore service.",
            {
                **resolved,
                "upgradeCompleted": True,
                "upgraded": True,
                "restartRequired": True,
                "restart": {
                    "attempted": True,
                    "restarted": False,
                    "supervision": "unsupervised",
                    "reason": "post-install import failed",
                    "before": before,
                },
            },
        ) from error


def _read_restore_phase() -> str | None:
    """One light ping; the answer's ``phase`` is the only readiness truth.

    The three phases are the daemon's contract (``restoring`` ->
    ``serving`` -> ``reconciled``); this function reads and returns one,
    interpreting nothing.  No phase in the answer is returned as ``None`` --
    only an explicit ``reconciled`` may ever count as confirmed.
    """
    services = get_services()

    answer = services.runtime.request("ping", timeout=2.0)
    if isinstance(answer, dict):
        phase = answer.get("phase")
        if isinstance(phase, str):
            return phase
    return None


def _poll_restore_phase() -> str | None:
    """`_read_restore_phase` for the poll loop: no answer is not reconciled.

    A daemon that cannot answer ping while its budget elapses is simply not
    reconciled -- that is the whole of the interpretation, and the poll
    keeps its promise of deciding on ping's phase rather than on an error.
    Both error families count as "no answer": CliError (malformed reply)
    and the transient transport classes (#332 F4② -- a restoring or
    reconnecting daemon is mid-flight, not gone).
    """
    services = get_services()

    try:
        return _read_restore_phase()
    except (services.CliError, ipc_errors.TransientDaemonError):
        return None


def _pending_connector_count() -> int | None:
    """Connectors not back yet, counted off ps's existing ``connectors`` list.

    ``None`` when ps cannot answer (mid-restore it is gated behind the
    restore wall) or carries no connector list -- then the message omits
    the count rather than guess at one.  Best-effort by design:
    ``restore_wait=0.0`` never sits out the restoring refusal.
    """
    services = get_services()

    try:
        answer = services.runtime.request("ps", timeout=2.0, restore_wait=0.0)
    except (services.CliError, ipc_errors.TransientDaemonError):
        # Mid-restore ps is refused as a transient class (#332 F4②); either
        # way there is no count to read, and the message omits N.
        return None
    if not isinstance(answer, dict):
        return None
    connectors = answer.get("connectors")
    if not isinstance(connectors, list):
        return None
    return sum(
        1
        for row in connectors
        if not (isinstance(row, dict) and row.get("running") is True)
    )


def _desired_connector_rows() -> int:
    """Connector rows in this machine's desired state -- the restore's fleet.

    The row count is what the poll budget scales with, exactly as the
    daemon-side settlement bound scales with its target count.  A fresh
    home has no rows and derives an empty budget; that is the honest bound
    for a machine with nothing to restore.
    """
    services = get_services()

    from mobe.daemon import DesiredStateStore

    document = services._state_dir() / "desired-state.json"
    state = DesiredStateStore(document).load()
    return len(state.harnesses) + len(state.adapters)


def _follow_up_restore_confirmation(
    result: JsonObject,
    *,
    poll_interval_seconds: float = _RESTORE_FOLLOWUP_POLL_INTERVAL_SECONDS,
    admission_width: int | None = None,
    start_timeout_seconds: float | None = None,
) -> None:
    """Close the unconfirmed state: poll ping's phase, then follow up once.

    The first alert said "unconfirmed"; card 3c116ad2 P2 requires the same
    CLI process to settle it.  Poll until ping reports ``reconciled`` or the
    fleet-derived budget runs out -- never longer -- then record the outcome
    in ``restart.followUp``: recovered flips ``confirmed`` to true,
    still-starting (with the pending connector count) leaves it false.  The budget is the F1 shape
    (``ceil(rows/width)`` rounds of one start timeout, with margin) over
    this machine's own desired-state rows, never a wall-clock guess; the
    width/timeout parameters are the production defaults and exist so
    tests can shrink them instead of sleeping minutes.
    """
    services = get_services()

    from mobe.daemon import (
        START_ADMISSION_WIDTH_DEFAULT,
        START_TIMEOUT_SECONDS_DEFAULT,
        restore_followup_budget_seconds,
    )

    restart = result.get("restart")
    if not isinstance(restart, dict):
        return
    budget = restore_followup_budget_seconds(
        _desired_connector_rows(),
        admission_width=(
            START_ADMISSION_WIDTH_DEFAULT
            if admission_width is None
            else admission_width
        ),
        start_timeout_seconds=(
            START_TIMEOUT_SECONDS_DEFAULT
            if start_timeout_seconds is None
            else start_timeout_seconds
        ),
    )
    deadline = services.time.monotonic() + budget
    phase = _poll_restore_phase()
    while phase != "reconciled" and services.time.monotonic() < deadline:
        services.time.sleep(poll_interval_seconds)
        phase = _poll_restore_phase()
    follow_up: JsonObject = {"phase": phase}
    if phase == "reconciled":
        restart["confirmed"] = True
        restart["reason"] = "restore settled after poll (phase reconciled)"
        follow_up["outcome"] = "recovered"
    else:
        pending = _pending_connector_count()
        follow_up["outcome"] = "still-starting"
        if pending is not None:
            follow_up["pendingConnectors"] = pending
    restart["followUp"] = follow_up


def _run_upgrade_steps(services: object) -> JsonObject:
    """Run the daemon-domain step registry after a successful restart."""

    from mobe.cli.commands.common.support import request_upgrade_steps as request_steps

    return request_steps(services, apply=True)


@upgrade_app.callback(invoke_without_command=True)
def upgrade(
    ctx: typer.Context,
    force: bool = typer.Option(
        False,
        "--force",
        help="Reinstall the track's wheel even when it is the installed one.",
    ),
    allow_downgrade: bool = typer.Option(
        False,
        "--allow-downgrade",
        help="Install the track's wheel even when it is older than the installed version.",
    ),
    no_restart: bool = typer.Option(
        False,
        "--no-restart",
        help="Install the wheel but leave an existing daemon on its current code.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Upgrade a script-installed mobe from its update track (stable, nightly or internal)."""
    if ctx.invoked_subcommand is not None:
        return
    services = get_services()

    def operation() -> JsonObject | CliResult:
        result = services._perform_upgrade_and_report(
            force,
            allow_downgrade=allow_downgrade,
            restart=not no_restart,
        )
        if result.get("skipped"):
            return CliResult(result, render=lambda data: data["skipReason"])
        if not no_restart:
            result["upgradeSteps"] = _run_upgrade_steps(services)
        return CliResult(result, render=render_upgrade_summary)

    services.runtime.execute(operation, json_output=json_output, allow_missing_home=True, ensure_daemon=False)
