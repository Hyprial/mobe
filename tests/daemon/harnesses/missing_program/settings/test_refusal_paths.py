"""A refused start gives one code and one text by hand, by a message and at a restore.

The reason is kept in the journal in full; ``agent.list`` shows the code with a short
sentence.  The vendor case is saved on the Agent only, the row does not name it.
"""

from dataclasses import replace

import pytest

from mobe.core.app.terminals.members import restore_member, start_ended_member
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.harnesses.missing_program.test_refused_start_owners import (
    _close_test_applications as _close_test_applications,
    _ended, _keyed, _listed,
    app as app,
    interactive_member as interactive_member,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)

KEYS = ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
VENDOR = ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED


def _spoil(app, monkeypatch, code):
    if code == KEYS:
        _keyed(app, monkeypatch)
    else:
        app.agents.save(replace(app.agents.require("worker"), provider="deepseek"))


def _by_hand(app):
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("agent.start", {"name": "worker", "harness": "claude"})
    return refused.value


def _kept(app):
    with app._lifecycle_manager._store._state_db.read() as db:
        return db.execute("SELECT error FROM lifecycle_operations ORDER BY rowid DESC LIMIT 1").fetchone()[0]


@pytest.mark.parametrize("path", ["message", "restore"])
@pytest.mark.parametrize(("code", "step"), [
    (KEYS, "mobe agent secret revoke worker g1"),
    (VENDOR, "mobe agent start claude --name worker --provider anthropic --model sonnet"),
])
def test_a_refusal_is_the_same_on_every_path(app, interactive_member, monkeypatch, code, step, path):
    supervisor, stored, _ = interactive_member
    address = _ended(app, supervisor, monkeypatch) if path == "message" else None
    _spoil(app, monkeypatch, code)
    if path == "message":
        start_ended_member(app, address)
    else:
        supervisor.rows = ()
        monkeypatch.setattr(app._harnesses, "status", lambda: ())
        assert restore_member(app, app.desired_state.load(), stored) is False
        row, = app.desired_state.load().harnesses
        assert row.status == "failed"
    assert _listed(app)["startupFailure"]["code"] == code
    kept = _kept(app)
    by_hand = _by_hand(app)
    assert by_hand.code == code and step in str(by_hand)
    assert kept == f"{code}: {by_hand}"
    assert len(supervisor.launches) == 1
