#!/usr/bin/env python3
# S8b (2026-12-07, t1rd ruling A applied to the remaining runners): the
# coordinator was a bare URI given a borrowed interactive binding through the
# retired ``session.register``.  After S9 the only formal entry that mints a
# write session is ``agent start``, so the coordinator is a created agent
# started as a daemon-managed headless member on the fake codex in plain
# ``complete`` mode (turns end, no flag is touched), using the E2E-016 member
# helpers.  The template is still derived explicitly, the PAC-journal wake is
# still read back by body (pending row, or turn the member took), and the
# runner still makes the one explicit completion with the minted session.
"""Real PAC-journal source over managed workflow requests and a started coordinator."""

from __future__ import annotations

from pathlib import Path
import runpy
import sys
import tempfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mobe.core.domain.pac.routine.templates import render_template
from mobe.kernel import TIERS
from _daemon_runner import IsolatedDaemon, mobe_executable, short_temp_root

ROUTINE = "pac-template-e2e"
ACTOR_NAME = "coordinator"


def main() -> int:
    root = Path(
        tempfile.mkdtemp(prefix="pac-journal-e2e-", dir=short_temp_root())
    ).resolve()
    daemon = IsolatedDaemon(mobe_executable(), root, "routine-template-pac-e2e")
    helpers = runpy.run_path(str(Path(__file__).with_name("run-selfdrive-routine.py")))
    helpers["install_member_harness"](daemon)
    started = False
    try:
        started = True
        daemon.start()
        workspace = root / "workspace"
        workspace.mkdir(mode=0o700)
        actor = daemon.command(
            "agent", "create", "--name", ACTOR_NAME,
            "--config", str(helpers["personality"](daemon)),
            "--cwd", str(workspace), "--json",
        )["agent"]["uri"]
        helpers["start_member"](daemon, ACTOR_NAME, workspace)
        session = helpers["worker_session"](daemon, actor)
        document = yaml.safe_load(
            render_template(
                "selfdrive",
                owner=actor,
                escalate_to="user:e2e",
                name=ROUTINE,
                interval="1m",
                idle_threshold="1s",
                tier_launches={tier: pool[0] for tier, pool in TIERS.items()},
            )
        )
        document.pop("produces")
        document["actor"] = actor
        path = root / "routine.yaml"
        path.write_text(yaml.safe_dump(document, allow_unicode=True))
        daemon.command("routine", "add", str(path), "--json")
        workflow = root / "waiting.yaml"
        workflow.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "name": "waiting",
                    "nodes": [
                        {
                            "id": "work",
                            "owner": actor,
                            "role": "dispatch",
                            "task": "Coordinate pending work.",
                            "timeout": "10m",
                        }
                    ],
                }
            )
        )
        graph = daemon.command("workflow", "run", str(workflow), "--yes", "--json")[
            "graphId"
        ]
        generated = daemon.wait(
            lambda: daemon.command("workflow", "list", "--json"),
            lambda value: any(r["routineName"] == ROUTINE for r in value["runs"]),
            timeout=120,
        )
        wake_graph = next(
            r["graphId"] for r in generated["runs"] if r["routineName"] == ROUTINE
        )
        def wake_body():
            for item in helpers["pending"](daemon, actor, session):
                if item.get("conversationId") != f"pac-{wake_graph}":
                    continue
                body = helpers["body_text"](daemon, item["messageId"], actor, session)
                if graph in body and "你被 routine 唤醒:" in body:
                    return body
            return None

        wake = daemon.wait(wake_body, lambda body: body is not None)
        assert actor in wake and "idle for" in wake
        node = daemon.command("workflow", "inspect", wake_graph, "--json")["nodes"][0]
        assert node["owner"] == actor and node["state"] == "requested"
        daemon.request(
            "workflow.complete",
            {
                "graphId": wake_graph,
                "nodeId": node["nodeId"],
                "requestId": node["requestId"],
                "reasonRef": "e2e:journal-wake",
                "actor": actor,
                "sessionRef": session,
            },
        )
        daemon.wait(
            lambda: daemon.command("workflow", "inspect", wake_graph, "--json"),
            lambda value: value["state"] == "completed",
        )
        assert daemon.command("routine", "remove", ROUTINE, "--json")["removed"]
        daemon.command("workflow", "cancel", graph, "--json")
    finally:
        if started:
            daemon.stop()
            daemon.wait_stopped()
    print(
        f"RESULT PASS ROUTINE-TEMPLATE-PAC managed assignment, exact URI, explicit flag, cleanup=PASS root={root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
