"""Compare-and-swap restore of the Agent snapshot after a headless resume.

Decisions:
- S9 removed ``session.register_guarded`` (the guarded interactive resume
  commit) with ``session.register`` and the preflight
  ``resumeCommitGuardVersion`` advertisement; their atomic-commit, receipt,
  lost-completion, restore-on-rejection, concurrency and supersede cases left
  with them.  The headless ``agent.resume.restore`` CAS stays.
"""

from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError

from ..support import (
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    pending_message,
)


def _create_agent(app) -> None:  # type: ignore[no-untyped-def]
    app.handle(
        "agent.create",
        {
            "name": "alice",
            "cwd": "/work/original",
            "harness": "codex",
            "runtime": "interactive",
            "provider": "openai",
            "model": "gpt-6-astra",
        },
    )


def test_headless_resume_restore_cas_restores_complete_agent_snapshot(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    _create_agent(app)
    before = deepcopy(app.agents.require("alice"))
    result = app.handle(
        "agent.create",
        {
            "name": "alice",
            "existing": "reuse",
            "harness": "codex",
            "runtime": "headless",
            "cwd": "/work/attempted",
            "provider": "openai",
            "model": "gpt-5.6-luna",
            "includeResumeSnapshot": True,
        },
    )
    assert result["resumePreviousSnapshot"] == before.to_json()

    app.handle(
        "agent.resume.restore",
        {
            "name": "alice",
            "expected": result["resumeSnapshot"],
            "replacement": result["resumePreviousSnapshot"],
        },
    )

    assert app.agents.require("alice") == before


def test_headless_resume_restore_cas_never_overwrites_later_agent_write(
    tmp_path: Path,
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    _create_agent(app)
    before = deepcopy(app.agents.require("alice"))
    result = app.handle(
        "agent.create",
        {
            "name": "alice",
            "existing": "reuse",
            "harness": "codex",
            "runtime": "headless",
            "cwd": "/work/attempted",
            "includeResumeSnapshot": True,
        },
    )
    attempted = app.agents.require("alice")
    later = app.agents.save(replace(attempted, cwd="/work/later", model="gpt-6-luna"))

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(
            "agent.resume.restore",
            {
                "name": "alice",
                "expected": result["resumeSnapshot"],
                "replacement": before.to_json(),
            },
        )

    assert raised.value.code == "RESUME_AGENT_RESTORE_FAILED"
    assert app.agents.require("alice") == later


def test_headless_restore_preserves_write_between_preflight_and_create(
    tmp_path: Path,
) -> None:
    """A write after preflight is not owned by the resume attempt."""

    app = application(tmp_path, FakeInbox(pending_message()))
    _create_agent(app)
    preflight_snapshot = deepcopy(app.agents.require("alice"))

    concurrent = app.agents.save(
        replace(
            preflight_snapshot,
            harness_args={"codex": ("--legitimate-concurrent-write",)},
        )
    )

    create_result = app.handle(
        "agent.create",
        {
            "name": "alice",
            "existing": "reuse",
            "harness": "codex",
            "runtime": "headless",
            "cwd": "/work/attempted",
            "provider": "openai",
            "model": "gpt-5.6-luna",
            "includeResumeSnapshot": True,
        },
    )
    attempted = app.agents.require("alice")
    assert attempted.harness_args == concurrent.harness_args

    app.handle(
        "agent.resume.restore",
        {
            "name": "alice",
            "expected": create_result["resumeSnapshot"],
            "replacement": preflight_snapshot.to_json(),
        },
    )

    assert app.agents.require("alice") == concurrent
