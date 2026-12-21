"""Local callers and remote origins for the owner method admission tests (#1637).

``place_peer`` puts a peer behind the real application dispatch.  The managed
peer is a process the member terminal connector reports as its own, which is
what an Agent session looks like to the daemon.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from mobe.daemon import DaemonApplication

OPERATOR_SHELL = 1003
MANAGED_PEER = 2002
LOCAL_OPERATOR_REQUIRED = "LOCAL_OPERATOR_REQUIRED"
AGENT_IDENTITY = {"actor": "agent:alice:node:worker", "sessionRef": "synthetic-session"}
REMOTE_ORIGINS = ("worker", "member-relay", "mobile", "http", "IPC", "")


def place_peer(app, monkeypatch, pid: int | None):
    monkeypatch.setattr(app, "_member_terminal_connector",
                        SimpleNamespace(owns_peer=lambda peer: peer == MANAGED_PEER, close=lambda: None),
                        raising=False)
    monkeypatch.setattr(app, "_ipc_peer", SimpleNamespace(pid=pid), raising=False)
    return app


def bare_application(tmp_path):
    app = object.__new__(DaemonApplication)
    app._restore_done = threading.Event()
    app._restore_done.set()
    app._inbox = app._harnesses = app._presence = object()
    app.owner = "alice"
    app.state_dir = tmp_path / "state"
    app.mobe_home = tmp_path
    app.epoch = "epoch-test"
    return app
