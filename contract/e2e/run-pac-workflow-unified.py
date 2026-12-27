#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - Every Agent is a real Pi in a terminal, and only its model is scripted (_workflow_agents.py). So a step is done only
#   when the Agent read its message and called workflow_complete or workflow_fail itself.
# - One attempt means that the model was asked once to act on the step, and that the message reached the official id of
#   the Agent that the workflow made.
# - An Agent of a workflow or a routine is gone when its program is and the daemon has no row for it. The runner notes
#   the process numbers while the work goes on, because a finished Agent no longer has one.
# - The step limit is two minutes, because a new Agent starts a real program first.
# - The refusal without a home is checked before anything prepares that home, also before the model connection.
# - Without Pi or Magpie the result is BLOCKED.
"""Isolated CLI and daemon gate for workflows and routines; the Agents are real, the model is scripted."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

import yaml

from mobe.kernel import is_agent_id_segment, parse_agent_uri

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _daemon_runner import IsolatedDaemon
from _terminal_agents import ScriptedModel, desired_row, stopped_afterwards
from _workflow_agents import FAIL_TASK, create_worker, missing_prerequisites, start_worker, worker_pid, working_model

ROOT = Path(__file__).resolve().parents[2]


def wait(label, predicate, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError(f"timed out: {label}")


def pid_gone(pid):
    try:
        os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True


def agent_uri(daemon, name):
    agents = daemon.command("agent", "list", "--json")["agents"]
    for agent in agents:
        if agent.get("actor") == name:
            uri = agent.get("uri")
            if isinstance(uri, str) and is_agent_id_segment(uri.rsplit(":", 1)[-1]):
                return uri
    raise AssertionError(f"agent {name!r} has no canonical id address: {agents!r}")


def note_programs(daemon, seen):
    """Add the running programs of *daemon* to *seen*, by Agent name."""

    for row in daemon.ps().get("connectors", []):
        if isinstance(row, dict) and row.get("runtime") == "pi" and type(row.get("pid")) is int:
            seen.setdefault(row.get("name"), row["pid"])


def assert_one_failed_attempt(graph_id, name, worker, calls):
    """*worker* failed because its own Agent said so, once; *calls* are the calls of the scripted model."""

    assert worker.get("state") == "failed" and worker.get("reasonRef") == "failed:work", (
        f"expected the failure that the Agent reported, got {worker.get('state')!r}/{worker.get('reasonRef')!r}"
    )
    attempts = [(tool, receiver) for tool, arguments, receiver in calls if arguments.get("graphId") == graph_id]
    assert [tool for tool, _receiver in attempts] == ["workflow_fail"], f"expected exactly one attempt: {attempts!r}"
    logical = parse_agent_uri(worker["owner"])
    received = parse_agent_uri(attempts[0][1])
    assert received is not None and is_agent_id_segment(received[2]), f"no official receiver: {attempts!r}"
    assert logical is not None and logical[2] == name and received[:2] == logical[:2], (
        f"the receiver does not belong to {worker['owner']!r}: {attempts!r}"
    )


def main():
    if missing := missing_prerequisites():
        print(f"RESULT BLOCKED E2E-015 PAC-WORKFLOW-UNIFIED {'; '.join(missing)}", flush=True)
        return 2
    root = Path(tempfile.mkdtemp(prefix="pac-full-", dir=os.environ.get("MOBE_E2E_ROOT", "/tmp")))
    executable = Path(
        os.environ.get("MOBE_BIN", str(ROOT / ".venv/bin/mobe"))
    ).resolve()
    daemon = IsolatedDaemon(executable, root, "pac-test", listen="", connect="")
    daemon.use_test_org_registry()
    preflight = root / "preflight.yaml"
    preflight.write_text("version: 2\nname: preflight\nnodes: [{id: work, task: Check.}]\n")
    refused = daemon.command("workflow", "run", str(preflight), "--yes", "--json", exits=(1,))
    assert refused.get("code") == "MOBE_HOME_NOT_INITIALIZED"
    assert not (root / "home").exists()
    with working_model(daemon) as model:
        graph = run(root, daemon, model)
    print(f"RESULT PASS PAC-WORKFLOW-UNIFIED root={root} graph={graph} cleanup=PASS", flush=True)
    return 0


def run(root, daemon, model):
    seen = {}
    print(f"Evidence folder: {root}", flush=True)
    with stopped_afterwards(daemon):
        result = daemon.command("init", "--no-service", "--listen", "", "--connect", "", "--json")
        ping = wait(
            "daemon restore",
            lambda: (
                p
                if (p := daemon.request("ping", {}))
                .get("restore", {})
                .get("complete", p.get("ready", True))
                else None
            ),
        )
        print(
            json.dumps(
                {"root": str(root), "init": result.get("ok"), "pid": ping.get("pid")}
            ),
            flush=True,
        )
        daemon.command("agent", "create", "--name", "org-anchor", "--json")
        org = f"group-pac-unified-{uuid4().hex[:8]}"
        org = daemon.create_org(org)
        daemon.command("org", "acl", "grant", org, "org-anchor", "--json")
        path = root / "workflow.yaml"
        path.write_text("""version: 2
name: isolated-chain
defaults:
  launch: {harness: pi, model: SCRIPTED}
  timeout: 120s
nodes:
  - {id: build, task: Build the isolated fixture.}
  - {id: review, task: Review the isolated fixture., after: [build]}
""".replace("SCRIPTED", ScriptedModel.name))
        plan = daemon.command("workflow", "plan", str(path), "--json")["plan"]
        assert plan["onFailure"] == "terminate"
        run = daemon.command(
            "workflow",
            "run",
            str(path),
            "--operation-key",
            "isolated-chain",
            "--yes",
            "--json",
        )
        graph = run["graphId"]
        status = wait(
            "workflow completion",
            lambda: (
                note_programs(daemon, seen)
                or (s := daemon.command("workflow", "inspect", graph, "--json"))["state"] in {"completed", "failed"}
                and s
            ),
            timeout=240,
        )
        assert status["state"] == "completed", status
        assert all(n["state"] == "done" for n in status["nodes"])
        db_path = root / "state/pac-graph.sqlite3"

        def reclaimed():
            with closing(sqlite3.connect(db_path)) as db:
                return (
                    db.execute(
                        "SELECT COUNT(*) FROM actor_activations WHERE graph_id=? AND desired='down' AND op='done'",
                        (graph,),
                    ).fetchone()[0]
                    == 2
                )

        wait("both owned workers reclaimed", reclaimed)
        with closing(sqlite3.connect(db_path)) as db:
            owned_names = [
                r[0]
                for r in db.execute(
                    "SELECT actor_name FROM nodes WHERE graph_id=? AND kind='actor'",
                    (graph,),
                )
            ]
        assert set(owned_names) <= set(seen), f"no program was seen for one of {owned_names}: {seen}"
        wait("owned worker PIDs gone", lambda: all(pid_gone(seen[name]) for name in owned_names))
        replay = daemon.command(
            "workflow",
            "run",
            str(path),
            "--operation-key",
            "isolated-chain",
            "--yes",
            "--json",
        )
        assert replay["graphId"] == graph
        with closing(sqlite3.connect(root / "state/workflows.sqlite3")) as legacy:
            assert legacy.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
            try:
                legacy.execute("INSERT INTO runs DEFAULT VALUES")
            except sqlite3.IntegrityError as error:
                assert "WORKFLOW_RETIRED" in str(error)
            else:
                raise AssertionError("legacy write barrier is missing")
        borrowed_uri = create_worker(daemon, "borrowed")
        borrowed_session = start_worker(daemon, "borrowed", root / "borrowed-workspace")
        borrowed_pid = worker_pid(daemon, "borrowed")
        borrowed_file = root / "borrowed.yaml"
        borrowed_file.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "name": "borrowed",
                    "defaults": {"timeout": "120s"},
                    "nodes": [
                        {
                            "id": "work",
                            "task": "Check borrowed lifecycle.",
                            "owner": borrowed_uri,
                        }
                    ],
                }
            )
        )
        borrowed_graph = daemon.command(
            "workflow", "run", str(borrowed_file), "--yes", "--json"
        )["graphId"]
        wait(
            "borrowed task complete",
            lambda: (
                daemon.command("workflow", "inspect", borrowed_graph, "--json")["state"]
                == "completed"
            ),
        )
        os.kill(borrowed_pid, 0)
        assert worker_pid(daemon, "borrowed") == borrowed_pid
        assert desired_row(daemon, "pi", "borrowed").get("sessionRef") == borrowed_session
        with closing(sqlite3.connect(db_path)) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM nodes WHERE graph_id=? AND kind='actor'",
                    (borrowed_graph,),
                ).fetchone()[0]
                == 0
            )

        failure_file = root / "failure.yaml"
        failure_file.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "name": "reported-failure",
                    "defaults": {
                        "launch": {"harness": "pi", "model": ScriptedModel.name},
                        "timeout": "120s",
                    },
                    "nodes": [{"id": "work", "task": FAIL_TASK}],
                }
            )
        )
        failure_graph = daemon.command(
            "workflow", "run", str(failure_file), "--yes", "--json"
        )["graphId"]
        wait(
            "reported failure",
            lambda: (
                note_programs(daemon, seen)
                or daemon.command("workflow", "inspect", failure_graph, "--json")["state"]
                == "failed"
            ),
            timeout=120,
        )
        failed_status = daemon.command("workflow", "inspect", failure_graph, "--json")
        failed_worker = next(node for node in failed_status["nodes"] if node["nodeId"] == "work")
        with closing(sqlite3.connect(db_path)) as db:
            failed_name = db.execute(
                "SELECT actor_name FROM nodes WHERE graph_id=? AND kind='actor'",
                (failure_graph,),
            ).fetchone()[0]
        assert failed_name in seen, f"no program was seen for {failed_name}: {seen}"
        wait("failed worker reclaimed", lambda: pid_gone(seen[failed_name]))
        assert_one_failed_attempt(failure_graph, failed_name, failed_worker, model.calls)

        routine_file = root / "routine.yaml"
        routine_file.write_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "mode": "scheduled",
                    "name": "coordinate",
                    "schedule": {"interval": "60s"},
                    "launch": {"harness": "pi", "model": ScriptedModel.name},
                    "task": "Coordinate this isolated occurrence.",
                    "on_task_timeout": {
                        "action": "escalate",
                        "escalate_to": "user:e2e",
                    },
                }
            )
        )
        daemon.command("routine", "add", str(routine_file), "--json")
        coordinator_pid = wait(
            "routine coordinator running",
            lambda: note_programs(daemon, seen) or seen.get("routine-coordinate"), timeout=90,
        )

        def occurrence_complete():
            with closing(sqlite3.connect(db_path)) as db:
                return db.execute(
                    "SELECT graph_id FROM workflow_graphs WHERE routine_name='coordinate' AND state='completed'"
                ).fetchone()

        occurrence = wait("scheduled occurrence", occurrence_complete, timeout=150)[0]
        os.kill(coordinator_pid, 0)
        assert (
            daemon.command("workflow", "inspect", occurrence, "--json")["nodes"][0][
                "owner"
            ]
            == agent_uri(daemon, "routine-coordinate")
        )
        coordinator = daemon.command("routine", "status", "coordinate", "--json")
        assert coordinator["name"] == "coordinate", coordinator
        assert parse_agent_uri(coordinator["produces"]) == (
            daemon.env["MOBE_OWNER"], daemon.node_id, "routine-coordinate"
        ), coordinator
        removed = daemon.command("routine", "remove", "coordinate", "--json")
        assert removed["removed"] is True, removed
        wait("routine coordinator reclaimed", lambda: pid_gone(coordinator_pid))
        borrowed_routine = yaml.safe_load(routine_file.read_text())
        borrowed_routine.pop("launch")
        borrowed_routine.update(name="borrowed-routine", actor=borrowed_uri)
        routine_file.write_text(yaml.safe_dump(borrowed_routine))
        daemon.command("routine", "add", str(routine_file), "--json")
        daemon.command("routine", "remove", "borrowed-routine", "--json")
        os.kill(borrowed_pid, 0)
        daemon.command("agent", "stop", "borrowed", "--json")
        wait("borrowed Agent stopped", lambda: pid_gone(borrowed_pid))
        daemon.stop()
        daemon.wait_stopped()
        daemon.command("init", "--no-service", "--listen", "", "--connect", "", "--json")
        restored = daemon.command("workflow", "inspect", graph, "--json")
        assert restored["state"] == "completed"
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("SELECT COUNT(*) FROM workflow_graphs").fetchone()[0] == 4
            assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    return graph


if __name__ == "__main__":
    raise SystemExit(main())
