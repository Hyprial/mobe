"""Process exit with a parked diagnostics sink (queue rules 8 to 10).

The event thread attaches to Python through the binding's exit gate, so a
parked sink must never hold the process: a normal interpreter end, the
daemon's own ``os._exit`` exit path, a sink released only after the gate has
closed, and a second event queued behind the parked one all exit 0 promptly.
Each scenario runs in a child interpreter so a failure is a timeout of that
child, never of the test process.

The child prints a monotonic time stamp as its last statement and the parent
compares it with its own clock when the child ends, so the measured exit time
excludes the interpreter start, the imports and the two session opens. The
30-second subprocess limit is only the child's overall budget. Every sink
entry is appended to a file, which lets the parent assert that the second
event queued behind the parked one was never delivered after the gate closed,
and that the parked delivery did end while the gate was still waiting. The
releasing thread exists before the exit starts: Python 3.12 and later may
refuse to start one from an exit handler.
The child's Python version is printed for the report; a second interpreter
version is UNKNOWN unless one is installed.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

OPEN_PARKED = """
import sys
import threading
from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)

release = threading.Event()
entered = threading.Event()
entries = open(sys.argv[1], "a", buffering=1)

def sink(event, fields):
    entries.write(str(event) + "\\n")
    entered.set()
    release.wait(60)
    entries.write("left\\n")

from contextlib import closing

with closing(build_native_transport(None, implementation="python")) as probe:
    config = probe.config
transport = build_native_transport(config, implementation="rust", event_sink=sink)
assert entered.wait(20), "the sink was never entered"
"""

STAMP = """
import time
print(time.monotonic(), flush=True)
"""

RELEASE_AFTER_GATE = """
import atexit
import time

exiting = threading.Event()

def release_after_gate():
    exiting.wait()
    time.sleep(1.0)
    entries.write("released\\n")
    release.set()

threading.Thread(target=release_after_gate, daemon=True).start()
atexit.register(exiting.set)
"""

SCENARIOS = {
    "normal_end": OPEN_PARKED + STAMP,
    "daemon_exit_path": OPEN_PARKED
    + STAMP
    + """
import os
os._exit(0)
""",
    "wake_after_gate_closed": OPEN_PARKED + RELEASE_AFTER_GATE + STAMP,
    "second_event_after_gate_closed": OPEN_PARKED
    + """
transport.reconfigure_connect([])
"""
    + RELEASE_AFTER_GATE
    + STAMP,
}


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_a_parked_sink_does_not_hold_process_exit(scenario: str, tmp_path) -> None:
    entries = tmp_path / "entries.log"
    child = subprocess.run(
        [sys.executable, "-I", "-c", SCENARIOS[scenario], str(entries)],
        capture_output=True,
        text=True,
        timeout=30,
        env=os.environ.copy(),
    )
    ended = time.monotonic()
    assert child.returncode == 0, (
        f"{scenario} exited {child.returncode}: {child.stdout}\n{child.stderr}"
    )
    stamp = float(child.stdout.strip().splitlines()[-1])
    assert ended - stamp < 5.0, f"{scenario} took {ended - stamp:.1f}s to exit"
    if scenario == "second_event_after_gate_closed":
        delivered = entries.read_text().splitlines()
        assert delivered[1:] == ["released", "left"], (
            "the parked delivery must end during the gate's grace and the "
            f"event queued behind it must not be delivered: {delivered}"
        )
    print(f"exit scenario {scenario}: python {sys.version.split()[0]}, {ended - stamp:.2f}s")
