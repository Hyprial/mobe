"""``mobe socialware install`` placeholder and upgrade helpers."""

from __future__ import annotations

from mobe.cli.commands.common.services import get_services

from mobe.kernel import ipc_errors
import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.common.support import JsonObject, _probe_reports_running


socialware_app = group(
    help="Install and manage socialware applications (coming soon)."
)


@socialware_app.command(
    "install",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def install(
    names: list[str] = typer.Argument(None, help="Accepted and ignored."),
    yes: bool = typer.Option(False, "--yes", help="Accepted and ignored."),
    check: bool = typer.Option(False, "--check", help="Accepted and ignored."),
    force: bool = typer.Option(False, "--force", help="Accepted and ignored."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Application installation is retired; this entry will return in a future release.

    The application install system (catalog, artifact download, manifests,
    receipts and command mounting) was removed on 2026-10-03.  The command
    name stays reserved so scripts fail loudly with COMING_SOON instead of
    an unknown-command error; every argument and option is accepted and
    ignored, and the command never reports success.
    """
    services = get_services()

    def operation() -> JsonObject:
        services = get_services()
        raise services.CliError(
            "COMING_SOON", "mobe socialware install is coming soon"
        )

    services.runtime.execute(operation, json_output=json_output, allow_missing_home=True, ensure_daemon=False)


def _running_daemon_before_upgrade(version: str) -> JsonObject | None:
    services = get_services()
    try:
        # The pre-restart snapshot needs ONE number, the pid, and must not
        # hang on the actor projection: on 2026-09-05 03:17 this asked ``ps``
        # (77 actors x N desired-state loads, card 259) and the 15 s budget
        # expired, so autoupdate self-locked on exactly the build that fixed
        # the storm (card b9872e94).  ``_daemon_probe`` asks ping -- light,
        # answered mid-restore, no actor snapshot -- and falls back to ``ps``
        # only for a daemon older than the ping contract.  The normal IPC
        # budget stays: a loaded daemon still gets its 15 s to answer ping.
        status = services._daemon_probe(timeout=15.0)
    except ipc_errors.DaemonUnavailableError:
        return None
    if not _probe_reports_running(status):
        return None
    daemon = status.get("daemon") if isinstance(status.get("daemon"), dict) else status
    pid = daemon.get("pid")
    epoch = daemon.get("epoch")
    reported_version = daemon.get("version")
    if not isinstance(pid, int) or pid <= 0:
        raise services.CliError("INVALID_RESPONSE", "running daemon did not report a valid pid")
    if not isinstance(epoch, str) or not epoch:
        raise services.CliError(
            "INVALID_RESPONSE", "running daemon did not report a valid epoch"
        )
    if not isinstance(reported_version, str) or not reported_version:
        raise services.CliError(
            "INVALID_RESPONSE", "running daemon did not report its version"
        )
    return {"pid": pid, "epoch": epoch, "version": reported_version}


def _prime_post_install_restart_imports() -> frozenset[str]:
    """Load shell-owned backend/GUI modules and this CLI's own restart tail."""

    import sys

    from mobe.shell import prime_post_install_imports
    from mobe.cli.commands.daemon.restart import (
        _record_autoupdate_restart_confirmation,
    )
    from mobe.cli.commands.daemon.service import (
        restart_supervised_daemon,
    )
    from mobe.daemon import ServiceManager as _ServiceManager

    _ = (
        _record_autoupdate_restart_confirmation,
        restart_supervised_daemon,
        _ServiceManager,
    )
    primed = set(prime_post_install_imports())
    primed.update(
        name for name in sys.modules if name == "mobe" or name.startswith("mobe.")
    )
    return frozenset(primed)
