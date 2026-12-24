"""Process exit with diagnostics or rebuild hooks in flight (queue rules 8 to 10).

Threads that Rust started attach to Python through the binding's exit gate.
Each scenario runs in a child interpreter, so a failure is a timeout of that
child, never of the test process. All must exit 0 promptly:

- normal_end: the sink stays parked. The gate waits out its two-second grace
  and then lets the process go. The lower time limit proves that the gate
  counted the parked delivery; without the gate the exit would not wait.
- daemon_exit_path: ``os._exit`` skips the gate, so this one says only that a
  parked sink cannot hold the daemon's own exit.
- wake_after_gate_closed: the sink is released during the grace, and its
  delivery ends before the process does.
- second_event_after_gate_closed: the same with events queued behind the
  parked one, which must not be delivered any more.
- hook_after_gate_closed: background recovery reaches a rebuild hook after the
  gate has closed, and the hook must not run. An exit callback registered
  before the native module is loaded runs after the gate's own. It lets the
  recovery open its session, sees it installed, which is the step before the
  hook, and gives the hook one second. The first ``hook`` entry comes from an
  ordinary reconfigure and proves that the hook is registered. To make both
  opens of the second reconfigure fail, a subscriber callback holds the old
  session's close until it has taken the released listener port.

The child prints a monotonic time stamp when its exit starts, or for the hook
scenario when its own exit callback ends, and the parent compares it with its
own clock when the child ends. So the measured time excludes the interpreter
start, the imports and the session opens. The upper limit only has to tell a
prompt exit from the parked sink's sixty seconds.

What the sinks and hooks did is appended to a file. The releasing thread
exists before the exit starts: Python 3.12 and later may refuse to start one
from an exit handler. The child's Python version is printed for the report; a
second interpreter version is UNKNOWN unless one is installed.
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
    time.sleep(0.5)
    entries.write("released\\n")
    release.set()

threading.Thread(target=release_after_gate, daemon=True).start()
atexit.register(exiting.set)
"""

HOOK_AFTER_GATE = """
import atexit
import socket
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace

entries = open(sys.argv[1], "a", buffering=1)

def after_the_gate():
    thief.close()
    end = time.monotonic() + 20
    while transport.session_health()["state"] != "open" and time.monotonic() < end:
        time.sleep(0.01)
    entries.write(transport.session_health()["state"] + "\\n")
    time.sleep(1.0)
    print(time.monotonic(), flush=True)

atexit.register(after_the_gate)

from mobe.core.edge.adapters.transport.transport.native.selection import (
    build_native_transport,
)

with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    address = probe.getsockname()
thief = socket.socket()
entered = threading.Event()

def take_the_port(sample):
    entered.set()
    while True:
        try:
            thief.bind(address)
            break
        except OSError:
            time.sleep(0.01)
    thief.listen()

with closing(build_native_transport(None, implementation="python")) as probe:
    config = replace(probe.config, listen=(f"tcp/127.0.0.1:{address[1]}",))
transport = build_native_transport(config, implementation="rust")
hook = transport.on_rebuild(lambda: entries.write("hook\\n"))
transport.reconfigure_connect([])
subscriber = transport.subscribe("mobe/v1/inbox/actor/message", take_the_port, generation=1)
transport.put("mobe/v1/inbox/actor/message", b"data")
assert entered.wait(20), "the subscriber was never entered"
try:
    transport.reconfigure_connect([])
except Exception as error:
    assert "fallback open" in str(error), error
else:
    raise AssertionError("the taken port did not make both opens fail")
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
    "hook_after_gate_closed": HOOK_AFTER_GATE,
}
AFTER_THE_FIRST_ENTRY = {
    "normal_end": [],
    "daemon_exit_path": [],
    "wake_after_gate_closed": ["released", "left"],
    "second_event_after_gate_closed": ["released", "left"],
    "hook_after_gate_closed": ["open"],
}
GATE_GRACE = 2.0
PROMPT = 15.0


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_the_process_exits_promptly_and_enters_no_python_after_the_gate(scenario: str, tmp_path) -> None:
    entries = tmp_path / "entries.log"
    child = subprocess.run(
        [sys.executable, "-I", "-c", SCENARIOS[scenario], str(entries)],
        capture_output=True,
        text=True,
        timeout=90,
        env=os.environ.copy(),
    )
    ended = time.monotonic()
    assert child.returncode == 0, (
        f"{scenario} exited {child.returncode}: {child.stdout}\n{child.stderr}"
    )
    stamp = float(child.stdout.strip().splitlines()[-1])
    elapsed = ended - stamp
    assert elapsed < PROMPT, f"{scenario} took {elapsed:.1f}s to exit"
    if scenario == "normal_end":
        assert elapsed > GATE_GRACE - 0.1, (
            f"the gate did not wait for the parked delivery: {elapsed:.2f}s"
        )
    recorded = entries.read_text().splitlines()
    assert recorded[1:] == AFTER_THE_FIRST_ENTRY[scenario], recorded
    print(f"exit scenario {scenario}: python {sys.version.split()[0]}, {elapsed:.2f}s")
