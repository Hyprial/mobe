"""The Pi extension reads one member's identity and daemon from its environment."""

from __future__ import annotations

from pathlib import Path

from mobe.core.runtime.harness.worker_channel import WorkerChannel, build_worker_channel

CANONICAL = "agent:allen:node-1:pi-worker"


def _channel() -> WorkerChannel:
    return build_worker_channel(
        actor=CANONICAL,
        session_ref="sess-pi-1",
        mobe_home=Path("/h/home"),
        state_dir=Path("/h/state"),
    )


def test_pi_environment_pins_worker_identity_and_this_daemon() -> None:
    env = _channel().pi_environment()

    assert env == {
        "MOBE_WORKER_ACTOR": CANONICAL,
        "MOBE_WORKER_SESSION_REF": "sess-pi-1",
        "MOBE_MANAGED_WORKER": "1",
        "MOBE_HOME": "/h/home",
        "HARNESS_STATE_DIR": "/h/state",
    }
