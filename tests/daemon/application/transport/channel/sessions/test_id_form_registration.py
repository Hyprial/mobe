# Decision record (UUID addressing flip, 2026-11-03):
# - A persisted interactive session written under the name URI is normalized
#   at startup to the record's official address (its ``a.`` id URI once
#   id-form minting is on), and that is what the session domain reads.
# - With id-form minting off the official address is the name URI and the
#   normalization is byte-for-byte what it was before the flip.
# Decision record (S9 legacy session methods removed):
# - The ``session.register`` cases (first, second, hosted and concurrent
#   registrations landing at the official address) left with the method.
"""A persisted interactive session is read at the agent's official address."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.runtime.agent.desired_state import DesiredStateStore, InteractiveSession
from mobe.core.domain.cells.kinds.agent import addressing

from ..support import (
    _close_application_domains as _close_application_domains,
    FakeInbox,
    application,
    pending_message,
)


@pytest.mark.parametrize("id_form", [True, False], ids=["id-form", "name-form"])
def test_startup_normalization_is_what_the_session_domain_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, id_form: bool
) -> None:
    monkeypatch.setattr(addressing, "ID_FORM_MINTING", id_form)
    DesiredStateStore(tmp_path / "desired-state.json").register_interactive(
        InteractiveSession(
            actor="agent:op:node-1:alice",
            cwd="/work/alice",
            command=("codex",),
            source="codex-app-server",
            session_ref="dead-session",
            runtime="codex_interactive",
            process_pid=999999,
            process_identity="0",
        )
    )
    app = application(tmp_path, FakeInbox(pending_message()))
    address = app.agents.require("alice").uri
    assert (address != "agent:op:node-1:alice") is id_form

    app._normalize_persisted_interactive_sessions()

    assert [s.actor for s in app.desired_state.load().interactive_sessions] == [
        address
    ]
    assert [
        s.actor for s in app._agent_session_domains.session.read_sessions()
    ] == [address]
    assert app._clean_dead_interactive_sessions() == ()
    assert set(app._agent_recovery_cleanups) == {address}
    assert app.desired_state.load().interactive_sessions == ()
