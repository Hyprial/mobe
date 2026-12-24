"""Isolated daemon app and fake model-account service for IPC tests."""
from __future__ import annotations

import threading
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication

SECRET = "sk-synthetic-sentinel-0123456789"
KEY_ID = "pk." + "a" * 26
class FakeService:
    """Records every call and returns canned results."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list_accounts(self, provider=None):
        self.calls.append(('list_accounts', {'provider': provider}))
        return {'providers': []}

    def import_key(self, provider, secret, *, new=False):
        self.calls.append(('import_key', {'provider': provider, 'secret': secret, 'new': new}))
        return {'provider': provider, 'state': 'ready'}

    def logout(self, **kwargs: Any) -> Any:
        self.calls.append(('logout', kwargs))
        return {**kwargs, 'state': 'removed'}


def make_app(tmp_path) -> Any:
    """A DaemonApplication shell with no daemon, sockets or real home."""
    app = object.__new__(DaemonApplication)
    app._restore_done = threading.Event()
    app._restore_done.set()
    app._inbox = app._harnesses = app._presence = object()
    app._ipc_peer = threading.local()
    app.owner = "alice"
    app.state_dir = tmp_path / "state"
    app.mobe_home = tmp_path / "home"
    return app


@pytest.fixture
def service() -> FakeService:
    return FakeService()


@pytest.fixture
def app(tmp_path, service) -> Any:
    instance = make_app(tmp_path)
    instance.provider_accounts = service
    return instance
