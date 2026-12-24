"""A refusal names the option, never what was given to it: the text is logged and kept on the Agent."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.app.terminals.members import start_ended_member
from mobe.core.runtime.ports.interface import require_usable_model_choice
from mobe.core.runtime.ports.model_provider.selection import TerminalProviderUnsupported
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.ipc.contracts.agent.inventory.conftest import (
    app as app,
    lifecycle_host as lifecycle_host,
    managed_lifecycle as managed_lifecycle,
    pinned_binary as pinned_binary,
)
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_message_start import _end_program, _listed
from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)

VALUE = "sk-value-that-must-not-show"


@pytest.mark.parametrize(("harness", "given"), [
    ("claude", "named"), ("claude", "arguments"), ("claude", "saved"), ("agy", "named"), ("agy", "arguments"),
])
def test_a_refused_vendor_is_not_quoted(harness, given):
    spec = HarnessLaunchSpec(
        harness, "worker", False,
        model_provider=VALUE if given == "named" else None,
        args=("--provider", VALUE) if given == "arguments" else (),
    )
    saved = SimpleNamespace(provider=VALUE, model=None, preferred_harness=harness) if given == "saved" else None
    with pytest.raises(TerminalProviderUnsupported) as refused:
        require_usable_model_choice(spec, saved=saved)
    assert refused.value.code == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
    assert "provider" in str(refused.value) and VALUE not in str(refused.value)


def _logged(app, monkeypatch):
    lines = []
    monkeypatch.setattr(app, "_log", lambda *args, **fields: lines.append((args, fields)))
    return lines


def test_a_message_start_keeps_the_value_out_of_the_log_and_the_record(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    monkeypatch.setattr(app, "_require_resumable_session", lambda spec, session_ref: None)
    _end_program(app, supervisor)
    app.agents.save(replace(app.agents.require("worker"), provider=VALUE, preferred_harness="claude"))
    lines = _logged(app, monkeypatch)

    start_ended_member(app, app.agents.require("worker").uri)

    with app._lifecycle_manager._store._state_db.read() as db:
        kept = [row[0] for row in db.execute("SELECT error FROM lifecycle_operations WHERE error IS NOT NULL")]
    assert kept and VALUE not in str(kept)
    failure = _listed(app)["startupFailure"]
    assert failure["code"] == ipc_errors.INTERACTIVE_PROVIDER_UNSUPPORTED
    assert VALUE not in str(failure)
    assert any("member.terminal.message_start_failed" in args for args, _ in lines)
    assert VALUE not in str(lines)


def test_no_other_refusal_text_reaches_that_log(app, interactive_member, monkeypatch):
    supervisor, _, _ = interactive_member
    _end_program(app, supervisor)

    def refuse(params):
        raise DaemonRequestError(ipc_errors.HARNESS_ARGS_INVALID, f"bad argument {VALUE}")

    monkeypatch.setattr(app, "start_agent", refuse)
    lines = _logged(app, monkeypatch)
    start_ended_member(app, app.agents.require("worker").uri)
    assert VALUE not in str(lines)
    (fields,) = [fields for args, fields in lines if "member.terminal.message_start_failed" in args]
    assert fields["code"] == ipc_errors.HARNESS_ARGS_INVALID
