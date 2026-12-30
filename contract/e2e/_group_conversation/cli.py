"""Low-level CLI and IPC wrappers shared by the group-conversation scenario.

Every helper here talks to one isolated daemon through its public CLI or its
own socket.  Nothing reaches production: the daemon, home, socket and ports
come from the caller's daemon runner.  Moved from ``_send_links/cli.py`` in
T1b when the E2E-026/027 scenarios were deleted.  The Agents themselves come
from ``_workflow_agents.py``.
"""

from __future__ import annotations

import json
import subprocess
import time
from typing import Any


def run_cli(
    daemon: Any, *args: str, timeout: float = 30.0
) -> tuple[int, str, str, dict[str, Any] | None]:
    """Run one mobe command, returning rc, stdout, stderr and parsed JSON."""

    completed = subprocess.run(
        [str(daemon.executable), *args],
        env=daemon.env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    parsed: dict[str, Any] | None = None
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError:
        value = None
    if isinstance(value, dict):
        parsed = value
    return completed.returncode, completed.stdout, completed.stderr, parsed


def cli(daemon: Any, *args: str, exits: tuple[int, ...] = (0,), timeout: float = 30.0) -> dict[str, Any]:
    """Run one mobe command through the runner's asserting wrapper."""

    return daemon.command(*args, exits=exits, timeout=timeout)


def ipc(daemon: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """One raw daemon IPC call over the isolated socket."""

    return daemon.request(method, params)


def pending_rows(daemon: Any, actor: str, session_ref: str, *, fetched: bool = False) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"actor": actor, "sessionRef": session_ref}
    if fetched:
        params["fetched"] = True
    result = ipc(daemon, "message.pending.list", params)
    messages = result.get("messages")
    return [item for item in messages if isinstance(item, dict)] if isinstance(messages, list) else []


def pending_ids(daemon: Any, actor: str, session_ref: str, *, fetched: bool = False) -> list[str]:
    return [str(row["messageId"]) for row in pending_rows(daemon, actor, session_ref, fetched=fetched)]


def wait_for(description: str, probe, accept, *, timeout: float, interval: float = 0.25):
    """Poll ``probe`` until ``accept`` holds, or fail with the last reading."""

    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = probe()
        if accept(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"{description} did not happen within {timeout:g}s; last={last!r}")


def owner(daemon: Any) -> str:
    status = daemon.command("daemon", "status", "--json")
    daemon_status = status.get("daemon")
    value = daemon_status.get("owner") if isinstance(daemon_status, dict) else None
    if not isinstance(value, str) or not value:
        raise AssertionError(f"daemon owner missing from ps: {status}")
    return value
