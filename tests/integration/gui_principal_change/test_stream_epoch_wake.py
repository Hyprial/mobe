"""#1621: a host stream that reopens on a returned daemon wakes the watcher at once.

After ``mobe daemon stop`` the host's internal subscription retries with backoff;
when a daemon returns, that retry can reach it before the watcher's next ping.  A
stream healthy on the new epoch must not stand in for the watcher.  To make that
ordering certain rather than racy, a ``sitecustomize`` hook on the subprocesses'
PYTHONPATH widens the watcher cadence to 60 s; the host must still rebind well
inside that, which only the stream's own wake can do.  The hook touches only the
watcher constant, nothing in the product registry or the daemon.
"""

from __future__ import annotations

import os
from pathlib import Path

from tests.integration.gui_daemon_first.support import HostGui

from .conftest import pytestmark  # noqa: F401
from .test_daemon_absent import _absent, _stop_daemon

WIDENED_WATCH_SECONDS = 60.0
WAKE_BOUND_SECONDS = 20.0

_SITECUSTOMIZE = f"""
try:
    from mobe.kernel.impl.ipc import gui_host as _gui_host
except ImportError:
    pass
else:
    _gui_host.DAEMON_WATCH_SECONDS = {WIDENED_WATCH_SECONDS!r}
"""


def _widen_watch(lifecycle) -> None:
    hook = Path(lifecycle.root) / "widened-watch"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    inherited = lifecycle.env.get("PYTHONPATH")
    lifecycle.env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(hook), inherited)))


def test_a_stream_reopened_on_the_returned_daemon_wakes_the_bootstrap_host(lifecycle):
    _widen_watch(lifecycle)
    daemon = lifecycle.spawn()
    lifecycle.wait_phase({"bootstrap"}, daemon)
    with HostGui(lifecycle) as gui:
        gui.read_record()
        session = gui.open_session()
        before = dict(session.opened)

        _stop_daemon(lifecycle, daemon)
        _absent(session)

        again = lifecycle.spawn()
        lifecycle.wait_phase({"bootstrap"}, again)
        session.wait_changed(bound=WAKE_BOUND_SECONDS)
        after = session.refresh()
        assert after["view"] == before["view"] and after["generation"] != before["generation"]
        assert gui.process.poll() is None, gui.logs()

        assert gui.stop() == 0, gui.logs()
