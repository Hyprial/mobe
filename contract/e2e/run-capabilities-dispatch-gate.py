#!/usr/bin/env python3
"""CAPMX acceptance: three controlled checks through one real isolated daemon.

This runner uses the checkout's mobe executable and the installed Pi binary.  It
never substitutes a fake harness protocol, sends a model turn, or touches the
ambient ~/.mobe daemon/state. The daemon starts the interactive Pi member in
its private core using the pinned hc version available on PATH.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

import sys

# Stand on its own when loaded by path (spec_from_file_location in the CI
# baseline tests), not only when run as a script: the sibling helper module
# lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import (
    ROOT,
    IsolatedDaemon,
    mobe_executable,
    scenario_tempdir,
    short_temp_root,
    teardown_guard,
)

SCENARIO = "CAPMX-CONTROLLED"
HEADLESS = "capmx-headless"
INTERACTIVE = "capmx-interactive"
MODEL_PROVIDER = "kimi-coding"
MODEL = "k3"
EXPECTED_TIER = "strong"


def emit(check: str, value: object) -> None:
    print(
        "EVIDENCE "
        + check
        + " "
        + json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
        flush=True,
    )


def agent_by_name(listing: dict[str, Any], name: str) -> dict[str, Any]:
    agents = listing.get("agents")
    if not isinstance(agents, list):
        raise AssertionError(f"agent list returned no agents array: {listing}")
    matches = [
        row for row in agents
        if isinstance(row, dict) and row.get("actor") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"agent list did not contain exactly one {name!r}: {listing}")
    return matches[0]


def stage_private_hc(daemon: IsolatedDaemon) -> None:
    """Supply the daemon's private installation from the version-matched test binary."""
    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    version = load_bundled_hc_lock().version
    hc = shutil.which("hc", path=daemon.env["PATH"])
    if hc is None or subprocess.check_output(
        [hc, "--version"], env=daemon.env, text=True, timeout=10,
    ).strip() != f"hc {version}":
        raise AssertionError(f"CAPMX requires hc {version} on PATH")
    executable = installed_hc_executable(version, Path(daemon.env["MOBE_HOME"]))
    executable.parent.mkdir(parents=True, mode=0o700)
    shutil.copy2(hc, executable)


def main() -> int:
    executable = mobe_executable()
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout.strip()
    print(f"SUBJECT sha={sha} mobe={executable}", flush=True)

    with scenario_tempdir(SCENARIO.lower(), directory=short_temp_root()) as root:
        daemon = IsolatedDaemon(executable, root, "capmx-controlled-node")
        daemon.env = {key: value for key, value in daemon.env.items() if key in {
            "PATH", "LANG", "LC_ALL", "SYSTEMROOT", "PATHEXT", "TMPDIR", "TMP", "TEMP",
            "MOBE_OWNER", "MOBE_HOME", "MOBE_NODE_ID", "HARNESS_STATE_DIR",
            "MOBE_NETWORK_ISOLATED", "MOBE_PEER_DISCOVERY",
        }}
        daemon.env.update(HOME=str(root), USERPROFILE=str(root), TERM="xterm-256color")

        def stop_members() -> None:
            if (root / "state" / "daemon.sock").exists():
                daemon.command("agent", "stop", "--all", "--json")

        with teardown_guard(stop_members, daemon.stop, daemon.wait_stopped):
            daemon.start()
            stage_private_hc(daemon)

            # Acceptance 1: public headless startup followed by public agent list.
            started = daemon.command(
                "agent", "start", "pi", "--name", HEADLESS, "--headless",
                "--provider", MODEL_PROVIDER, "--model", MODEL, "--json", "--", "--approve",
                timeout=90,
            )
            listing = daemon.command("agent", "list", "--json")
            headless = agent_by_name(listing, HEADLESS)
            headless_caps = headless.get("capabilities")
            if not isinstance(headless_caps, dict):
                raise AssertionError(f"headless capabilities are not JSON: {headless}")
            if headless_caps.get("interactive") is not False:
                raise AssertionError(f"headless interactive fact changed: {headless_caps}")
            if headless_caps.get("tier") != EXPECTED_TIER:
                raise AssertionError(f"headless tier changed: {headless_caps}")
            emit("headless-agent-list", {"start": started, "agent": headless})
            print(
                f"RESULT PASS {SCENARIO} headless-agent-list "
                f"interactive=false tier={EXPECTED_TIER}",
                flush=True,
            )

            member = daemon.command(
                "agent", "start", "pi", "--name", INTERACTIVE,
                "--provider", MODEL_PROVIDER, "--model", MODEL, "--json", "--", "--approve", timeout=90,
            )
            if member.get("running") is not True or member.get("mode") != "interactive":
                raise AssertionError(f"interactive member did not start: {member}")
            listing = daemon.command("agent", "list", "--json")
            interactive = agent_by_name(listing, INTERACTIVE)
            interactive_caps = interactive.get("capabilities")
            if not isinstance(interactive_caps, dict):
                raise AssertionError(f"interactive capabilities are not JSON: {interactive}")
            if interactive_caps.get("interactive") is not True:
                raise AssertionError(f"interactive launch fact changed: {interactive_caps}")
            if interactive_caps.get("tier") != EXPECTED_TIER:
                raise AssertionError(f"interactive tier changed: {interactive_caps}")
            emit(
                "interactive-agent-list",
                {"start": member, "agent": interactive},
            )
            print(
                f"RESULT PASS {SCENARIO} interactive-agent-list "
                f"interactive=true tier={EXPECTED_TIER}",
                flush=True,
            )

            # Acceptance 3: a role=execute taskbook is refused before run creation.
            workflow = root / "execute-to-interactive.yaml"
            workflow.write_text(
                yaml.safe_dump(
                    {
                        "version": 2,
                        "name": "capmx-execute-interactive-refusal",
                        "nodes": [{"id": "work", "owner": interactive["uri"],
                                   "task": "controlled dispatch gate proof", "role": "execute"}],
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            refused = daemon.command(
                "workflow", "run", str(workflow),
                "--yes", "--json", exits=(1,),
            )
            if refused.get("code") != "DISPATCH_ROLE_MISMATCH":
                raise AssertionError(f"execute->interactive returned wrong result: {refused}")
            if "交互会话只做 plan/dispatch/review" not in str(refused.get("error")):
                raise AssertionError(f"role mismatch guidance changed: {refused}")
            runs = daemon.command("workflow", "list", "--json")
            if runs.get("runs") != []:
                raise AssertionError(f"refused dispatch allocated a workflow run: {runs}")
            emit("execute-interactive-refusal", {"refusal": refused, "runs": runs})
            print(
                f"RESULT PASS {SCENARIO} execute-interactive-refusal "
                "code=DISPATCH_ROLE_MISMATCH runs=0",
                flush=True,
            )

    print(
        f"RESULT PASS {SCENARIO} checks=3 isolated=1 fake_harness=0 cleanup=1 sha={sha}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"RESULT FAIL {SCENARIO} {error}", flush=True)
        raise SystemExit(1) from error
