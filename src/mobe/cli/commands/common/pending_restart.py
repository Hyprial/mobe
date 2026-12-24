"""Pending-restart state and install/restart process helpers."""

from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import socket
import subprocess
import sys
from typing import Any

from mobe.kernel import DaemonLaunchResult, file_modes_are_significant, ipc_errors

from mobe.cli.commands.common.daemon_stop import (
    _observe_restart_process,
    old_pid_from,
)
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import (
    DAEMON_START_HARD_CAP_SECONDS,
    JsonObject,
)

def _updates():
    from mobe.daemon import updates

    return updates


def clear_update_environment(environment: dict[str, str]) -> None:
    """Keep installer routing out of a new daemon process."""
    _updates().clear_update_environment(environment)


def _pending_restart_path() -> Path:
    services = get_services()
    return services._state_dir() / _updates().pending.PENDING_RESTART_FILE


def _read_pending_restart() -> JsonObject | None:
    try:
        return _updates().pending.read_pending_restart(get_services()._state_dir())
    except OSError:
        return None


def _write_pending_restart(record: JsonObject) -> None:
    _updates().pending.write_pending_restart(get_services()._state_dir(), record)


def _clear_pending_restart(expected: JsonObject) -> None:
    _updates().pending.clear_pending_restart(get_services()._state_dir(), expected)


def _clear_pending_restart_if_unchanged(expected: JsonObject) -> bool:
    pending_mod = _updates().pending
    state_dir = get_services()._state_dir()
    with pending_mod.restart_state_lock(state_dir):
        if pending_mod.read_pending_restart(state_dir) != expected:
            return False
        (state_dir / pending_mod.PENDING_RESTART_FILE).unlink(missing_ok=True)
        return True


def _running_target_matches(pending: JsonObject, running: JsonObject) -> bool:
    return _updates().pending.running_target_matches(pending, running)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _installed_version_from_receipt() -> str | None:
    try:
        receipt = _updates().read_install_receipt()
    except OSError:
        return None
    version = getattr(receipt, "installed_version", None) if receipt is not None else None
    return _text(version)


def _utc_time(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(_text(value) or "")
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _receipt_installed_at() -> datetime | None:
    try:
        receipt = _updates().read_install_receipt()
    except OSError:
        return None
    install = receipt.record.get("install") if receipt is not None else None
    return _utc_time(install.get("installed_at")) if isinstance(install, dict) else None


def _pending_is_superseded(pending: JsonObject, installed_version: str | None) -> bool:
    """True only when the receipt names another version and was written later.

    An older receipt, or a time missing on either side, proves nothing: the
    pending record then stands, so a restart that is still owed is never hidden.
    """

    target = _text(pending.get("version"))
    if not target or not installed_version or target == installed_version:
        return False
    recorded = _utc_time(pending.get("installedAt"))
    installed = _receipt_installed_at()
    return recorded is not None and installed is not None and installed > recorded


def _pending_restart_verdict(
    pending: JsonObject,
    probe: JsonObject,
    *,
    installed_version: str | None = None,
) -> str:
    """Judge one daemon answer against the pending record; shared by status, apply, upgrade, and restart.

    When a later install receipt records a version that differs from
    ``pending["version"]``, the pending record has been superseded:
    * ``applied``: daemon reports the installed version (no restart owed);
    * ``waiting``: daemon reports a different version (restart still owed);
    * ``unverified``: daemon version cannot be read.

    Otherwise (same version, an older receipt, or no readable version or time)
    the original rules apply unchanged:
    * ``applied``: the shared running-target rule daemon startup also uses --
      the daemon reports the target version from a generation other than the
      recorded one (a new epoch; a new pid only for a record without epoch);
    * ``waiting``: the recorded generation still answers (same pid or epoch),
      or a daemon reports a version other than the target;
    * ``unverified``: anything else -- a missing version, epoch or target.
      A new pid alone is never enough.
    """

    daemon = probe.get("daemon") if isinstance(probe.get("daemon"), dict) else probe
    effective_installed = (
        _text(installed_version)
        if installed_version is not None
        else _installed_version_from_receipt()
    )
    if _pending_is_superseded(pending, effective_installed):
        version = _text(daemon.get("version"))
        if version is None:
            return "unverified"
        return "applied" if version == effective_installed else "waiting"
    if _running_target_matches(pending, daemon):
        return "applied"
    recorded = pending.get("before") if isinstance(pending.get("before"), dict) else {}
    recorded_epoch = _text(recorded.get("epoch"))
    target = _text(pending.get("version"))
    pid = daemon.get("pid")
    epoch = _text(daemon.get("epoch"))
    version = _text(daemon.get("version"))
    if target is None:
        return "unverified"
    same_pid = isinstance(pid, int) and not isinstance(pid, bool) and pid == recorded.get("pid")
    if same_pid or (epoch is not None and epoch == recorded_epoch):
        return "waiting"
    if version is not None and version != target:
        return "waiting"
    return "unverified"


def _install_channel_wheel(
    *,
    uv: str,
    wheel: Any,
    resolved: JsonObject,
    tool_dir: str,
    receipt: Any = None,
) -> tuple[subprocess.CompletedProcess[str], Any]:
    """Verify the download, install privately and commit the checked tool and receipt."""
    services = get_services()
    updates = _updates()
    suffix = f"track={wheel.track} wheel={wheel.name}"
    try:
        root = Path(tool_dir)
        root = root.resolve(strict=True) if ".." in root.parts else root.absolute()
        with updates.staging.staging_directory(root) as stage:
            try:
                path = updates.download_wheel(wheel, stage)
            except updates.UpdateProbeError as error:
                raise services.CliError("UPGRADE_CHECK_FAILED", str(error), resolved) from error
            completed = _run_uv_install(uv, path, stage, suffix, resolved)
            with updates.installation_lock():
                if receipt is not None and updates.read_install_receipt() != receipt:
                    raise OSError("installation or track changed while preparing the upgrade")
                with updates.staging.activate(stage / "mobe", root / "mobe", wheel.version):
                    installed = updates.read_installation()
                    if installed.version != wheel.version:
                        raise services.CliError(
                            "UPGRADE_VERSION_MISMATCH",
                            f"uv installed {installed.version} but the track offered {wheel.version}; "
                            f"not restarting onto it. {suffix}",
                            {**resolved, "installedVersion": installed.version},
                        )
                    _record_install(root, wheel)
    except (OSError, ValueError) as error:
        raise services.CliError(
            "UPGRADE_REPORT_FAILED", f"could not publish {wheel.version}: {error}", resolved,
        ) from error
    return completed, installed


def _run_uv_install(
    uv: str, path: Path, stage: Path, suffix: str, resolved: JsonObject,
) -> subprocess.CompletedProcess[str]:
    updates = _updates()
    try:
        child_env = updates.uv_install_environment()
        child_env.update(UV_TOOL_DIR=str(stage), UV_TOOL_BIN_DIR=str(stage / "entrypoints"))
        with updates.staging.install_guard(stage) as spawn_kwargs:
            completed = subprocess.run(
                [uv, "tool", "install", "--force", "--compile-bytecode", "--python",
                 sys.executable, str(path)],
                text=True,
                capture_output=True,
                check=False,
                env=child_env,
                timeout=updates.UV_INSTALL_TIMEOUT,
                **spawn_kwargs,
            )
    except updates.UpdateProbeError as error:
        detail = str(error)
    except subprocess.TimeoutExpired:
        detail = updates.uv_install_failure_detail(timeout=updates.UV_INSTALL_TIMEOUT)
    except OSError as error:
        detail = updates.uv_install_failure_detail(launch_error=error)
    else:
        if not completed.returncode:
            return completed
        detail = updates.uv_install_failure_detail(returncode=completed.returncode)
    raise get_services().CliError("UPGRADE_FAILED", f"{detail}; {suffix}", resolved)


def _record_install(root: Path, wheel: Any) -> None:
    check_execute_mode = file_modes_are_significant()
    interpreter = root / "mobe" / (
        "bin/python" if check_execute_mode else "Scripts/python.exe"
    )
    if not interpreter.is_file() or (
        check_execute_mode and not os.access(interpreter, os.X_OK)
    ):
        raise OSError(f"tool interpreter is missing or not executable: {interpreter}")
    _updates().write_install_receipt(
        track=wheel.track,
        wheel_asset_name=wheel.name,
        wheel_sha256=wheel.sha256,
        installed_version=wheel.version,
        tool_dir=str(root),
    )


def _verify_restart_verdict(
    launched: object,
    *,
    before_pid: int | None,
    before_epoch: str | None,
    installed_version: str | None,
) -> DaemonLaunchResult:
    """Judge direct and supervised restarts from the same daemon facts."""

    services = get_services()
    if not isinstance(launched, DaemonLaunchResult):
        raise services.CliError(
            "INVALID_RESPONSE",
            "daemon launch returned an unexpected result shape",
        )
    if launched.running is not True:
        raise services.CliError(
            "INVALID_RESPONSE", "restarted daemon did not report running"
        )
    after_pid = launched.pid
    if not isinstance(after_pid, int) or after_pid <= 0:
        raise services.CliError(
            "INVALID_RESPONSE", "restarted daemon did not report a valid pid"
        )
    after_epoch = launched.epoch
    after_version = launched.status.get("version")
    if not isinstance(after_epoch, str) or not after_epoch:
        raise services.CliError(
            "INVALID_RESPONSE", "restarted daemon did not report a valid epoch"
        )
    if not isinstance(after_version, str) or not after_version:
        raise services.CliError(
            "INVALID_RESPONSE", "restarted daemon did not report its version"
        )
    unchanged_identity: list[str] = []
    if before_pid is not None and after_pid == before_pid:
        unchanged_identity.append("pid")
    if before_epoch is not None and after_epoch == before_epoch:
        unchanged_identity.append("epoch")
    if unchanged_identity:
        raise services.CliError(
            "INVALID_RESPONSE",
            "old daemon is still answering after restart; unchanged "
            f"{' and '.join(unchanged_identity)} "
            f"(pid={after_pid}, epoch={after_epoch})",
        )
    if installed_version is not None and after_version != installed_version:
        raise services.CliError(
            "INVALID_RESPONSE",
            "answering daemon reports version "
            f"{after_version}, expected installed version {installed_version}",
        )
    return launched


def restart_daemon(
    result: JsonObject,
    *,
    before_pid: int | None,
    before_epoch: str | None = None,
    installed_version: str | None = None,
    stop: bool = True,
) -> DaemonLaunchResult:
    """Shared restart skeleton: graceful stop, survivor bookkeeping, launch, verdicts.

    F5 (2026-10-12, Allen direct ruling): ``mobe daemon restart`` and
    ``_restart_daemon_onto_install`` (upgrade + ``upgrade apply``)
    carried near-identical stop/survivor/launch/verdict blocks -- the
    2026-08-30/31 incident discipline lived in two places that had already
    drifted once in wording. This is the one copy; the callers keep their
    own result shapes and post-success bookkeeping.

    - ``result`` receives ``stopWarning`` / ``survivingOldProcess`` exactly
      as before; R2 (owner ruling 2026-11-19) removed ``survivorAlert``: a
      survivor is recorded in the failure marker and sent nowhere.
    - ``before_pid=None`` (no before daemon to be fresh against) skips the
      fresh-pid verdict.
    - ``stop=False`` skips the graceful stop entirely (``mobe daemon restart``
      with no running daemon never attempted a stop; keep it that way).
    - Z-8c (2026-11-15): the launch runs with ``autoinstall=False`` -- a
      restart keeps the supervision state it started with and never
      registers a service unit.

    Returns the typed launch answer. Raises ``CliError(INVALID_RESPONSE)``
    on shape/running/freshness verdict failures. Stop errors are recorded,
    never fatal -- that is the point of the annotations below.
    """
    services = get_services()

    from mobe.cli.commands.daemon.service import (
        restart_supervised_daemon,
    )

    try:
        supervised = restart_supervised_daemon(
            before_pid,
            timeout_seconds=DAEMON_START_HARD_CAP_SECONDS,
        )
    except services.CliError as error:
        if error.code in {"SERVICE_SUPERVISION_LOST", "SERVICE_OWNERSHIP_REFUSED"}:
            result["supervision"] = "lost"
            error_data = error.data if isinstance(error.data, dict) else {}
            restart_data = error_data.get("restart")
            if isinstance(restart_data, dict):
                reason = restart_data.get("reason")
                if isinstance(reason, str):
                    result["supervisionReason"] = reason
            if "supervisionReason" not in result:
                result["supervisionReason"] = (
                    "supervisor-ownership-refused"
                    if error.code == "SERVICE_OWNERSHIP_REFUSED"
                    else "supervisor-custody-lost"
                )
        raise
    if supervised is not None:
        result["supervision"] = "supervised"
        launched = supervised
    else:
        result["supervision"] = "unsupervised"
        launched = None

    if launched is None and stop:
        try:
            services._stop_daemon_gracefully()
        except (services.CliError, ipc_errors.TransientDaemonError) as stop_error:
            # ⚠️ A stop that times out says we stopped watching. It does not
            # say the daemon will not exit -- it has its own guarantee, and on
            # 2026-08-31 the outgoing process did exit, seconds after this
            # branch had already abandoned the upgrade. Nothing launched a
            # replacement, and production was down 56 minutes.
            #
            # 🔑 The launcher below usually adjudicates: the replacement takes
            # `daemon.lock`, and fails loudly if the old daemon still holds it.
            # Giving up here traded a *possible* failure for a *certain*
            # absence.
            #
            # ⛔ But that adjudication is on the **lock**, and there is one
            # shape where the lock is free while the old process is not gone:
            # 2026-08-30, teardown finished, the lock came back, `daemon.json`
            # moved -- and the process lived on for nine hours holding 106
            # descendants that blocked the replacement's bootstrap. In that
            # shape the replacement acquires the lock happily and nothing about
            # the launch looks wrong. So the launcher cannot be relied on here;
            # that is what DAEMON_STOP_SURVIVOR exists to say, and why it does
            # not share this path's silence.
            result["stopWarning"] = str(stop_error)
            if stop_error.code == "DAEMON_STOP_SURVIVOR":
                # Still launch -- refusing would trade a possible failure for a
                # certain absence again, and the claim that the launch is futile
                # is not one anyone has verified. What changes is that a person
                # hears about it in minutes rather than in nine hours, which was
                # the actual cost that day.
                result["survivingOldProcess"] = True
                survivor = services._describe_survivor(old_pid_from(stop_error))
                try:
                    # ⛔ No `start_failure` argument, on purpose: a survivor is
                    # not a start failure, so the question does not apply. The
                    # key is left out; passing `None` would assert "we looked
                    # for this launch's daemon.start.failed and found none", a
                    # search this branch never runs. The omission is the honest
                    # record, and it keeps `null` meaning only "looked and there
                    # was none" on the restart-failure path below.
                    services.write_failure_marker(
                        state_dir=services._state_dir(),
                        host=socket.gethostname(),
                        summary="旧 daemon 拆解完成但进程没有退出",
                        detail=f"{stop_error}\n{survivor}",
                    )
                except OSError:
                    pass
    # Upgrade adjudication uses the existing 120 second startup hard cap as
    # one bounded observation window.  The ordinary 30 second value is an
    # idle-progress budget for interactive start feedback, not evidence that
    # a live replacement failed.  Production 0.5.5 reached serving at 2m28s
    # after that idle window had already raised a false failure; the hard cap
    # is the repository's named absolute startup bound and is deliberately not
    # extended here.
    if launched is None:
        launched = services._launch_daemon_process(
            ready_timeout=DAEMON_START_HARD_CAP_SECONDS,
            autoinstall=False,
        )
    # F2 (2026-09-04): direct launch and supervisor custody must not grow
    # separate verdicts. Both feed this one typed fact check.
    return _verify_restart_verdict(
        launched,
        before_pid=before_pid,
        before_epoch=before_epoch,
        installed_version=installed_version,
    )


def _restart_daemon_onto_install(
    result: JsonObject,
    *,
    before: JsonObject,
    installed_version: str,
    resolved: JsonObject,
    confirmation_via: str | None = None,
) -> JsonObject:
    """Restart the running daemon onto the version already installed.

    Shared by the upgrade path and ``mobe daemon upgrade apply`` (the
    person-confirmed restart of an upgrade that was installed without one).
    """
    from mobe.daemon import latest_start_failure, restart_failure_detail, start_failure_line
    services = get_services()

    restart_result: JsonObject = {
        "attempted": True,
        "restarted": False,
        "reason": "daemon restart did not complete",
        "before": before,
    }
    restart_started_at: datetime | None = None
    try:
        # Parent-side wall clock is captured immediately before the restart
        # skeleton (whose only launch primitive is the child generation this
        # bound is for). Every event from that generation must be at or after
        # this lower bound; prior daemon generations are therefore ineligible
        # for the failure diagnosis even when they are the last matching line.
        now = datetime.now(UTC)
        # DaemonLogger serializes milliseconds. Floor the parent boundary to
        # that same precision so an event emitted later in this millisecond is
        # not made to look earlier merely by JSON timestamp truncation.
        restart_started_at = now.replace(microsecond=now.microsecond // 1000 * 1000)
        launched = restart_daemon(
            restart_result,
            before_pid=before["pid"],
            before_epoch=before["epoch"],
            installed_version=installed_version,
        )
        after_pid = launched.pid
    except (services.CliError, ipc_errors.TransientDaemonError, OSError) as error:
        restart_result["reason"] = f"daemon restart failed: {error}"
        failure: JsonObject = {
            "upgradeCompleted": True,
            "upgraded": True,
            **resolved,
            "restart": restart_result,
        }
        # ⭐ Write the fact down, *then* try to tell someone -- in that order,
        # never the reverse. The send can fail with nobody left to notice: there
        # is no daemon at this point, and the network is one of the things that
        # may be broken. On 2026-08-31 this exact failure sat in the autoupdate
        # status for 56 minutes; what was missing was not the record, it was the
        # notice. Both halves, and this order.
        manager_unavailable = restart_result.get("supervisionReason") in (
            "manager-command-unavailable", "manager-command-failed",
        )
        if manager_unavailable:
            failure.update(wheelInstalled=True, upgradeCompleted=False, upgraded=False,
                           restartRequired=True, restartHint="mobe daemon restart")
            if confirmation_via is None:
                try:
                    _write_pending_restart({
                        "track": resolved.get("track"), "version": installed_version,
                        "wheel": resolved.get("resolvedWheel"), "sha256": resolved.get("resolvedSha256"),
                        "before": before, "resolved": resolved, "installedAt": now.isoformat(),
                    })
                except OSError as pending_error:
                    failure["pendingRecordError"] = str(pending_error)
        summary = f"{installed_version} 已安装，但 daemon 重启失败"
        start_failure = (
            latest_start_failure(
                services._state_dir() / "logs" / "daemon.jsonl",
                started_at=restart_started_at,
            )
            if restart_started_at is not None
            else None
        )
        host = socket.gethostname()
        # ⭐ The marker is what an unattended failure leaves behind, and it is
        # read by someone who does not already know to open daemon.jsonl. So it
        # gets the same cause line the alert gets, rendered by the same
        # function (⛔ never a second copy of the format).
        #
        # ⛔ The process state stays out on purpose: it is observed *below*, and
        # the write must stay ahead of that observation. Adding it here would
        # mean moving this write after `_observe_restart_process`, which is the
        # ordering this block exists to preserve.
        marker_detail = (
            f"daemon restart failed: {error}\n{start_failure_line(start_failure)}"
        )
        marker: Path | None
        try:
            marker = services.write_failure_marker(
                state_dir=services._state_dir(),
                host=host,
                summary=summary,
                detail=marker_detail,
                start_failure=start_failure,
            )
        except OSError as marker_error:
            # Said out loud rather than swallowed: "the marker is missing" and
            # "there was nothing to mark" must not look the same afterwards.
            marker = None
            failure["failureMarker"] = {
                "written": False,
                "reason": str(marker_error),
            }
        else:
            failure["failureMarker"] = {"written": True, "path": str(marker)}
        # The durable failure fact is now on disk. Re-observe this exact child
        # immediately before sending so the owner sees its current state, not
        # the state at the end of the progress-based readiness wait.
        process_observation = _observe_restart_process(error)
        detail = restart_failure_detail(
            error=str(error),
            start_failure=start_failure,
            process=process_observation,
        )
        failure["detail"] = detail
        raise services.CliError(
            "UPGRADE_RESTART_FAILED",
            f"wheel {installed_version} installed, but daemon restart failed: {error}"
            + ("; restart pending: mobe daemon restart" if manager_unavailable else ""),
            failure,
        ) from error

    restart_result.update(
        {
            "restarted": True,
            "reason": "installed wheel changed; running daemon restarted",
            "after": {
                "pid": after_pid,
                "epoch": launched.epoch,
                "version": installed_version,
            },
        }
    )
    # 3c116ad2 (P1): the launch answer proves only the serving boundary.
    # Restore runs on the daemon's own thread and reports through ping's
    # phase, so confirmation reads that phase -- once, without waiting here:
    # ``reconciled`` is the daemon's own "restore settled" verdict, and
    # anything else (or no answer) leaves the restart honestly unconfirmed
    # for the reporter to act on.  The serving wait above stays as small as
    # it is -- restore time does not go back into the launch budget.
    from mobe.cli.commands.upgrade.commands import (
        _pending_connector_count,
        _read_restore_phase,
    )

    phase = _read_restore_phase()
    if phase == "reconciled":
        restart_result["confirmed"] = True
    else:
        pending = _pending_connector_count()
        restart_result["confirmed"] = False
        restart_result["reason"] = (
            f"restore in progress, {pending} connectors pending"
            if pending is not None
            else "restore in progress"
        )
    result.update({"restartRequired": False, "restart": restart_result})
    if confirmation_via is not None:
        from mobe.cli.commands.daemon.restart import (
            _record_autoupdate_restart_confirmation,
        )

        _record_autoupdate_restart_confirmation(
            via=confirmation_via,
            after={
                "running": True,
                "pid": after_pid,
                "epoch": launched.epoch,
                "version": installed_version,
            },
        )
    return result
