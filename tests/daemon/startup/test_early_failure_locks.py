"""A start that fails at the home guard releases both locks it was handed."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application.startup import _StartupMixin
from mobe.core.app.onboarding.locks import BootstrapLocks


class _GuardRefused(RuntimeError):
    pass


def _application():
    def refuse() -> None:
        raise _GuardRefused("home guard refused")

    app = _StartupMixin()
    app._lock_stream = None
    app._home_guard = SimpleNamespace(claim=refuse)
    return app


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    home, state = tmp_path / "home", tmp_path / "state"
    home.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    return home, state


def test_a_refused_home_guard_releases_both_transferred_locks(home):
    ownership, identity = BootstrapLocks.acquire(*home).detach()
    with pytest.raises(_GuardRefused):
        _application().run(ownership_stream=ownership, identity_transaction_stream=identity)
    BootstrapLocks.acquire(*home).close()


def test_the_identity_lock_is_released_when_closing_the_ownership_lock_fails(home):
    ownership, identity = BootstrapLocks.acquire(*home).detach()

    def fail() -> None:
        ownership.close()
        raise OSError("close failed")

    with pytest.raises(OSError, match="close failed"):
        _application().run(ownership_stream=SimpleNamespace(close=fail), identity_transaction_stream=identity)
    BootstrapLocks.acquire(*home).close()


def test_a_refused_home_guard_without_transferred_locks_keeps_its_error():
    with pytest.raises(_GuardRefused):
        _application().run()
