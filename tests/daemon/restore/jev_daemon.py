"""The unchanged daemon with a stand-in for the Magpie model that a jev worker needs.

jev is the one harness that runs as a child of the daemon, without a terminal, and
it starts only with a bound Magpie model.  Here the launch gets the synthetic
binding of the jev unit tests; its gateway address leads nowhere.  The worker is
the packaged one and asks no model before its first call, which these tests never
send.
"""

from __future__ import annotations

import os
from unittest.mock import patch

from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from tests.daemon.harnesses.python.support import bound_spec, child_launch


def _start_with_stand_in_model(launcher, spec, *, on_created=None):
    return PythonHarnessProcess(
        bound_spec(spec),
        worker_channel=launcher._worker_channel_for(spec),
        complete_launch=child_launch(dict(os.environ)),
        on_turn_completed=launcher._turn_completed_observer,
        on_created=on_created,
        delivery_gate=launcher._python_delivery_gate,
    )


if __name__ == "__main__":
    from mobe.cli import main

    with patch.object(HarnessLauncher, "_make_python_process", _start_with_stand_in_model):
        main()
