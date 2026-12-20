"""Process-topology doubles for owner-only admission tests (#1582).

A peer is placed in a fake process tree read through the router's
``process_parent_pid``.  The operator shell and the GUI host descend from
init through unmanaged processes; the managed peer is a process the member
terminal connector reports as its own.  The real ``_is_local_operator`` runs
against these doubles in ``test_owner_method_admission``.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from mobe.daemon import DaemonApplication

OPERATOR_SHELL = 1003
GUI_HOST = 3003
MANAGED_PEER = 2002
PARENTS = {OPERATOR_SHELL: 1002, 1002: 1, GUI_HOST: 3002, 3002: 1, MANAGED_PEER: 2001, 2001: 1}
LOCAL_OPERATOR_REQUIRED = "LOCAL_OPERATOR_REQUIRED"


def place_peer(app, monkeypatch, pid: int):
    from mobe.core.edge.api.ipc import router

    monkeypatch.setattr(router, "process_parent_pid", PARENTS.get)
    monkeypatch.setattr(app, "_member_terminal_connector",
                        SimpleNamespace(owns_peer=lambda peer: peer == MANAGED_PEER, close=lambda: None),
                        raising=False)
    monkeypatch.setattr(app, "_private_core_hosts_peer", lambda peer: False, raising=False)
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


def admit_as_local_operator(monkeypatch):
    """Admit every ipc peer as the local operator, for tests about other behaviour.

    The topology rule itself is covered with real process-tree doubles in
    ``test_owner_method_admission``; suites that exercise handlers through
    fake applications without a peer use this instead.
    """
    from mobe.core.edge.adapters.provider.provider_key_management import ipc

    monkeypatch.setattr(ipc, "local_operator_peer", lambda app, params, origin: True)


@pytest.fixture(autouse=True)
def local_operator_admitted(monkeypatch):
    admit_as_local_operator(monkeypatch)
