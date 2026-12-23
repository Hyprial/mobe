"""Real worker launch over loopback sockets, without inherited descriptors."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import textwrap

import pytest

from mobe.core.edge.adapters.platform.worker.daemon_link import WorkerDisconnected
from mobe.core.edge.adapters.platform.worker.process import (
    ERROR,
    AdapterWorkerLauncher,
    AdapterWorkerProcess,
    WorkerLaunchSpec,
)
from mobe.core.edge.adapters.platform.worker.wire import WORKER_TOKEN_BYTES

ROOT = Path(__file__).resolve().parents[4]


def test_worker_launch_invoke_and_drained_close(tmp_path: Path, actor_host) -> None:
    script = textwrap.dedent(
        """
        from mobe.core.app.actor_custody import ActorHostCustody
        from mobe.core.edge.adapters.platform.worker.entry import run
        from mobe.kernel import create_actor_host

        class Driver:
            def start(self):
                pass

            def handle_control(self, control_type, payload):
                return payload

            def drain(self, timeout):
                return True

            def close(self):
                pass

        host = create_actor_host()
        try:
            run(
                None,
                factory=lambda context: Driver(),
                hosts=ActorHostCustody(host, owner="adapter-worker-entry"),
            )
        finally:
            assert host.shutdown()
        """
    )
    launcher = AdapterWorkerLauncher(
        state_dir=tmp_path,
        command=[sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        startup_timeout=5.0,
        actor_host=actor_host,
    )
    process = launcher.start(WorkerLaunchSpec("instance", "fake", 1))
    try:
        assert process.invoke({"value": 42}, timeout=5.0) == {"value": 42}
    finally:
        outcome = process.close(timeout=5.0)
    assert outcome.outcome == "closed"
    assert outcome.drained is True
    assert outcome.returncode == 0


def test_listener_timeout_uses_worker_loading_diagnostic(tmp_path: Path, actor_host) -> None:
    launcher = AdapterWorkerLauncher(
        state_dir=tmp_path,
        command=[sys.executable, "-c", "import time; time.sleep(5)"],
        env={},
        startup_timeout=0.05,
        actor_host=actor_host,
    )

    with pytest.raises(
        WorkerDisconnected,
        match=r"worker loading timed out after .*\(limit 0.05s\)",
    ):
        launcher.spawn(WorkerLaunchSpec("instance", "fake", 1))


def test_ready_timeout_releases_unclaimed_control_socket_and_preserves_cause(actor_host):
    ready, ready_peer = socket.socketpair()
    control, control_peer = socket.socketpair()
    with ready, ready_peer, control, control_peer, subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
    ) as child:
        worker = AdapterWorkerProcess(
            child,
            WorkerLaunchSpec("instance", "fake", 1),
            ready_fd=ready,
            control_socket=control,
            token=os.urandom(WORKER_TOKEN_BYTES),
            startup_timeout=0.0,
            actor_host=actor_host,
        )
        try:
            assert worker.wait_exit(5.0)
            state = worker.wait_ready(5.0)
            assert ready.fileno() == control.fileno() == -1
            assert state == ERROR
            assert worker.error is not None
            assert "worker loading timed out after" in worker.error
            assert "(limit 0s)" in worker.error
        finally:
            worker.close()
