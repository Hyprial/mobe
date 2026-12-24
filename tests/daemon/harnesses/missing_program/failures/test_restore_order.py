"""A restore refuses for the reason a start by hand gives, and what it refused is started by hand only.

With the program missing and a setting the terminal cannot use, both name the setting. The restore looks at the row
with the start arguments saved on the Agent, which is what it would launch.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from mobe.core.app.terminals.members import restore_member, start_ended_member
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.harnesses.missing_program.test_refused_start_owners import _ended, _keyed, _which_without
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)

EXPECTED = {
    "key": ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
    "vendor": ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED,
}


def _restore_refused(app, supervisor, stored, monkeypatch):
    supervisor.rows = ()
    monkeypatch.setattr(app._harnesses, "status", lambda: ())
    assert restore_member(app, app.desired_state.load(), stored) is False


@pytest.mark.parametrize("path", ["by-hand", "restore"])
@pytest.mark.parametrize("setting", ["key", "vendor"])
def test_with_the_program_missing_too_the_setting_is_named(app, interactive_member, monkeypatch, setting, path):
    supervisor, stored, _ = interactive_member
    if path == "by-hand":
        _ended(app, supervisor, monkeypatch)
    if setting == "key":
        _keyed(app, monkeypatch)
    else:
        app.agents.save(replace(app.agents.require("worker"), provider="deepseek", preferred_harness="claude"))
    _which_without(monkeypatch, "claude")

    if path == "by-hand":
        with pytest.raises(DaemonRequestError) as refused:
            app.handle("agent.start", {"name": "worker", "harness": "claude"})
        assert refused.value.code == EXPECTED[setting]
    else:
        _restore_refused(app, supervisor, stored, monkeypatch)
        assert _listed(app)["startupFailure"]["code"] == EXPECTED[setting]


def test_a_vendor_in_the_arguments_saved_on_the_agent_is_refused_at_restore(app, interactive_member, monkeypatch):
    supervisor, stored, _ = interactive_member
    app.agents.save(replace(app.agents.require("worker"), harness_args={"claude": ("--provider", "deepseek")}))

    _restore_refused(app, supervisor, stored, monkeypatch)

    after, = app.desired_state.load().harnesses
    assert after.status == "failed" and after.args == stored.args


def test_no_message_starts_a_member_the_restore_refused(app, interactive_member, monkeypatch):
    supervisor, stored, _ = interactive_member
    found = _which_without(monkeypatch, "claude")
    _restore_refused(app, supervisor, stored, monkeypatch)
    monkeypatch.setattr("shutil.which", found)
    address = app.agents.require("worker").uri

    start_ended_member(app, address)

    assert not app._wake_dormant_agent("worker", reason="pending-work", new_message=True)
    assert len(supervisor.launches) == 1
    after, = app.desired_state.load().harnesses
    assert after.status == "failed"
