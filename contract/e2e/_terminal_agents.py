# Decisions (#2464, 2026-12-25):
# - Every Agent program runs in a terminal of the daemon's private hc, and a terminal start refuses a key that was
#   entered directly. So the scripted model is reached the way a user reaches one: through a Magpie.
# - The Magpie under test is named by MOBE_E2E_MAGPIE and never looked up on PATH (see _model_gateway_fixture.py).
# - HOME and the XDG folders are the scenario's own, so no program reads a real sign-in or real settings.
# - Nothing waits for a program to become ready. The daemon types its line once the program can take it, so a message
#   sent right after the start is part of what is checked.
"""Real Claude, Codex and Pi Agents in terminals, answering through a scripted model."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon, desired_state_document, free_tcp_endpoint  # noqa: E402
from _fake_provider import FakeProvider  # noqa: E402
from _model_gateway_fixture import (  # noqa: E402
    MODEL,
    UPSTREAM,
    IsolatedMagpie,
    ModelPrerequisite,
    guard_role,
    magpie_binary,
)

HARNESSES = ("pi", "codex", "claude")
REPLY_TIMEOUT_SECONDS = 180.0
START_TIMEOUT_SECONDS = 90.0
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_FOREIGN_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "CODEX_", "OPENAI_", "PI_")


def loopback_no_proxy(environ: dict[str, str]) -> dict[str, str]:
    """Bypass any inherited proxy for loopback hosts, and only for them."""

    inherited = environ.get("NO_PROXY") or environ.get("no_proxy") or ""
    entries = [entry.strip() for entry in inherited.split(",") if entry.strip()]
    merged = ",".join([*_LOOPBACK_HOSTS, *(e for e in entries if e not in _LOOPBACK_HOSTS)])
    return {"NO_PROXY": merged, "no_proxy": merged}


def missing_programs(harnesses: tuple[str, ...] = HARNESSES) -> list[str]:
    return [name for name in harnesses if shutil.which(name) is None]


def git_workspace(path: Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, stdin=subprocess.DEVNULL, capture_output=True)


def stage_private_hc(daemon: IsolatedDaemon) -> bool:
    """Copy the pinned hc from PATH into the daemon's home; without it the daemon downloads its own."""

    from mobe.core.app.terminals import installed_hc_executable, load_bundled_hc_lock

    version = load_bundled_hc_lock().version
    hc = shutil.which("hc", path=daemon.env["PATH"])
    if hc is None:
        return False
    found = subprocess.run([hc, "--version"], env=daemon.env, capture_output=True, text=True, timeout=10, check=False)
    if found.stdout.strip() != f"hc {version}":
        return False
    executable = installed_hc_executable(version, Path(daemon.env["MOBE_HOME"]))
    executable.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    shutil.copy2(hc, executable)
    return True


class ScriptedModel:
    """A Magpie in front of the scripted model. Create it before the daemon starts; use it as a context manager."""

    def __init__(self, daemon: IsolatedDaemon, provider: FakeProvider) -> None:
        binary = magpie_binary()
        self.provider = provider
        user = daemon.root / "user"
        for name in [name for name in daemon.env if name.startswith(_FOREIGN_PREFIXES)]:
            del daemon.env[name]
        daemon.env.update(
            HOME=str(user),
            XDG_CONFIG_HOME=str(user / ".config"),
            XDG_CACHE_HOME=str(user / ".cache"),
            XDG_DATA_HOME=str(user / ".local/share"),
            XDG_STATE_HOME=str(user / ".local/state"),
            **loopback_no_proxy(daemon.env),
        )
        guard_role(daemon.env, daemon.root, binary, int(free_tcp_endpoint().rsplit(":", 1)[1]))
        self._magpie = IsolatedMagpie(binary, daemon.env, daemon.root / "magpie-serve.log")

    def __enter__(self) -> ScriptedModel:
        try:
            self._magpie.start()
            added = self._magpie.cli(
                "provider", "add", UPSTREAM, f"url={self.provider.openai_base_url}",
                "key=scripted-model-has-no-key", f"models={MODEL}",
            )
            if added.returncode != 0:
                raise ModelPrerequisite("the isolated Magpie did not add the scripted model")
        except BaseException:
            self._magpie.stop()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._magpie.stop()


def start_agent(daemon: IsolatedDaemon, harness: str, name: str, workspace: Path) -> None:
    """Create an Agent, connect it to the scripted model and start it in a terminal."""

    git_workspace(workspace)
    daemon.command("agent", "create", "--name", name, "--preferred-harness", harness, "--json")
    status = daemon.request("agent.model.status", {"name": name})
    daemon.command(
        "agent", "model", "configure", name, "--harness", harness, "--model", f"{UPSTREAM}/{MODEL}",
        "--binding-revision", "0", "--cell-revision", str(status["cell"]["revision"]),
        "--operation-id", f"scripted-{name}", "--json",
    )
    started = daemon.command(
        "agent", "start", harness, "--name", name, "--cwd", str(workspace), "--json", timeout=START_TIMEOUT_SECONDS
    )
    if started.get("ok") is not True or started.get("running") is not True:
        raise AssertionError(f"{harness} did not start: {started!r}")


def notices_seen(provider: FakeProvider, since: int = 0) -> int:
    """How often the daemon's typed line appears in the conversation the model last saw."""

    from mobe.core.app.terminals.notices import NOTICE

    return max((json.dumps(body).count(json.dumps(NOTICE)[1:-1]) for body in provider.request_bodies[since:]), default=0)


def agent_row(daemon: IsolatedDaemon, name: str) -> dict[str, Any]:
    rows = [row for row in daemon.ps().get("agents", []) if isinstance(row, dict) and row.get("actor") == name]
    if len(rows) != 1:
        raise AssertionError(f"expected one Agent {name!r}: {rows!r}")
    return rows[0]


def connector_row(daemon: IsolatedDaemon, harness: str, name: str) -> dict[str, Any]:
    """The Agent's program as the daemon sees it (``running``, ``pid``); empty when it has none."""

    for row in daemon.ps().get("connectors", []):
        if isinstance(row, dict) and (row.get("runtime"), row.get("name")) == (harness, name):
            return row
    return {}


def desired_row(daemon: IsolatedDaemon, harness: str, name: str) -> dict[str, Any]:
    """What the daemon would start again, with the program's own session in ``sessionRef``; empty when stopped."""

    for row in desired_state_document(daemon.root).get("providers", []):
        if isinstance(row, dict) and (row.get("provider"), row.get("name")) == (harness, name):
            return row
    return {}


def wait_until(predicate: Callable[[], Any], description: str, *, timeout: float = REPLY_TIMEOUT_SECONDS) -> Any:
    started = time.monotonic()
    last: Any = None
    while time.monotonic() - started < timeout:
        last = predicate()
        if last:
            return last
        time.sleep(0.25)
    elapsed = time.monotonic() - started
    raise AssertionError(f"timed out after {elapsed:.2f}s (budget {timeout:.2f}s): {description}; last={last!r}")


def worker_log_tail(daemon: IsolatedDaemon, name: str, limit: int = 6) -> list[Any]:
    """The daemon's own records of this Agent's start and end; they are gone when the temporary root is."""

    logs = Path(daemon.root) / "state" / "logs" / "workers"
    records: list[Any] = []
    for path in sorted(logs.glob(f"*{name}*.jsonl")) if logs.is_dir() else ():
        for line in path.read_text(errors="replace").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if str(record.get("event", "")).startswith(("worker.exited", "worker.readiness", "worker.start")):
                records.append(record)
    return records[-limit:]


def stop_agents(daemon: IsolatedDaemon) -> None:
    if os.path.exists(daemon.root / "state" / "daemon.sock"):
        daemon.command("agent", "stop", "--all", "--json", exits=(0, 1), timeout=60)


__all__ = [
    "HARNESSES",
    "REPLY_TIMEOUT_SECONDS",
    "ModelPrerequisite",
    "ScriptedModel",
    "agent_row",
    "connector_row",
    "desired_row",
    "git_workspace",
    "loopback_no_proxy",
    "missing_programs",
    "notices_seen",
    "stage_private_hc",
    "start_agent",
    "stop_agents",
    "wait_until",
    "worker_log_tail",
]
