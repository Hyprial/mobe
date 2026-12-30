"""Isolated daemon and IPC helpers shared by subprocess tests."""

from __future__ import annotations

from tests.support.runtime.environment import assert_root_local_environment, isolated_environment

import inspect
import json
import os
import shlex
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio

from mobe.core.app.terminals.client.rpc import HcClient, probe_socket_alive
from mobe.kernel import hc_core_socket_path

NODE = "node-e2e"


async def _wait_until(
    predicate: Any, *, timeout: float = 30.0, interval: float = 0.2
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        outcome = predicate()
        if inspect.isawaitable(outcome):
            outcome = await outcome
        if outcome:
            return
        await anyio.sleep(interval)
    raise AssertionError("condition was not met within the timeout")


def _blocking_wait_until(
    predicate: Any, *, timeout: float = 30.0, interval: float = 0.2
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("condition was not met within the timeout")


class IsolatedHarness:
    """One isolated daemon home plus IPC plumbing; teardown is by PID."""

    def __init__(self, root: Path, *, membership: bool = False) -> None:
        self.membership = membership
        self.root = root
        self.home = root / "home"
        self.state = root / "state"
        self.home.mkdir(parents=True, mode=0o700)
        self.state.mkdir(parents=True)
        self.socket_path = self.state / "daemon.sock"
        environment = isolated_environment(root)
        environment.update({
            "MOBE_HOME": str(self.home),
            "HARNESS_STATE_DIR": str(self.state),
            "MOBE_NODE_ID": NODE,
            # An endpoints-less node is deliberately isolated: this run must
            # not touch (or be touched by) any real mesh.
            "MOBE_ZENOH_LISTEN": "",
            "MOBE_ZENOH_CONNECT": "",
            # Peer discovery would derive this "isolated" node's tailnet
            # address and dial real peers; off keeps the endpoint lists empty
            # and the daemon truly standalone.
            "MOBE_PEER_DISCOVERY": "0",
            "UV_TOOL_DIR": str(root / "uv-tools"),
        })
        environment.pop("MOBE_OWNER", None)
        assert_root_local_environment(root, environment)
        self.environment = environment
        self.daemon: subprocess.Popen[Any] | None = None

    def write_owner(self, owner: str) -> None:
        (self.home / "settings.json").write_text(
            json.dumps({"owner": owner}), encoding="utf-8"
        )

    def pin_harness(self, harness: str, argv: Sequence[str]) -> Path:
        """Install ``argv`` as the ``harness`` binary on the daemon's PATH.

        ``agent.start`` pins ``shutil.which(harness)`` from the daemon's own
        environment, so a test double must be on that PATH before the daemon
        starts.  The wrapper passes the harness arguments through unchanged.
        """

        assert self.daemon is None, "pin the harness before start_daemon"
        directory = self.root / "harness-bin"
        directory.mkdir(mode=0o700, exist_ok=True)
        binary = directory / harness
        command = " ".join(shlex.quote(str(part)) for part in argv)
        binary.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8")
        binary.chmod(0o700)
        inherited = self.environment.get("PATH", "")
        self.environment["PATH"] = os.pathsep.join(
            part for part in (str(directory), inherited) if part
        )
        return binary

    def start_daemon(self, *, command: list[str] | None = None, pass_fds: tuple[int, ...] = ()) -> None:
        assert self.daemon is None
        self.daemon = subprocess.Popen(
            command or [
                sys.executable, "-m",
                "tests.support.tailnet_daemon" if self.membership else "mobe.cli",
                "daemon", "run",
            ],
            env=self.environment,
            pass_fds=pass_fds,
            stdout=(self.root / "daemon.out").open("w"),
            stderr=subprocess.STDOUT,
        )
        # Daemon bring-up happens before any async context: blocking waits
        # are fine here and only here.
        try:
            _blocking_wait_until(
                lambda: self.socket_path.exists() and self._ready(), timeout=60.0
            )
        except AssertionError:
            parts = []
            for name in ("daemon.out", "state/logs/daemon.jsonl"):
                path = self.root / name
                if path.exists():
                    parts.append(
                        f"--- {name} tail ---\n"
                        + path.read_text(errors="replace")[-8000:]
                    )
            raise AssertionError(
                "daemon did not become ready;\n" + "\n".join(parts)
            ) from None

    def stop_daemon(self) -> None:
        daemon, self.daemon = self.daemon, None
        assert daemon is not None
        # By PID only — never a pattern-matched kill.
        daemon.terminate()
        daemon.wait(timeout=30)

    def stop_private_hc(self) -> None:
        """Stop the hc this test's daemon started; one outside the test folder is never touched.

        Not part of ``stop_daemon``: a restart case needs the hc to outlive the daemon.
        """

        endpoint = hc_core_socket_path(self.home)
        default = hc_core_socket_path(Path.home() / ".mobe")
        if not endpoint.resolve().is_relative_to(self.root.resolve()) or endpoint.resolve() == default.resolve():
            raise AssertionError(f"refusing to stop an hc outside this test: {endpoint}")
        if not probe_socket_alive(endpoint):
            return
        HcClient(endpoint).server_stop()
        deadline = time.monotonic() + 10
        while probe_socket_alive(endpoint):
            assert time.monotonic() < deadline, f"the hc of this test did not stop: {endpoint}"
            time.sleep(0.05)

    def _ready(self) -> bool:
        """Serving AND restore settled -- the milestone the test's next calls need.

        `ps` is a heavy method: with the readiness split (#332) the daemon
        binds its socket at the serving boundary and refuses heavy methods
        with DAEMON_RESTORING until restore settles; `ipc` raises on that
        envelope, so polling `ps` turned a normal mid-restore answer into
        "daemon did not become ready" whenever the poller beat the restore
        thread (dev push a7727aa8, unit 4514, under full-suite load).  Ask
        the light `ping` instead and wait for `restorePending` to clear: the
        first calls this test makes (agent.create, session registration) are
        heavy and need exactly that.
        """
        try:
            answer = self.ipc("ping", {})
        except (OSError, AssertionError):
            return False
        return answer.get("running") is True and answer.get("restorePending") is not True

    def ipc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        # A fresh request id per call: sends derive their idempotency key from
        # it, so a fixed id makes the second message a duplicate of the first.
        frame = json.dumps(
            {"version": 1, "id": uuid.uuid4().hex, "method": method, "params": params},
            separators=(",", ":"),
        ).encode()
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(15.0)
        try:
            client.connect(str(self.socket_path))
            client.sendall(frame + b"\n")
            response = bytearray()
            while b"\n" not in response:
                chunk = client.recv(64 * 1024)
                if not chunk:
                    raise OSError("daemon closed IPC before responding")
                response.extend(chunk)
        finally:
            client.close()
        document = json.loads(response.partition(b"\n")[0])
        error = document.get("error")
        if isinstance(error, dict):
            raise AssertionError(f"daemon rejected {method}: {error}")
        result = document.get("result")
        assert isinstance(result, dict)
        return result
