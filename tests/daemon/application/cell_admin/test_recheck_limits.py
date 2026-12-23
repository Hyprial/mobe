"""How often settings that were rolled back are tried again (#2237).

Once for a start by the user and once for a finished download.  Neither the
maintenance tick nor a new daemon tries them again: after a daemon restart there
is only what happens without this change, the restore of the Agent with the
current document and the first look of reconcile at it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from mobe.core.app.composition.cells import recheck_started_members
from mobe.core.domain.cells.interface import MemberSettings
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    REFUSE_RULE,
    _cell,
    _member,
    _set_rules,
    _start,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _shut_down,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import (
    _close_test_applications as _close_test_applications,
    _Download,
    _download as _download,
    _stop,
    real_rig as real_rig,
)

_NEW, _OLD = "new", "old"


@pytest.fixture(name="rechecks")
def _rechecks(download: _Download, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The members reconcile is told to try again, in any daemon of the test."""

    named: list[str] = []
    kind = type(download.app._cell_reconcile_coordinator)
    on_index = kind.on_index

    def recorded(self: Any, cells: Any, *args: Any, recheck: Any = (), **options: Any) -> Any:
        named.extend(recheck)
        return on_index(self, cells, *args, recheck=recheck, **options)

    monkeypatch.setattr(kind, "on_index", recorded)
    yield named


def _policies(launcher: Any) -> list[str]:
    """Whether each launch had the refused policy or the one before it."""

    return [
        _NEW if REFUSE_RULE in (options or {}).get("allowedTools", ()) else _OLD
        for _spec, options, _process in launcher.launches
    ]


def _until_settled(app: Any, launcher: Any, cell: Any, launches: int) -> None:
    def settled() -> bool:
        recheck_started_members(app)
        member = _member(app, cell.cell_id)
        return (
            member is not None
            and member.settings is MemberSettings.NOT_IN_EFFECT
            and member.running
            and len(launcher.launches) >= launches
        )

    wait_until(settled, timeout=60.0)


def _nothing_more(app: Any, launcher: Any, cell: Any) -> None:
    """Ticks, and generations of the document index, start nothing."""

    before = len(launcher.launches)
    for _ in range(20):
        app._harnesses.reconcile()
        recheck_started_members(app)
        app._cell_reconcile_coordinator.on_index((_cell(app, "foo")[2],))
    snapshot = app._cell_reconcile_coordinator.snapshot(cell.cell_id)
    assert [item.settings for item in snapshot.members] == [MemberSettings.NOT_IN_EFFECT]
    assert len(launcher.launches) == before


def test_each_start_by_the_user_tries_refused_settings_once(
    download: _Download, rechecks: list[str]
) -> None:
    app, launcher = download.app, download.launcher
    download.finished.set()
    cell = _set_rules(app, "foo", allow=["Read", REFUSE_RULE], deny=[])
    _until_settled(app, launcher, cell, 3)
    assert _policies(launcher) == [_OLD, _NEW, _OLD]
    _nothing_more(app, launcher, cell)
    assert rechecks == []

    own = _cell(app, "foo")[1].uri
    for starts in (1, 2):
        _stop(app)
        _start(app)
        _until_settled(app, launcher, cell, 3 + 3 * starts)
        assert _policies(launcher) == [_OLD, _NEW, _OLD] + [_OLD, _NEW, _OLD] * starts
        _nothing_more(app, launcher, cell)
        assert rechecks == [own] * starts


def test_a_finished_download_tries_refused_settings_once(
    download: _Download, rechecks: list[str]
) -> None:
    app, launcher = download.app, download.launcher
    cell = _set_rules(app, "foo", allow=["Read", REFUSE_RULE], deny=[])
    _until_settled(app, launcher, cell, 1)
    assert _policies(launcher) == [_OLD] and rechecks == []
    download.finished.set()
    _until_settled(app, launcher, cell, 3)
    assert _policies(launcher) == [_OLD, _NEW, _OLD]
    _nothing_more(app, launcher, cell)
    assert rechecks == [_cell(app, "foo")[1].uri]


def test_a_new_daemon_tries_nothing_again(
    download: _Download, rechecks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    download.finished.set()
    cell = _set_rules(download.app, "foo", allow=["Read", REFUSE_RULE], deny=[])
    _until_settled(download.app, download.launcher, cell, 3)
    app, launcher, close = _boot(_shut_down(download.app), monkeypatch)
    try:
        app._restore_harnesses()
        assert _policies(launcher) == [_NEW]
        assert _cell(app, "foo")[2].revision == cell.revision
        _until_settled(app, launcher, cell, 3)
        assert _policies(launcher) == [_NEW] * 3
        _nothing_more(app, launcher, cell)
        assert rechecks == []
    finally:
        close()
