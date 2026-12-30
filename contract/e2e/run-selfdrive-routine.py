#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - The duty actor is a real Pi in a terminal, and only its model is scripted (_workflow_agents.py). It reads every
#   message itself. The model then leaves it alone, so the runner makes the one explicit completion.
# - What the Agent was handed is what its own harness_read returned. Nothing here reads for it.
# - The runner completes under the ``sessionRef`` that ``agent start`` printed. The session stays the same after the
#   daemon restart, and the runner checks that.
# - Without Pi, Taskwarrior or Magpie the result is BLOCKED.
"""E2E-016: real Taskwarrior source, explicit PAC completion and slot dedup."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

import yaml

import sys

# Stand on its own when loaded by path (spec_from_file_location in the CI
# baseline tests), not only when run as a script: the sibling helper module
# lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import IsolatedDaemon, mobe_executable, short_temp_root
from _terminal_agents import desired_row, stopped_afterwards
from _workflow_agents import create_worker, missing_prerequisites, start_worker, worker_pid, working_model

ROUTINE = "e2e-selfdrive"
ACTOR_NAME = "duty-driver"


def main() -> int:
    if missing := missing_prerequisites("task"):
        print(f"RESULT BLOCKED E2E-016 {'; '.join(missing)}", flush=True)
        return 2
    root = Path(
        tempfile.mkdtemp(prefix="mobe-e2e-016-", dir=short_temp_root())
    ).resolve()
    daemon = IsolatedDaemon(mobe_executable(), root, "sd-e2e016-node")
    data = root / "taskdata"
    data.mkdir()
    taskrc = root / "taskrc"
    taskrc.write_text(f"data.location={data}\nconfirmation=off\n")
    daemon.env.update(TASKDATA=str(data), TASKRC=str(taskrc))
    with working_model(daemon) as model:
        run(root, daemon, model)
    print(
        f"RESULT PASS E2E-016 source flags, ordinary-reply control, slot dedup, restart, cleanup=PASS root={root}"
    )
    return 0


def run(root, daemon, model) -> None:
    with stopped_afterwards(daemon):

        def task(*args):
            result = subprocess.run(
                ["task", *args],
                env=daemon.env,
                text=True,
                capture_output=True,
                timeout=30,
            )
            assert result.returncode == 0, result.stderr
            return result.stdout

        task("add", "Review source-mode dispatch", "+selfdrive", "+dispatch")
        task("add", "Untagged control")
        tasks = json.loads(task("+selfdrive", "-blocked", "export"))
        assert len(tasks) == 1
        assert {"selfdrive", "dispatch"}.issubset(tasks[0].get("tags", [])), tasks
        task_uuid = tasks[0]["uuid"]
        daemon.start()
        actor = create_worker(daemon, ACTOR_NAME)
        model.left_alone.add(actor)
        assert daemon.command("routine", "list", "--json")["routines"] == []
        (home,) = daemon.request("agent.home-census", {"actor": ACTOR_NAME})["agents"]
        assert home["homeProvisioned"] and home["uri"] == actor, home
        cell = daemon.request("agent.cell.get", {"name": ACTOR_NAME})["cell"]
        assert {"ref": actor, "role": "harness"} in cell["members"], cell
        session = start_worker(daemon, ACTOR_NAME, root / "workspace")
        sent = daemon.command(
            "message", "send", "--from", "user:e2e", "--to", actor, "--summary", "Before routine registration",
            "Message to the unbound agent", "--json",
        )
        first = daemon.wait(
            lambda: next((m for m in model.received(actor) if m["messageId"] == sent["messageId"]), None),
            lambda item: item is not None, timeout=60,
        )
        assert first["body"] == "Message to the unbound agent", first
        spec = {
            "version": 2,
            "mode": "source",
            "name": ROUTINE,
            "actor": actor,
            "schedule": {"interval": "60s"},
            "source": {"kind": "taskwarrior", "filter": "+selfdrive -blocked"},
            "policy": {
                "routes": [{"tag": "dispatch", "target": "self"}],
                "default": "escalate",
                "task_template": "Coordinate {{task.description}} (task {{task.uuid}}).",
            },
            "limits": {"max_in_flight": 1},
            "on_task_timeout": {"action": "escalate", "escalate_to": "user:e2e"},
        }
        path = root / "routine.yaml"
        path.write_text(yaml.safe_dump(spec))
        other = daemon.command("agent", "create", "--name", "retired-duty-agent", "--json")["agent"]
        retired = root / "retired-duty.yaml"
        retired.write_text(yaml.safe_dump({
            "version": 2, "mode": "scheduled", "name": "retired-duty", "actor": other["uri"],
            "schedule": {"interval": "15m"}, "task": "Isolated auxiliary duty.",
            "on_task_timeout": {"action": "escalate", "escalate_to": "user:e2e"},
        }))
        daemon.command("routine", "add", str(retired), "--json")
        daemon.command("routine", "add", str(path), "--json")
        assert daemon.command("routine", "remove", "retired-duty", "--json")["removed"]
        remaining = daemon.command("routine", "list", "--json")["routines"]
        assert [r["name"] for r in remaining] == [ROUTINE], remaining

        def routine_dispatch():
            """The one workflow message that the Agent read and whose body names this task uuid."""

            return next((m for m in model.received(actor) if str(m.get("conversationId", "")).startswith("pac-wf-")
                         and task_uuid in m["body"]), None)

        message = daemon.wait(
            routine_dispatch, lambda item: item is not None, timeout=120
        )
        assert message["conversationId"].startswith("pac-wf-")
        assert all("Untagged control" not in m["body"] for m in model.received(actor))

        def runs():
            records = [
                r
                for r in daemon.command("workflow", "list", "--json")["runs"]
                if r["routineName"] == ROUTINE
            ]
            with closing(sqlite3.connect(root / "state" / "pac-graph.sqlite3")) as database:
                operation_keys = {
                    row[0]: row[1]
                    for row in database.execute(
                        "SELECT graph_id, operation_key FROM graphs "
                        "WHERE graph_id IN (SELECT graph_id FROM workflow_graphs "
                        "WHERE routine_name = ?)",
                        (ROUTINE,),
                    )
                }
            return [
                {**record, "operationKey": operation_keys[record["graphId"]]}
                for record in records
            ]

        assert len(runs()) == 1
        graph = runs()[0]["graphId"]
        daemon.command(
            "message",
            "send",
            "--from",
            actor,
            "--to",
            actor,
            "--conversation",
            message["conversationId"],
            "--reply-to",
            message["messageId"],
            "--summary",
            "DONE this reply is not completion",
            "DONE this reply is not completion",
            "--json",
        )
        status = daemon.command("workflow", "inspect", graph, "--json")
        node = status["nodes"][0]
        assert status["state"] == "running" and node["flag"] is False
        assert node["requestId"] and node["deadlineMs"] > 0, node
        daemon.command("routine", "pause", ROUTINE, "--json")
        daemon.stop()
        daemon.wait_stopped()
        daemon.start()
        daemon.wait(lambda: desired_row(daemon, "pi", ACTOR_NAME).get("sessionRef"), lambda ref: ref == session)
        daemon.wait(lambda: daemon.request("ping", {}), lambda ping: ping.get("restore", {}).get("complete", True), timeout=90)
        os.kill(worker_pid(daemon, ACTOR_NAME), 0)
        paused = daemon.command("routine", "status", ROUTINE, "--json")
        assert paused["enabled"] is False and [run["runId"] for run in paused["inFlight"]] == [graph], paused
        restored = daemon.command("workflow", "inspect", graph, "--json")
        assert restored["state"] == "running", restored
        restored_node = restored["nodes"][0]
        for field in ("nodeId", "requestId", "deadlineMs"):
            assert restored_node[field] == node[field], restored_node
        daemon.request(
            "workflow.complete",
            {
                "graphId": graph,
                "nodeId": node["nodeId"],
                "requestId": node["requestId"],
                "reasonRef": "e2e:source-result",
                "actor": actor,
                "sessionRef": session,
            },
        )
        daemon.wait(
            lambda: daemon.command("workflow", "inspect", graph, "--json"),
            lambda value: value["state"] == "completed",
        )
        assert (
            daemon.command("workflow", "inspect", graph, "--json")["nodes"][0][
                "reasonRef"
            ]
            == "e2e:source-result"
        )
        outcome = daemon.wait(
            lambda: daemon.command("routine", "status", ROUTINE, "--json"),
            lambda value: "done" in value.get("outcomes", []),
            timeout=120,
        )
        assert outcome["enabled"] is False and not outcome["inFlight"], outcome
        assert outcome["outcomes"] == ["done"], outcome
        records = runs()
        assert [run["graphId"] for run in records] == [graph], records
        daemon.command("routine", "resume", ROUTINE, "--json")
        operation_keys = [run["operationKey"] for run in records]
        assert all(
            key.removeprefix("workflow:").startswith(
                f"routine:{ROUTINE}:{task_uuid}:"
            )
            for key in operation_keys
        )
        assert len(operation_keys) == len(set(operation_keys)), (
            "the same admitted source slot was dispatched more than once: "
            f"{operation_keys}"
        )
        first_key = next(run["operationKey"] for run in records if run["graphId"] == graph)
        assert operation_keys.count(first_key) == 1, operation_keys
        # A later source slot may create another run; only replay of the same
        # slot is forbidden by #919.
        removed = daemon.command("routine", "remove", ROUTINE, "--json")
        assert removed.get("removed") is True, removed
        assert any(item.get("uri") == actor for item in daemon.command("agent", "list", "--json")["agents"])


if __name__ == "__main__":
    raise SystemExit(main())
