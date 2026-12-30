#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - One scenario per program, because every Agent runs in a terminal and there is no second way to start one.
# - A reply counts only when the program itself called harness_reply: the scripted model asks for the tool, and the
#   text arrives as the reply to that message.
# - The daemon restart is part of every scenario. The program must keep its session and must answer once more.
# - Exit code 2 (BLOCKED) means that a program or the Magpie under test is missing. It is never a pass.
"""Real Pi, Codex and Claude programs in terminals answer messages through a scripted model.

Needs ``pi``, ``codex`` and ``claude`` on PATH and MOBE_E2E_MAGPIE. No account and no real key is used.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import IsolatedDaemon, mobe_executable, teardown_guard
from _fake_provider import FakeProvider
from _terminal_agents import (
    HARNESSES,
    ModelPrerequisite,
    connector_row,
    desired_row,
    end_private_hc,
    missing_programs,
    model_under_test,
    stage_private_hc,
    start_agent,
    stop_agents,
    wait_until,
    worker_log_tail,
)
from _terminal_checks import pending, roundtrip

DRIVER = "driver"
SESSION_TIMEOUT_SECONDS = 30.0


def pending_messages(daemon: IsolatedDaemon, actor: str) -> Any:
    """What waits for *actor*, or why the daemon did not say; used while another failure is reported."""

    try:
        return pending(daemon, actor)
    except Exception as error:
        return repr(error)


def ask(daemon: IsolatedDaemon, name: str, word: str) -> None:
    text = roundtrip(daemon, DRIVER, name, f"Reply with exactly {word}", f"loopback-{name}-{word}")
    if text != word:
        raise AssertionError(f"{name} answered {text!r} instead of {word!r}")


def check(daemon: IsolatedDaemon, provider: FakeProvider, harness: str, workspace: Path) -> dict[str, Any]:
    name = f"worker-{harness}"
    started = time.monotonic()
    daemon.command("agent", "create", "--name", DRIVER, "--json")
    try:
        start_agent(daemon, harness, name, workspace)
        ask(daemon, name, "FIRST")
        session = wait_until(
            lambda: desired_row(daemon, harness, name).get("sessionRef"),
            f"the daemon to know the session of {harness}", timeout=SESSION_TIMEOUT_SECONDS,
        )

        daemon.stop()
        daemon.wait_stopped()
        daemon.start()
        wait_until(
            lambda: connector_row(daemon, harness, name).get("running") is True,
            f"{harness} to be running after the daemon restart",
        )
        ask(daemon, name, "SECOND")
        kept = desired_row(daemon, harness, name).get("sessionRef")
        if kept != session:
            raise AssertionError(f"{harness} changed its session over a daemon restart: {session!r} -> {kept!r}")
    except Exception as error:
        diagnostics = {
            "providerPaths": provider.requests[-12:],
            "driverPending": pending_messages(daemon, DRIVER),
            "workerPending": pending_messages(daemon, name),
            "workerLog": worker_log_tail(daemon, name),
        }
        error.add_note("loopback diagnostics:\n" + json.dumps(diagnostics, default=str)[-8000:])
        raise
    return {"harness": harness, "replies": 2, "restart": "same-session", "seconds": round(time.monotonic() - started, 2)}


def run(harness: str, executable: Path, root: Path) -> dict[str, Any]:
    daemon = IsolatedDaemon(executable, root / harness, f"e2e-loopback-{harness}")
    with model_under_test(daemon, scripted=True) as model, teardown_guard(
        lambda: stop_agents(daemon), daemon.stop, daemon.wait_stopped, lambda: end_private_hc(daemon),
        record=lambda detail: print(f"RESULT FAIL teardown {detail}", flush=True),
    ):
        stage_private_hc(daemon)
        daemon.start()
        return check(daemon, model.provider, harness, root / harness / "workspace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=HARNESSES, action="append", help="Check only this program; repeatable.")
    harnesses = tuple(parser.parse_args(argv).harness or HARNESSES)
    missing = missing_programs(harnesses)
    if missing:
        print("RESULT BLOCKED loopback programs missing from PATH: " + ", ".join(missing), file=sys.stderr)
        return 2
    executable = mobe_executable()
    results = []
    with tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as root:
        for harness in harnesses:
            try:
                results.append(run(harness, executable, Path(root)))
            except ModelPrerequisite as error:
                print(f"RESULT BLOCKED loopback-{harness} {error}", file=sys.stderr, flush=True)
                return 2
            print("PASS " + json.dumps(results[-1], sort_keys=True), flush=True)
    print(json.dumps({"ok": True, "scenarios": results}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
