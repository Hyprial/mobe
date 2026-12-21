"""Low-level CLI and IPC wrappers shared by the group-conversation scenario.

Every helper here talks to one isolated daemon through its public CLI or its
own socket.  Nothing reaches production: the daemon, home, socket and ports
come from the caller's daemon runner.  Moved from ``_send_links/cli.py`` in
T1b when the E2E-026/027 scenarios were deleted.  In S8b the session-lease
helpers (the retired ``session.register`` plus a heartbeat thread) gave way
to daemon-started members (``_fake_codex_member``): the session pair is the
one the daemon mints for the member it launches.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from _fake_codex_member import MEMBER_START_TIMEOUT, install_fake_codex, minted_session, start_arguments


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


def install_members(daemon: Any) -> Path:
    """Put the recording fake ``codex`` on the daemon's PATH; return the member personality.

    Call before the daemon starts: it launches the members with its own PATH.
    """

    turns = daemon.root / "member-turns"
    return install_fake_codex(daemon.root, daemon.env, member_turns=turns)


def delivered_turn(daemon: Any, session: str, row: str) -> Path:
    """Wait for this row in the current member session, including after restart."""
    marker = daemon.root / "member-turns" / hashlib.sha256(f"{session}/{row}".encode()).hexdigest()
    wait_for("member turn for the requested inbox row", marker.exists, bool, timeout=12, interval=0.05)
    return marker


def start_member(daemon: Any, name: str, cwd: Path) -> None:
    """Start one created agent as a daemon-managed headless member."""

    cwd.mkdir(parents=True, exist_ok=True)
    started = daemon.command(*start_arguments(name, cwd), timeout=MEMBER_START_TIMEOUT)
    if started.get("ok") is not True or started.get("running") is not True:
        raise AssertionError(f"member {name!r} did not start: {started}")


def worker_session(daemon: Any, actor: str, *, after: float = 0.0) -> str:
    """The newest session ref the daemon minted for a carrier of *actor* after *after*."""

    return minted_session(daemon.root, actor, after=after)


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


def agent_uri(daemon: Any, name: str) -> str:
    """Use the registered agent's official address instead of inventing one."""

    agents = cli(daemon, "agent", "list", "--json").get("agents", [])
    record = next((item for item in agents if item.get("actor") == name), None)
    uri = record.get("uri") if isinstance(record, dict) else None
    if not isinstance(uri, str) or not uri.startswith("agent:") or ":a." not in uri:
        raise AssertionError(f"agent {name!r} did not publish an id address: {record}")
    return uri


def owner(daemon: Any) -> str:
    status = daemon.command("daemon", "status", "--json")
    daemon_status = status.get("daemon")
    value = daemon_status.get("owner") if isinstance(daemon_status, dict) else None
    if not isinstance(value, str) or not value:
        raise AssertionError(f"daemon owner missing from ps: {status}")
    return value
