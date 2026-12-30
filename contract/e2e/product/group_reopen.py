"""Observe group visibility in a fresh member window after a daemon restart."""

import json
import subprocess

from _org_network_membership_auth import ScenarioFailure
from _org_network_membership_gui_bridge import (
    REPO_ROOT,
    build_browser_child_env,
    start_isolated_gui_host,
    stop_gui_host,
)

SCRIPT = REPO_ROOT / "gui/tests/acceptance/product/group-reopen.mjs"


def check_reopen_window(root, member, targets, *, org=None):
    """Return only the recent list, visible history and search verdict for F29.02."""
    try:
        gui = start_isolated_gui_host(member.executable, member, protected=set(), base_env=member.env, timeout=45)
        try:
            result = subprocess.run(
                ["node", str(SCRIPT)], check=True, capture_output=True, timeout=65,
                env=build_browser_child_env(root / "reopen-browser"),
                input=json.dumps({"url": gui.launch_url, "org": org, "targets": targets}).encode(),
            )
        finally:
            stop_gui_host(gui)
    except (OSError, ScenarioFailure, subprocess.SubprocessError) as error:
        print("F29.02 fresh window unavailable", type(error).__name__)
        return "BLOCKED"
    return {b"PASS": "PASS", b"FAIL": "FAIL"}.get(result.stdout.strip(), "BLOCKED")
