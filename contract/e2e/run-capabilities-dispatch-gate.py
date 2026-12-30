#!/usr/bin/env python3
"""CAPMX acceptance: two controlled checks through one real isolated daemon.

This runner uses the checkout's mobe executable and the installed Pi binary.  It
never substitutes a fake harness protocol, sends a model turn, or touches the
ambient ~/.mobe daemon/state. The daemon starts the interactive Pi member in
its private core using the pinned hc version available on PATH.

The second check sends a ``role=execute`` task to that terminal Agent: it must
create a run.
"""

from __future__ import annotations

import json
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
from _terminal_agents import end_private_hc, model_under_test, stage_private_hc

SCENARIO = "CAPMX-CONTROLLED"
INTERACTIVE = "capmx-interactive"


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

        with model_under_test(daemon, scripted=True) as model, teardown_guard(
            stop_members, daemon.stop, daemon.wait_stopped, lambda: end_private_hc(daemon),
            record=lambda detail: print(f"RESULT FAIL {SCENARIO} teardown {detail}", flush=True),
        ):
            daemon.start()
            if not stage_private_hc(daemon):
                raise AssertionError("CAPMX requires the pinned hc version on PATH")

            member = daemon.command(
                "agent", "start", "pi", "--name", INTERACTIVE,
                "--model", model.name, "--json", "--", "--approve", timeout=90,
            )
            if member.get("running") is not True or not member.get("terminal"):
                raise AssertionError(f"interactive member did not start: {member}")
            listing = daemon.command("agent", "list", "--json")
            interactive = agent_by_name(listing, INTERACTIVE)
            interactive_caps = interactive.get("capabilities")
            if not isinstance(interactive_caps, dict):
                raise AssertionError(f"interactive capabilities are not JSON: {interactive}")
            if interactive_caps.get("interactive") is not False:
                raise AssertionError(f"interactive launch fact changed: {interactive_caps}")
            if (interactive_caps.get("model"), interactive_caps.get("tier")) != (model.name, None):
                raise AssertionError(f"interactive model or tier changed: {interactive_caps}")
            emit(
                "interactive-agent-list",
                {"start": member, "agent": interactive},
            )
            print(
                f"RESULT PASS {SCENARIO} interactive-agent-list "
                f"interactive=false model={model.name} tier=none",
                flush=True,
            )

            workflow = root / "execute-to-terminal.yaml"
            workflow.write_text(
                yaml.safe_dump(
                    {
                        "version": 2,
                        "name": "capmx-execute-terminal",
                        "nodes": [{"id": "work", "owner": interactive["uri"],
                                   "task": "controlled dispatch gate proof", "role": "execute"}],
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            accepted = daemon.command("workflow", "run", str(workflow), "--yes", "--json")
            runs = daemon.command("workflow", "list", "--json")
            if len(runs.get("runs") or []) != 1:
                raise AssertionError(f"dispatch to a terminal agent made no single run: {runs}")
            emit("execute-terminal", {"accepted": accepted, "runs": runs})
            print(f"RESULT PASS {SCENARIO} execute-terminal runs=1", flush=True)

    print(
        f"RESULT PASS {SCENARIO} checks=2 isolated=1 fake_harness=0 cleanup=1 sha={sha}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"RESULT FAIL {SCENARIO} {error}", flush=True)
        raise SystemExit(1) from error
