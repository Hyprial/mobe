"""The ``mobe daemon upgrade`` family (the ``mobe config set`` group lives
in ``commands/config/settings.py``)."""

from __future__ import annotations

from mobe.cli.output import CliResult

from mobe.cli.commands.common.services import get_services
from pathlib import Path

from datetime import datetime
from mobe.kernel import ipc_errors
import os
import sys
import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.upgrade.auto_restart import apply_pending_restart_when_idle
from mobe.cli.commands.common.pending_restart import (
    _clear_pending_restart,
    _clear_pending_restart_if_unchanged,
    _installed_version_from_receipt,
    _pending_is_superseded,
    _pending_restart_verdict,
    _read_pending_restart,
    _restart_daemon_onto_install,
)
from mobe.cli.commands.daemon.restart import _record_autoupdate_restart_confirmation, _record_autoupdate_restart_not_required
from mobe.cli.commands.common.support import JsonObject, _probe_reports_running, _utc_now
from mobe.cli.commands.upgrade.commands import _developer_install_skip, upgrade_app
autoupdate_app = group(
    help="Inspect daemon-owned automatic upgrades."
)


def _autoupdate_module_helpers():
    from mobe.daemon import SCHEDULE, read_last_run

    return SCHEDULE, read_last_run


def read_last_upgrade_run(state_dir: Path) -> JsonObject | None:
    _, read_last_run = _autoupdate_module_helpers()
    return read_last_run(state_dir)


@upgrade_app.command("status")
@autoupdate_app.command("status")
def autoupdate_status(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Show whether automatic upgrade is on, when it runs, and what it last did."""
    services = get_services()

    def collect() -> JsonObject:
        services = get_services()
        SCHEDULE, read_last_run = _autoupdate_module_helpers()

        scheduler: JsonObject
        try:
            scheduler_result = services.runtime.request(
                "autoupdate.status", timeout=1.0, restore_wait=0.0
            )
        # PR #332 F4②: the best-effort transport-transient set, spelled as
        # the registered classes.  DAEMON_RESTORING stays out (its budget is
        # the caller's restore_wait=0.0 fail-fast choice).
        except (
            ipc_errors.DaemonUnavailableError,
            ipc_errors.DaemonDisconnectedError,
            ipc_errors.IpcTimeoutError,
        ):
            scheduler = {
                "running": False,
                "active": False,
                "pending": False,
                "nextRunAt": None,
                "lastRun": read_last_run(services._state_dir()),
                # Installed but not yet running; `mobe daemon upgrade apply` applies it.
                "pendingRestart": _read_pending_restart(),
            }
        else:
            if not isinstance(scheduler_result, dict):
                raise services.CliError(
                    "INVALID_RESPONSE", "daemon autoupdate status must be an object"
                )
            scheduler = scheduler_result

        from mobe.cli.commands.common.support import request_upgrade_steps as request_steps

        pending = _read_pending_restart()
        receipt_version = _installed_version_from_receipt()
        superseded = isinstance(pending, dict) and _pending_is_superseded(pending, receipt_version)
        restart_state = _pending_restart_state(pending, installed_version=receipt_version)
        restart_required = restart_state in ("waiting", "unverified")
        if not restart_required:
            restart_hint = None
        elif superseded and restart_state == "unverified":
            restart_hint = "mobe daemon status"
        else:
            restart_hint = "mobe daemon restart"
        return {
            "ok": True,
            "trigger": "daemon",
            **_channel_status(services._mobe_home()),
            "platform": sys.platform,
            # Compatibility fields retained for the published status contract;
            # there is no longer any installable external timer.
            "unit": None,
            "installed": False,
            "loaded": False,
            "schedule": [
                {"hour": hour, "minute": minute} for hour, minute in SCHEDULE
            ],
            "lastRun": read_last_run(services._state_dir()),
            "pendingRestart": pending,
            "pendingRestartState": restart_state,
            **({"pendingRestartSuperseded": True} if superseded else {}),
            "restartRequired": restart_required,
            "restartHint": restart_hint,
            "scheduler": scheduler,
            "upgradeSteps": request_steps(services),
        }

    def operation() -> CliResult:
        return CliResult(collect(), render=_render_status_for_cli)

    services.runtime.execute(operation, json_output=json_output, ensure_daemon=False)


def _channel_status(home: Path) -> JsonObject:
    """Install kind, track and the current/available versions for status readers."""

    from mobe.daemon import updates

    installation = updates.read_installation()
    receipt = updates.read_install_receipt()
    kind = updates.installation_kind(installation, receipt)
    status: JsonObject = {
        "autoUpgradeEnabled": updates.auto_upgrade_enabled(home, install_kind=kind),
        "installKind": kind,
        "track": None,
        "currentVersion": getattr(installation, "version", None),
        "availableVersion": None,
    }
    if kind != updates.INSTALL_KIND_SCRIPT:
        status["skipReason"] = updates.DEVELOPER_UPGRADE_HINTS[kind]
        return status
    track = getattr(receipt, "track")
    status["track"] = track
    status["source"] = updates.track_url(track)
    try:
        wheel = updates.resolve_channel_wheel(track)
    except updates.UpdateProbeError as error:
        status["availableError"] = str(error)
        return status
    status["availableVersion"] = wheel.version
    status["availableWheel"] = wheel.name
    status["availableDecision"] = updates.channel_decision(installation, receipt, wheel)
    return status


def _pending_restart_state(
    pending: JsonObject | None, *, installed_version: str | None = None
) -> str | None:
    """Is the recorded pending restart still owed?  The verdict ``mobe daemon
    upgrade apply`` uses (``_pending_restart_verdict``), so status and apply
    cannot disagree; ``unverified`` also covers no daemon answering in time.

    Only probes when a record exists, with a short budget: status must stay
    cheap, and ``ping`` answers mid-restore without an actor snapshot.
    """
    services = get_services()

    if pending is None:
        return None
    try:
        probe = services._daemon_probe(timeout=1.0)
    except (
        ipc_errors.DaemonUnavailableError,
        ipc_errors.DaemonDisconnectedError,
        ipc_errors.IpcTimeoutError,
        services.CliError,
    ):
        return "unverified"
    if not _probe_reports_running(probe):
        return "unverified"
    return _pending_restart_verdict(pending, probe, installed_version=installed_version)


def _local_minute(value: object) -> str:
    """ISO timestamp → ``YYYY-MM-DD HH:MM`` local; unparseable ones verbatim."""

    if not isinstance(value, str):
        return "?"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%Y-%m-%d %H:%M")


def _daemon_service_installed() -> bool:
    from mobe.cli.commands.daemon.service import installed_supervisor

    return installed_supervisor() is not None


def _render_status_for_cli(status: JsonObject) -> str:
    last = status.get("lastRun")
    needs_service_check = (
        isinstance(last, dict)
        and last.get("ok") is not True
        and last.get("code") == "UPGRADE_UV_NOT_FOUND"
    )
    service_installed = _daemon_service_installed() if needs_service_check else False
    return _render_autoupdate_status(status, service_installed=service_installed)


def _render_autoupdate_status(
    status: JsonObject, *, service_installed: bool = False
) -> str:
    """``mobe daemon upgrade status`` for a person: what is on, when it runs, what
    it last did, and the one command that acts on it.

    #28: the old output was the raw dict, whose first lines read
    ``installed: False, loaded: False`` -- the *legacy* launchd/systemd unit --
    while the daemon's scheduler was running the upgrades.  Scheduling now
    lives in the daemon, so the unit is shown last and labelled legacy.
    ``--json`` is unchanged apart from ``pendingRestart``.
    """

    lines: list[str] = []
    enabled = status.get("autoUpgradeEnabled") is True
    if status.get("installKind") != "script":
        lines.append("mobe daemon upgrade   automatic upgrade: not available")
        lines.append(f"  install      {status.get('skipReason') or status.get('installKind')}")
    elif enabled:
        lines.append("mobe daemon upgrade   automatic upgrade: on")
    else:
        lines.append("mobe daemon upgrade   automatic upgrade: off (scheduled runs are skipped)")
        lines.append("               turn on with: mobe config set autoUpgrade true")
    if status.get("installKind") == "script":
        available = status.get("availableVersion") or (
            f"unknown ({status['availableError']})" if status.get("availableError") else "unknown"
        )
        lines.append(f"  track        {status.get('track')}")
        lines.append(f"  version      installed {status.get('currentVersion')}, track offers {available}")
    times = " and ".join(
        f"{slot.get('hour', 0):02d}:{slot.get('minute', 0):02d}"
        for slot in status.get("schedule") or []
        if isinstance(slot, dict)
    )
    lines.append(f"  schedule     {times or '?'} local time, run by the daemon")

    scheduler = status.get("scheduler")
    scheduler = scheduler if isinstance(scheduler, dict) else {}
    if scheduler.get("active"):
        lines.append("  scheduler    an upgrade is running now")
    elif scheduler.get("running"):
        next_run = scheduler.get("nextRunAt")
        suffix = f", next run {_local_minute(next_run)}" if next_run else ""
        lines.append(f"  scheduler    running{suffix}")
    else:
        lines.append("  scheduler    not reachable; scheduled runs happen only while the daemon runs")

    last = status.get("lastRun")
    if not isinstance(last, dict):
        lines.append("  last run     never")
    else:
        when = _local_minute(last.get("at"))
        if last.get("ok") is not True:
            code = f"{last['code']}: " if last.get("code") else ""
            lines.append(f"  last run     {when}  failed: {code}{last.get('error', 'no detail')}")
            if service_installed and last.get("code") == "UPGRADE_UV_NOT_FOUND":
                lines.append("               uv was not found; run: mobe daemon service install --yes")
        elif last.get("skipped"):
            lines.append(f"  last run     {when}  skipped: {last.get('skipReason', 'no reason recorded')}")
        else:
            target = last.get("resolvedVersion")
            verb = "installed" if last.get("wheelInstalled") or last.get("upgraded") else "already current at"
            lines.append(f"  last run     {when}  ok, {verb} {target or '?'}")

    # The pending-restart file, not lastRun.restart, is the authority: a
    # restart by any other route leaves lastRun saying "awaiting".
    pending = status.get("pendingRestart")
    if isinstance(pending, dict):
        superseded = status.get("pendingRestartSuperseded") is True
        installed = str(
            (status.get("currentVersion") if superseded else None)
            or pending.get("version")
            or "a new version"
        )
        state = status.get("pendingRestartState")
        if state == "applied":
            lines.append(f"  restart      done: the running daemon already has {installed}")
        elif state == "waiting":
            lines.append(f"  restart      waiting: {installed} installed; the daemon runs the old code")
            lines.append("               manual restart: mobe daemon restart")
            if not superseded:
                lines.append("               apply it now with: mobe daemon upgrade apply")
        else:
            lines.append(f"  restart      {installed} was installed; could not check the daemon")
            if superseded:
                lines.append("               check with: mobe daemon status")
            else:
                lines.append("               manual restart: mobe daemon restart")
                lines.append("               check and apply with: mobe daemon upgrade apply")

    return "\n".join(lines)


@upgrade_app.command("apply")
@autoupdate_app.command("restart")
def autoupdate_restart(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Restart the daemon onto the version the timer installed.

    The timer starts this by itself when no agent turn is open; run it yourself
    to restart now.  With nothing pending it does nothing.
    """
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()

        from mobe.daemon import updates
        from mobe.cli.commands.upgrade.commands import _run_upgrade_steps

        def with_steps(payload: JsonObject) -> JsonObject:
            payload["upgradeSteps"] = _run_upgrade_steps(services)
            return payload

        pending = _read_pending_restart()
        if pending is None:
            return with_steps(
                {"ok": True, "restarted": False, "reason": "no pending restart"}
            )
        recorded = pending.get("before")
        receipt_version = _installed_version_from_receipt()
        superseded = _pending_is_superseded(pending, receipt_version)
        before = services._running_daemon_before_upgrade(
            str(recorded.get("version") if isinstance(recorded, dict) else "unknown")
        )
        if before is None:
            if superseded:
                return with_steps({
                    "ok": True,
                    "restarted": False,
                    "restartRequired": True,
                    "restartHint": "mobe daemon status",
                    "reason": "background service did not respond; check with: mobe daemon status",
                    "pendingRestart": pending,
                })
            # No daemon: the next start runs the installed code anyway.
            reason = "daemon is not running; the next start uses the installed version"
            _record_autoupdate_restart_not_required(
                via="mobe daemon upgrade apply",
                reason=reason,
            )
            _clear_pending_restart(pending)
            return with_steps({
                "ok": True,
                "restarted": False,
                "reason": reason,
                "pendingRestart": pending,
            })
        if _pending_restart_verdict(pending, before, installed_version=receipt_version) == "applied":
            cleared = _clear_pending_restart_if_unchanged(pending)
            if cleared:
                _record_autoupdate_restart_confirmation(
                    via="mobe daemon upgrade apply",
                    after={"running": True, **before},
                )
            return with_steps({
                "ok": True,
                "restarted": False,
                "reason": (
                    "daemon was already restarted after the install"
                    if cleared
                    else "pending restart record changed; check with: mobe daemon upgrade status"
                ),
                "before": before,
                "pendingRestart": pending,
            })
        installed_version = updates.read_installation().version
        if not installed_version or pending.get("version") != installed_version:
            raise services.CliError(
                "UPGRADE_VERSION_MISMATCH", "installed version does not match the pending restart target",
                {"installedVersion": installed_version, "pendingRestart": pending, "restartRequired": True},
            )
        resolved = pending.get("resolved") if isinstance(pending.get("resolved"), dict) else {}
        result = _restart_daemon_onto_install(
            {"ok": True, "confirmedRestart": True, "pendingRestart": pending},
            before=before,
            installed_version=installed_version,
            resolved=resolved,
            confirmation_via="mobe daemon upgrade apply",
        )
        _clear_pending_restart(pending)
        return with_steps(result)

    services.runtime.execute(operation, json_output=json_output, ensure_daemon=False)


@upgrade_app.command("run", hidden=True)
@autoupdate_app.command("run", hidden=True)
def autoupdate_run(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Timer entry point: upgrade from the track, record the run, restart when idle."""
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        from mobe.daemon import updates
        from mobe.daemon import AUTOUPDATE_CHILD_ENV, write_last_run

        # Only the daemon-owned scheduler may create the in-process child.
        # A manual invocation (or a surviving old timer) delegates to the live
        # daemon and becomes a successful no-op when that owner is unavailable.
        kind = updates.current_install_kind()
        if os.environ.get(AUTOUPDATE_CHILD_ENV) != "1":
            if kind != updates.INSTALL_KIND_SCRIPT:
                return _developer_install_skip(kind, updates.DEVELOPER_UPGRADE_HINTS[kind])
            try:
                scheduled = services.runtime.request(
                    "autoupdate.trigger", timeout=2.0, restore_wait=0.0
                )
            except (
                ipc_errors.DaemonUnavailableError,
                ipc_errors.DaemonDisconnectedError,
                ipc_errors.IpcTimeoutError,
            ):
                return {
                    "ok": True,
                    "skipped": True,
                    "skipReason": "daemon unavailable",
                }
            else:
                if not isinstance(scheduled, dict):
                    raise services.CliError(
                        "INVALID_RESPONSE",
                        "daemon autoupdate trigger result must be an object",
                    )
                return scheduled

        services.require_initialized_mobe_home()

        if kind != updates.INSTALL_KIND_SCRIPT:
            record = {**_developer_install_skip(kind, updates.DEVELOPER_UPGRADE_HINTS[kind]), "at": _utc_now()}
            write_last_run(services._state_dir(), record)
            return record

        if not updates.auto_upgrade_enabled(services._mobe_home(), install_kind=kind):
            skip_record: JsonObject = {
                "ok": True,
                "at": _utc_now(),
                "skipped": True,
                "skipReason": updates.AUTOUPGRADE_DISABLED_REASON,
            }
            write_last_run(services._state_dir(), skip_record)
            return skip_record

        # The twice-daily timer is the already-happening heartbeat the
        # lark-cli user-credential watchdog hangs on (#142: a mechanism
        # nothing triggers is dead code).  Best-effort: runs before the
        # upgrade (the daemon is up at timer fire time; the upgrade may
        # restart it) and never fails the run.
        lark_auth = services._lark_auth_timer_check()

        def attach(record: JsonObject) -> JsonObject:
            if lark_auth is not None:
                record["larkAuth"] = lark_auth
            return record

        try:
            result = services._perform_upgrade_and_report(
                force=False,
                restart=False,
                awaiting_confirmation=True,
            )
        except (services.CliError, ipc_errors.TransientDaemonError) as error:
            failure_record: JsonObject = attach({
                "ok": False,
                "at": _utc_now(),
                "code": error.code,
                "error": str(error),
            })
            if error.data is not None:
                failure_record["data"] = error.data
            write_last_run(
                services._state_dir(),
                failure_record,
            )
            raise
        except Exception as error:  # noqa: BLE001 - the timer must never fail silently
            write_last_run(
                services._state_dir(),
                attach(
                    {
                        "ok": False,
                        "at": _utc_now(),
                        "code": "UNEXPECTED",
                        "error": str(error),
                    }
                ),
            )
            raise
        record: JsonObject = attach(
            {
                "ok": True,
                "at": _utc_now(),
                "track": result.get("track"),
                "resolvedVersion": result.get("resolvedVersion"),
                "resolvedSha256": result.get("resolvedSha256"),
                "wheelInstalled": result.get("upgraded", False),
                "upgraded": bool(result.get("upgraded") and not result.get("restartRequired")),
                "restartRequired": result.get("restartRequired", False),
            }
        )
        if result.get("declinedDowngrade") is True:
            record["declinedDowngrade"] = True
            record["reason"] = result.get("reason")
        if "warning" in result:
            record["warning"] = result["warning"]
        if "restart" in result:
            record["restart"] = result["restart"]
        from mobe.cli.commands.upgrade.commands import _run_upgrade_steps

        record["upgradeSteps"] = _run_upgrade_steps(services)
        write_last_run(services._state_dir(), record)
        record["autoRestart"] = apply_pending_restart_when_idle(
            lambda: updates.spawn_pending_restart(services._state_dir())
        )
        write_last_run(services._state_dir(), record)
        return record

    services.runtime.execute(operation, json_output=json_output, allow_missing_home=True, ensure_daemon=False)
