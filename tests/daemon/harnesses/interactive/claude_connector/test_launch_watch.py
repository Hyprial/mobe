"""What the connector's watch reports about one member's programs and launches."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from mobe.kernel import process_birth_identity
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    rig as rig,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority


def _own_program() -> set[tuple[int, str | None]]:
    return {(os.getpid(), process_birth_identity(os.getpid()))}


def test_watch_reports_the_program_held_when_it_opens(rig) -> None:
    connector, launcher = rig.boot()
    process = launcher.start(rig.spec)
    with connector.watch("worker", "editor") as read:
        process.stop()
        seen = read()
    assert rig.host.rows == ()
    assert seen.programs == _own_program()
    assert (seen.launching, seen.failed) == (False, False)
    assert connector._watches == []


def test_watch_reports_a_launch_from_its_start_to_its_registration(rig) -> None:
    connector, launcher = rig.boot()
    during = []
    run_terminal = rig.host.ensure_running_and_run_terminal
    with connector.watch("worker", "editor") as read:

        def observed_launch(argv, **kwargs):
            during.append(read())
            return run_terminal(argv, **kwargs)

        rig.host.ensure_running_and_run_terminal = observed_launch
        launcher.start(rig.spec)
        after = read()
    assert [(seen.launching, seen.programs) for seen in during] == [(True, set())]
    assert (after.launching, after.failed) == (False, False)
    assert after.programs == _own_program()


def test_watch_reports_a_failed_launch(rig) -> None:
    connector, launcher = rig.boot()

    def refused(_argv, **_kwargs):
        raise RuntimeError("hc refused the terminal")

    rig.host.ensure_running_and_run_terminal = refused
    with connector.watch("worker", "editor") as read:
        with pytest.raises(RuntimeError, match="hc refused the terminal"):
            launcher.start(rig.spec)
        seen = read()
    assert (seen.launching, seen.failed, seen.programs) == (False, True, set())
    assert not connector._launching


def test_watch_ignores_other_members(rig) -> None:
    other = replace(rig.spec, member="reviewer")
    rig.desired.upsert_harness(other)
    connector, launcher = rig.boot()
    with connector.watch("worker", "editor") as read:
        launcher.start(other)
        seen = read()
    assert seen.programs == set()
    assert (seen.launching, seen.failed) == (False, False)
