"""Pending-restart state and install/restart process helpers."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any

from mobe.kernel import (
    DaemonLaunchResult,
    daemon_socket_absent,
    file_modes_are_significant,
    ipc_errors,
    package_source,
    spawn_kwargs as group_spawn_kwargs,
    terminate_process_tree,
)

from mobe.cli.commands.common.daemon_stop import (
    _observe_restart_process,
    old_pid_from,
)
from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import (
    DAEMON_START_HARD_CAP_SECONDS,
    JsonObject,
    _probe_reports_running,
)

FIRST_MIRROR_SECONDS = 600.0
STOP_SECONDS = 5.0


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


def _clear_pending_restart(expected: JsonObject) -> bool:
    return _updates().pending.clear_pending_restart(get_services()._state_dir(), expected)


def _settle_pending_restart(expected: JsonObject) -> bool:
    """True when ``expected`` no longer waits: cleared here, or already gone.

    A new daemon clears the record itself; another record is left alone.
    """

    return _clear_pending_restart(expected) or _read_pending_restart() is None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _installed_build() -> str | None:
    """The version on disk now, which may differ from what this process imported."""

    try:
        return _text(_updates().read_installation().version)
    except OSError:
        return None


def _restart_state(
    pending: JsonObject | None, daemon: JsonObject | None, installed: str | None
) -> str:
    """Is a restart owed?  The one rule for status, apply, upgrade and restart.

    ``daemon`` is a running daemon's answer, or None when there was none.

    * ``stopped``: no answer and nothing listens; the next start is current;
    * ``waiting``: it runs another build than the one on disk, or it is still
      the generation recorded as running when a restart became owed (the same
      version may have new contents);
    * ``applied``: it runs the installed build (with a pending record, from a
      provably new generation);
    * ``unverified``: cannot tell; a restart is recommended.

    The pending record never says which build is installed.
    """

    if daemon is None:
        absent = daemon_socket_absent(get_services()._socket_path())
        return "stopped" if absent else "unverified"
    version = _text(daemon.get("version"))
    comparable = version is not None and installed is not None
    if comparable and version != installed:
        return "waiting"
    if pending is None:
        return "applied" if comparable else "unverified"
    if comparable and _updates().pending.running_target_matches(
        {**pending, "version": installed}, daemon
    ):
        return "applied"
    before = pending.get("before") if isinstance(pending.get("before"), dict) else {}
    epoch, pid = _text(daemon.get("epoch")), daemon.get("pid")
    same_generation = (epoch is not None and epoch == before.get("epoch")) or (
        type(pid) is int and pid == before.get("pid")
    )
    return "waiting" if same_generation else "unverified"


def _probe_restart_state(
    pending: JsonObject | None, installed: str | None
) -> tuple[str, JsonObject | None]:
    """Ask the daemon once, briefly; return the state and its answer.

    The answer is None when no daemon answered as running, and empty when
    something answered or held the connection but could not be read.
    """

    services = get_services()
    try:
        probe = services._daemon_probe(timeout=1.0)
    except ipc_errors.DaemonUnavailableError:
        probe = {}
    except (
        ipc_errors.DaemonDisconnectedError,
        ipc_errors.IpcTimeoutError,
        services.CliError,
    ):
        return "unverified", {}
    nested = probe.get("daemon")
    daemon = None
    if _probe_reports_running(probe):
        daemon = nested if isinstance(nested, dict) else probe
    return _restart_state(pending, daemon, installed), daemon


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
            completed = _run_uv_install(
                uv, path, stage, suffix, resolved,
                source_is_users=updates.staging.records_index(root / "mobe" / "uv-receipt.toml"),
            )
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
    uv: str, path: Path, stage: Path, suffix: str, resolved: JsonObject, *, source_is_users: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Install from the package source that is fast now, and once more from another if uv fails.

    Both runs and the measurements share ``UV_INSTALL_TIMEOUT``. A mirror that is
    used first leaves time for the official source. ``resolved`` records the sources.
    The second run starts only in an emptied ``stage``, after the first one is gone.
    """

    updates = _updates()
    limit = updates.UV_INSTALL_TIMEOUT
    ends = time.monotonic() + limit
    try:
        child_env = updates.uv_install_environment()
        child_env.update(UV_TOOL_DIR=str(stage), UV_TOOL_BIN_DIR=str(stage / "entrypoints"))
        with updates.staging.install_guard(stage) as spawn_kwargs:
            command = [uv, "tool", "install", "--force", "--compile-bytecode", "--python",
                       sys.executable, str(path)]
            if source_is_users:
                choice = package_source.PackageSourceChoice(
                    package_source.OFFICIAL_SOURCE, "set by the user", chosen=False
                )
            else:
                choice = package_source.choose_package_source(child_env)
            if choice.chosen:
                limit = ends - time.monotonic()
                if choice.index_url is not None:
                    limit = min(limit, FIRST_MIRROR_SECONDS)
            completed, ended = _run_from_source(command, choice, child_env, limit, spawn_kwargs, resolved)
            failed = completed is None or completed.returncode
            if failed and ended and updates.staging.clear_attempt(stage, path):
                left = ends - time.monotonic() - package_source.LIMIT_SECONDS
                other = package_source.next_package_source(child_env, choice) if left > 0 else None
                if other is not None:
                    completed, _ = _run_from_source(
                        command, other, child_env, ends - time.monotonic(), spawn_kwargs, resolved
                    )
    except updates.UpdateProbeError as error:
        detail = str(error)
    except OSError as error:
        detail = updates.uv_install_failure_detail(launch_error=error)
    else:
        if completed is not None and not completed.returncode:
            return completed
        detail = (
            updates.uv_install_failure_detail(timeout=updates.UV_INSTALL_TIMEOUT)
            if completed is None
            else updates.uv_install_failure_detail(returncode=completed.returncode)
        )
    raise get_services().CliError("UPGRADE_FAILED", f"{detail}; {suffix}", resolved)


def _run_from_source(
    command: list[str],
    choice: package_source.PackageSourceChoice,
    environment: dict[str, str],
    timeout: float,
    spawn_options: dict[str, Any],
    resolved: JsonObject,
) -> tuple[subprocess.CompletedProcess[str] | None, bool]:
    """Run ``command`` with the index of ``choice``.

    The result is ``None`` if it ran out of time. The flag tells whether the
    command and its children are known to be gone.
    """

    if not choice.chosen:
        try:
            return subprocess.run(
                command, text=True, capture_output=True, check=False,
                env=environment, timeout=timeout, **spawn_options,
            ), False
        except subprocess.TimeoutExpired:
            return None, False
    resolved.setdefault("packageSources", []).append(
        {"name": choice.source.name, "reason": choice.reason, "seconds": round(choice.seconds, 3)}
    )
    if choice.index_url is None:
        return _run_owned(command, environment, timeout, spawn_options)
    completed, ended = _run_owned(
        command, {**environment, "UV_DEFAULT_INDEX": choice.index_url}, timeout, spawn_options
    )
    if completed is not None and not completed.returncode:
        _updates().staging.forget_index(
            Path(environment["UV_TOOL_DIR"]) / "mobe" / "uv-receipt.toml", choice.index_url
        )
    return completed, ended


def _run_owned(
    command: list[str], environment: dict[str, str], timeout: float, spawn_options: dict[str, Any]
) -> tuple[subprocess.CompletedProcess[str] | None, bool]:
    """Run ``command`` in its own process group and, unless it succeeds, end the whole group.

    The output goes to files: a child that outlives uv would keep a pipe open,
    and reading it would wait for that child.
    """

    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            command, stdout=stdout, stderr=stderr, env=environment,
            **group_spawn_kwargs(), **spawn_options,
        )
        ended = False
        try:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=timeout)
            code = process.poll()
        finally:
            if process.returncode != 0:
                ended = terminate_process_tree(
                    process, process.pid, stop_timeout=STOP_SECONDS, kill_timeout=STOP_SECONDS
                )
        if code is None:
            return None, ended
        output = []
        for stream in (stdout, stderr):
            stream.seek(0)
            output.append(stream.read().decode("utf-8", errors="replace"))
        return subprocess.CompletedProcess(command, code, *output), ended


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
