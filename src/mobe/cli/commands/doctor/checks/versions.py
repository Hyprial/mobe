"""Doctor check: the CLI and the daemon it talks to are the same build (#1584).

Decision (t1rd 2026-12-21): a mismatch only warns. An upgrade that has not
restarted the daemon yet is a legitimate moment of skew, and the daemon keeps
serving; the warning names both versions and the way forward. A daemon whose
``ps`` carries no version is not judged.
"""

from __future__ import annotations

from mobe import __version__
from mobe.cli.commands.common.support import JsonObject


def cli_daemon_version_doctor_check(result: JsonObject) -> JsonObject | None:
    """Compare this CLI's package version with the daemon's from ``ps``."""

    daemon = result.get("daemon")
    version = daemon.get("version") if isinstance(daemon, dict) else None
    if not isinstance(version, str) or not version:
        return None
    if version == __version__:
        return {
            "name": "cli-daemon-version",
            "status": "ok",
            "detail": f"CLI and daemon are the same build ({version})",
        }
    return {
        "name": "cli-daemon-version",
        "status": "warn",
        "detail": f"CLI {__version__} differs from daemon {version}",
        "action": {
            "command": "mobe daemon restart",
            "description": (
                "Restart the daemon if it still runs an older build after an upgrade. "
                "If this CLI is the odd one out, run the mobe that belongs to the daemon's "
                "installation (check which mobe comes first on PATH)."
            ),
        },
    }
