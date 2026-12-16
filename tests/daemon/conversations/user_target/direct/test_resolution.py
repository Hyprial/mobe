"""A roster entry is never a push address or a local inbox fallback."""

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
)
from tests.support.golden.app import golden_daemon as golden_daemon


OTHER = "user:u.ou_" + "d" * 32


def test_an_unreachable_member_never_returns_self(golden_daemon, monkeypatch):
    app = boot_with_bound_owner(golden_daemon, monkeypatch).app
    assert app.handle("targets", {"kind": "user"})["targets"][0]["targetUri"] == BOUND_TARGET
    for member in ("user:peer", BOUND_TARGET, OTHER):
        assert app.handle("targets", {"kind": "user", "directUser": member})["targets"] == []


def test_an_unreachable_member_never_pushes(golden_daemon, monkeypatch):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    with pytest.raises(DaemonRequestError) as exc:
        app.handle("message.send", {
            "from": "user:op", "to": [{"targetUri": OTHER, "directUser": "user:peer"}], "message": "hello", "summary": "hello",
            "idempotencyKey": "private-op",
        }, _trusted_message_origin="ipc")
    assert exc.value.code == ipc_errors.TARGET_UNRESOLVED
    assert not booted.daemon.user_delivery.requests
    assert not app._inbox.outbox_items()
