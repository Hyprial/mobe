"""Operator settings commands."""

from __future__ import annotations

import typer
from mobe.cli.commands.common.groups import group

from mobe.cli.commands.common.services import get_services
from mobe.cli.commands.common.support import JsonObject

UPDATE_TRACK_KEY = "updateTrack"


config_app = group(
    help="Read and write operator switches in settings.json."
)

@config_app.command("set")
def config_set(
    key: str = typer.Argument(
        ...,
        help=(
            "Config key (supported: autoUpgrade, updateTrack, "
            "forwarding.mode, org.fetchSource, dispatch.reminder, modelBinding.operationLimit)."
        ),
    ),
    value: str = typer.Argument(
        ...,
        help=(
            "New value (autoUpgrade: true|false; updateTrack: "
            "stable|nightly|internal; forwarding.mode: off|auto|on; org.fetchSource: "
            "mesh|orgfs; "
            "dispatch.reminder: text, empty disables)."
        ),
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON only."),
) -> None:
    """Set an operator switch in settings.json.

    ``autoUpgrade`` gates the daemon's scheduled self-upgrade.  A script
    install (install.sh / install.ps1) upgrades automatically unless this is
    explicitly ``false``; developer installs never do.  The manual
    ``mobe daemon upgrade`` is an operator's explicit act and stays ungated.

    ``updateTrack`` is the script install's track.  It is stored in the
    installer receipt (``$XDG_CONFIG_HOME/mobe/install.json``), not in
    settings.json: it belongs to the installation, not to one home.

    ``forwarding.mode`` is the durable forwarding switch: ``auto`` (the
    default) forwards through the sidecar on a sidecar-joined home, ``off``
    disables it -- including any explicit or generated forwarding variables
    -- and ``on`` refuses to start the daemon without it.
    ``MOBE_FORWARDING`` in the daemon's environment still wins.  It takes
    effect on the next daemon start.
    """
    services = get_services()

    def operation() -> JsonObject:
        from mobe.daemon import ForwardingConfigurationError
        services = get_services()
        from mobe.daemon import updates
        from mobe.daemon import (
            FORWARDING_SETTINGS_KEY,
            write_forwarding_mode,
        )

        forwarding_key = f"{FORWARDING_SETTINGS_KEY}.mode"
        if key == "modelBinding.operationLimit":
            from mobe.daemon import write_model_binding_operation_limit

            try:
                limit = int(value)
                path = write_model_binding_operation_limit(limit, services._mobe_home())
            except (ValueError, OSError):
                raise services.CliError("INVALID_CONFIGURATION", "Invalid model binding operation limit or settings file.") from None
            return {"ok": True, "key": key, "value": limit, "path": str(path),
                    "appliesOn": "next new model configuration operation"}
        org_fetch_source_key = "org.fetchSource"
        if key == "dispatch.reminder":
            from mobe.daemon import write_workflow_reminder

            try:
                path = write_workflow_reminder(value, services._mobe_home())
            except ValueError as error:
                raise services.CliError("INVALID_CONFIGURATION", str(error)) from error
            return {
                "ok": True,
                "key": key,
                "value": value,
                "path": str(path),
            }
        if key == UPDATE_TRACK_KEY:
            track = value.strip().lower()
            if updates.current_install_kind() != updates.INSTALL_KIND_SCRIPT:
                raise services.CliError(
                    "INVALID_CONFIGURATION",
                    "updateTrack applies only to a script install (install.sh / "
                    "install.ps1); this is a developer install, upgrade it yourself",
                )
            try:
                receipt = updates.write_receipt_track(track)
            except (ValueError, OSError) as error:
                raise services.CliError("INVALID_CONFIGURATION", str(error)) from error
            return {
                "ok": True,
                "key": UPDATE_TRACK_KEY,
                "value": receipt.track,
                "path": str(receipt.path),
                "appliesOn": "next upgrade; an older track is not installed without --allow-downgrade",
            }
        if key == forwarding_key:
            try:
                path = write_forwarding_mode(value, services._mobe_home())
            except (ValueError, ForwardingConfigurationError) as error:
                raise services.CliError("INVALID_CONFIGURATION", str(error)) from error
            return {
                "ok": True,
                "key": forwarding_key,
                "value": value.strip().lower(),
                "path": str(path),
                "appliesOn": "next daemon start",
            }
        if key == org_fetch_source_key:
            from mobe.daemon import write_org_fetch_source

            try:
                path = write_org_fetch_source(value, services._mobe_home())
            except ValueError as error:
                raise services.CliError("INVALID_CONFIGURATION", str(error)) from error
            return {
                "ok": True,
                "key": org_fetch_source_key,
                "value": value.strip().lower(),
                "path": str(path),
                "appliesOn": "next org fetch",
            }
        if key not in updates.AUTOUPGRADE_KEY_ALIASES:
            raise services.CliError(
                "INVALID_CONFIGURATION",
                f"unknown config key {key!r}; supported: "
                + ", ".join(
                    (
                        *updates.AUTOUPGRADE_KEY_ALIASES,
                        UPDATE_TRACK_KEY,
                        forwarding_key,
                        org_fetch_source_key,
                        "dispatch.reminder",
                        "modelBinding.operationLimit",
                    )
                ),
            )
        normalized = value.strip().lower()
        if normalized not in ("true", "false"):
            raise services.CliError(
                "INVALID_CONFIGURATION",
                f"{updates.AUTOUPGRADE_SETTINGS_KEY} accepts true|false; "
                f"got {value!r}",
            )
        enabled = normalized == "true"
        try:
            path = updates.write_auto_upgrade(enabled, services._mobe_home())
        except ValueError as error:
            raise services.CliError("INVALID_CONFIGURATION", str(error)) from error
        return {
            "ok": True,
            "key": updates.AUTOUPGRADE_SETTINGS_KEY,
            "value": enabled,
            "path": str(path),
        }

    services.runtime.execute(
        operation,
        json_output=json_output,
        allow_missing_home=key == UPDATE_TRACK_KEY,
        ensure_daemon=key not in ("modelBinding.operationLimit", UPDATE_TRACK_KEY),
    )
