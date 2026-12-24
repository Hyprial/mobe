"""Process exit with a parked diagnostics sink (queue rules 8 to 10).

The event thread attaches to Python through the binding's exit gate, so a
parked sink must never hold the process: a normal interpreter end, the
daemon's own ``os._exit`` exit path, and a sink released only after the gate
has closed all exit 0 promptly. Each scenario runs in a child interpreter so
a failure is a timeout of that child, never of the test process. The child's
Python version is printed for the report; a second interpreter version is
UNKNOWN unless one is installed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

OPEN_PARKED = """
import threading
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)

release = threading.Event()
entered = threading.Event()

def sink(event, fields):
    entered.set()
    release.wait(60)

from contextlib import closing

with closing(build_native_transport(None, implementation="python")) as probe:
    config = probe.config
transport = build_native_transport(config, implementation="rust", event_sink=sink)
assert entered.wait(20), "the sink was never entered"
"""

SCENARIOS = {
    "normal_end": OPEN_PARKED + """
print("normal end", flush=True)
""",
    "daemon_exit_path": OPEN_PARKED + """
import os
print("daemon exit path", flush=True)
os._exit(0)
""",
    "wake_after_gate_closed": OPEN_PARKED + """
import atexit

def release_after_gate():
    threading.Thread(target=lambda: (time.sleep(1.0), release.set()), daemon=True).start()

import time
atexit.register(release_after_gate)
print("wake after gate closed", flush=True)
""",
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_a_parked_sink_does_not_hold_process_exit(scenario: str) -> None:
    started = time.monotonic()
    child = subprocess.run(
        [sys.executable, "-I", "-c", SCENARIOS[scenario]],
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    elapsed = time.monotonic() - started
    assert child.returncode == 0, (
        f"{scenario} exited {child.returncode} after {elapsed:.1f}s: "
        f"{child.stdout}\n{child.stderr}"
    )
    assert elapsed < 5.0, f"{scenario} took {elapsed:.1f}s to exit"
    print(f"exit scenario {scenario}: python {sys.version.split()[0]}, {elapsed:.2f}s")
