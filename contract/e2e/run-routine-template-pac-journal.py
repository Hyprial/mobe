#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - The coordinator is a real Pi in a terminal, and only its model is scripted (_workflow_agents.py). The wake is what
#   its own harness_read returned. The model leaves it alone, so the runner makes the one explicit completion under the
#   session that ``agent start`` printed.
# - Without Pi or Magpie the result is BLOCKED.
"""Real PAC-journal source over managed workflow requests and a started coordinator."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mobe.core.domain.pac.routine.templates import render_template
from mobe.kernel import TIERS
from _daemon_runner import IsolatedDaemon, mobe_executable, short_temp_root
from _terminal_agents import stopped_afterwards
from _workflow_agents import create_worker, missing_prerequisites, start_worker, working_model

ROUTINE = "pac-template-e2e"
ACTOR_NAME = "coordinator"


def main() -> int:
    if missing := missing_prerequisites():
        print(f"RESULT BLOCKED ROUTINE-TEMPLATE-PAC {'; '.join(missing)}", flush=True)
        return 2
    root = Path(
        tempfile.mkdtemp(prefix="pac-journal-e2e-", dir=short_temp_root())
    ).resolve()
    daemon = IsolatedDaemon(mobe_executable(), root, "routine-template-pac-e2e")
    with working_model(daemon) as model:
        run(root, daemon, model)
    print(
        f"RESULT PASS ROUTINE-TEMPLATE-PAC managed assignment, exact URI, explicit flag, cleanup=PASS root={root}"
    )
    return 0


def run(root, daemon, model) -> None:
    with stopped_afterwards(daemon):
        daemon.start()
        actor = create_worker(daemon, ACTOR_NAME)
        model.left_alone.add(actor)
        session = start_worker(daemon, ACTOR_NAME, root / "workspace")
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
            return next((m["body"] for m in model.received(actor) if m.get("conversationId") == f"pac-{wake_graph}"
                         and graph in m["body"] and "你被 routine 唤醒:" in m["body"]), None)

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


if __name__ == "__main__":
    raise SystemExit(main())
