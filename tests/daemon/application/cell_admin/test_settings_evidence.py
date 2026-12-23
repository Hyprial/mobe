"""A document is shown as in effect only on the word of the members that run (#2237).

The cell actor and reconcile publish on their own.  Each test holds reconcile,
or the acknowledgement of the worker, with an event and reads in between.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.actors.cell_admin.service import _show_settings_in_effect
from mobe.core.app.composition.cell_observation.unapplied import UNCONFIRMED, read_settings
from mobe.core.domain.cells.interface import MemberSettings
from mobe.core.domain.cells.reconcile.core import _CellReconcileCore
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
    _digest,
    _member,
    _set_rules,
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

_TIGHT: dict[str, list[str]] = {"allow": ["Read"], "deny": []}
_URI = "agent:alice:mac:foo"


@pytest.fixture(name="reconcile")
def _reconcile(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Reconcile takes a document only while this event is set."""

    go_on = threading.Event()
    go_on.set()
    apply_document = _CellReconcileCore.apply_document

    def held(core: Any, cell: Any, **options: Any) -> Any:
        assert go_on.wait(60.0)
        return apply_document(core, cell, **options)

    monkeypatch.setattr(_CellReconcileCore, "apply_document", held)
    yield go_on
    go_on.set()


def _shown(app: Any) -> dict[str, Any]:
    return app.handle("agent.cell.get", {"name": "foo"})["snapshot"]


def _observed(app: Any, cell: Any) -> dict[str, Any]:
    """What is shown once the cell actor has read ``cell``."""

    def read() -> bool:
        snapshot = app._cell_actor_registry.snapshot(cell.cell_id)
        return snapshot is not None and snapshot.revision == cell.revision

    wait_until(read, timeout=30.0)
    return _shown(app)


def _settings(shown: dict[str, Any]) -> tuple[Any, ...]:
    [own] = [item for item in shown["members"] if item["role"] == "harness"]
    return (
        shown["effectiveRevision"],
        shown["effectiveDocumentDigest"],
        shown["state"],
        shown["reason"],
        own["policyRevision"],
        own["policyDigest"],
        own["lastError"],
    )


def _until_in_effect(app: Any, cell: Any, policy: tuple[Any, Any]) -> None:
    """The first answer that names the revision of ``cell`` has all that belongs to it."""

    seen: list[dict[str, Any]] = []

    def reached() -> bool:
        seen.append(_shown(app))
        return seen[-1]["effectiveRevision"] == cell.revision

    wait_until(reached, timeout=30.0)
    shown = seen[-1]
    assert _settings(shown) == (
        cell.revision, shown["observedDocumentDigest"], "active", None, *policy, None,
    )
    assert shown["revision"] == cell.revision


def test_a_new_daemon_claims_nothing_until_the_worker_has_acknowledged(
    download: _Download, monkeypatch: pytest.MonkeyPatch, reconcile: threading.Event
) -> None:
    _stop(download.app)
    cell = _set_rules(download.app, "foo", **_TIGHT)
    download.finished.set()
    assert download.app.handle(
        "agent.start", {"name": "foo", "harness": "claude", "cwd": download.app.test_workspace}
    )["ok"]
    digest = _digest(_TIGHT["allow"], _TIGHT["deny"])
    app, launcher, close = _boot(_shut_down(download.app), monkeypatch)
    reconcile.clear()
    acknowledged = threading.Event()
    try:
        nothing = (0, "", "empty", None, None, None, None)
        cell = _cell(app, "foo")[2]
        assert _settings(_observed(app, cell)) == nothing
        app._restore_harnesses()
        [worker] = [item[2] for item in launcher.launches]
        assert worker.last_ready["authority"]["policyDigest"] == digest
        assert app._cell_reconcile_coordinator.snapshot(cell.cell_id) is None
        assert _settings(_shown(app)) == nothing

        coordinator = app._cell_reconcile_coordinator
        complete = coordinator.complete_effect

        def held(completion: Any) -> Any:
            assert acknowledged.wait(60.0)
            return complete(completion)

        monkeypatch.setattr(coordinator, "complete_effect", held)
        reconcile.set()
        wait_until(lambda: _member(app, cell.cell_id) is not None, timeout=30.0)
        assert _member(app, cell.cell_id).settings is MemberSettings.CHANGING
        assert _settings(_shown(app)) == nothing
        acknowledged.set()
        _until_in_effect(app, cell, (cell.revision, digest))
    finally:
        acknowledged.set()
        reconcile.set()
        close()


def test_a_document_reconcile_has_not_read_is_not_in_effect(
    download: _Download, reconcile: threading.Event
) -> None:
    download.finished.set()
    before = download.app.handle("agent.cell.get", {"name": "foo"})
    old = _settings(before["snapshot"])
    assert old[0] == before["cell"]["revision"] and old[2] == "active"
    reconcile.clear()
    params = {**before["cell"]["params"]}
    [own] = params["cell.members"]
    params["cell.members"] = {own: {**params["cell.members"][own], **_TIGHT}}
    answer = download.app.handle(
        "agent.cell.update", {"name": "foo", "expectedRevision": old[0], "params": params}
    )
    assert answer["appliedRevision"] == old[0] < answer["revision"]
    cell = _cell(download.app, "foo")[2]
    shown = _observed(download.app, cell)
    assert shown["revision"] == cell.revision
    assert _settings(shown) == old
    assert shown["observedDocumentDigest"] != old[1]
    repeated = download.app.handle(
        "agent.cell.update",
        {"name": "foo", "expectedRevision": cell.revision, "params": params},
    )
    assert (repeated["appliedRevision"], repeated["state"]) == (old[0], "active")
    reconcile.set()
    _until_in_effect(
        download.app, cell, (cell.revision, _digest(_TIGHT["allow"], _TIGHT["deny"]))
    )


def test_an_ordinary_change_looks_like_no_fault_on_its_way(
    download: _Download, monkeypatch: pytest.MonkeyPatch, reconcile: threading.Event
) -> None:
    """Every answer from the update to the acknowledgement, at each step held by an event."""

    app = download.app
    download.finished.set()
    old = _settings(_shown(app))
    coordinator, acknowledged = app._cell_reconcile_coordinator, threading.Event()
    complete = coordinator.complete_effect

    def held(completion: Any) -> Any:
        assert acknowledged.wait(60.0)
        return complete(completion)

    monkeypatch.setattr(coordinator, "complete_effect", held)
    reconcile.clear()
    answers = []
    for tools in (["Read"], ["Read", "Grep"]):
        before = app.handle("agent.cell.get", {"name": "foo"})["cell"]
        params = dict(before["params"])
        [own] = params["cell.members"]
        params["cell.members"] = {own: {**params["cell.members"][own], "allow": tools, "deny": []}}
        answers.append(app.handle("agent.cell.update", {
            "name": "foo", "expectedRevision": before["revision"], "params": params,
        }))
    assert {(item["appliedRevision"], item["state"]) for item in answers} == {(old[0], "active")}
    cell = _cell(app, "foo")[2]
    seen = [_observed(app, cell)]
    reconcile.set()
    wait_until(
        lambda: seen.append(_shown(app))
        or _member(app, cell.cell_id).settings is MemberSettings.CHANGING,
        timeout=30.0,
    )
    seen.append(_shown(app))
    assert {_settings(shown) for shown in seen} == {old}
    acknowledged.set()
    wait_until(
        lambda: seen.append(_shown(app)) or seen[-1]["effectiveRevision"] == cell.revision,
        timeout=30.0,
    )
    assert {(shown["state"], shown["reason"]) for shown in seen} == {("active", None)}
    policy = (cell.revision, _digest(["Read", "Grep"], []))
    assert {(shown["effectiveRevision"], shown["members"][0]["policyDigest"]) for shown in seen} == {
        (old[0], old[5]), (cell.revision, policy[1]),
    }
    _until_in_effect(app, cell, policy)


def test_a_stopped_agent_has_nothing_to_confirm_in_the_document_that_was_read(
    download: _Download, reconcile: threading.Event
) -> None:
    app = download.app
    _stop(app)
    read = _set_rules(app, "foo", **_TIGHT)
    wait_until(
        lambda: app._cell_reconcile_coordinator.snapshot(read.cell_id).revision == read.revision,
        timeout=30.0,
    )
    assert _member(app, read.cell_id).settings is None
    _until_in_effect(app, read, (None, None))
    reconcile.clear()
    unread = _set_rules(app, "foo", allow=["Read", "Grep"], deny=[])
    shown = _observed(app, unread)
    assert (shown["effectiveRevision"], shown["state"]) == (read.revision, "active")
    reconcile.set()
    _until_in_effect(app, unread, (None, None))


def _app(
    reconciled: Any,
    *,
    running: bool = False,
    ended: str | None = None,
    stored: tuple[tuple[str | None, str], ...] = (),
) -> Any:
    row = SimpleNamespace(
        name="foo",
        runtime="claude",
        harness_id="claude:foo",
        running=running,
        state="failed" if ended else None,
        error=ended,
        awaits_dependency=False,
        download_marked=False,
    )
    specs = tuple(
        SimpleNamespace(name="foo", member=member, status=status) for member, status in stored
    )
    return SimpleNamespace(
        _cell_reconcile_coordinator=SimpleNamespace(snapshot=lambda _cell_id: reconciled),
        _harnesses=SimpleNamespace(
            actor=SimpleNamespace(read_harnesses=lambda: (row,) if running or ended else ())
        ),
        _cell_reconcile_effects=None,
        desired_state=SimpleNamespace(load=lambda: SimpleNamespace(harnesses=specs)),
    )


def _known(revision: int, *members: Any, agent_id: str = "a.one", digest: str = "") -> Any:
    return SimpleNamespace(
        agent_id=agent_id,
        revision=revision,
        effective_revision=revision,
        effective_document_digest=digest or f"doc-{revision}",
        members=members,
    )


def _known_member(settings: MemberSettings | None, applied: int = 0, **values: Any) -> Any:
    return SimpleNamespace(**{
        "name": _URI,
        "settings": settings,
        "applied_revision": applied,
        "applied_document_digest": f"doc-{applied}" if applied else "",
        "policy_digest": None,
        "launch_member": None if settings is None else "foo",
        "last_error": None,
        **values,
    })


def _active_snapshot(revision: int) -> SimpleNamespace:
    return SimpleNamespace(
        cell_id="c.one",
        effective_revision=revision,
        effective_document_digest=f"doc-{revision}",
        state=SimpleNamespace(value="active"),
        reason=None,
    )


def _read(app: Any, revision: int = 2) -> Any:
    agent = SimpleNamespace(agent_id="a.one", actor="foo", uri=_URI)
    return read_settings(app, agent, _active_snapshot(revision))


@pytest.mark.parametrize(
    ("reconciled", "revision", "state"),
    [
        (None, 0, UNCONFIRMED),
        (_known(2, agent_id="a.other"), 0, UNCONFIRMED),
        (_known(2, _known_member(MemberSettings.CHANGING)), 0, UNCONFIRMED),
        (_known(1, _known_member(MemberSettings.CHANGING)), 0, UNCONFIRMED),
        (_known(2, digest="another-doc-2"), 2, UNCONFIRMED),
        (_known(1, _known_member(None)), 1, "active"),
        (_known(1, _known_member(MemberSettings.IN_EFFECT, 1)), 1, "active"),
        (_known(2, _known_member(MemberSettings.CHANGING, 1)), 1, "active"),
    ],
    ids=[
        "no-snapshot", "another-agent", "never-ran", "never-ran-and-behind", "conflict",
        "nothing-to-run-before", "behind", "being-applied",
    ],
)
def test_without_evidence_the_document_is_not_in_effect(
    reconciled: Any, revision: int, state: str
) -> None:
    shown = _read(_app(reconciled, running=True))
    assert (shown.revision, shown.state, shown.reason) == (revision, state, None)
    assert shown.document_digest != "doc-2"


def test_cell_show_preserves_evidence_when_document_digests_disagree() -> None:
    app = _app(_known(2, digest="worker-acknowledged-doc"), running=True)
    agent = SimpleNamespace(agent_id="a.one", actor="foo", uri=_URI)
    payload: dict[str, Any] = {"members": []}

    _show_settings_in_effect(app, agent, _active_snapshot(2), payload)

    assert payload["effectiveRevision"] == 2
    assert payload["effectiveDocumentDigest"] == "worker-acknowledged-doc"
    assert payload["state"] == "degraded"
    assert payload["reason"] is None


@pytest.mark.parametrize(
    "members",
    [
        (),
        (_known_member(None),),
        (_known_member(MemberSettings.IN_EFFECT, 1),),
        (_known_member(None, last_error="missing-local-facts:foo:no-record"),),
    ],
    ids=["no-members", "nothing-to-run", "no-policy", "stopped"],
)
def test_a_cell_with_nothing_left_to_confirm_is_active(members: tuple[Any, ...]) -> None:
    shown = _read(_app(_known(2, *members)))
    assert (shown.revision, shown.document_digest) == (2, "doc-2")
    assert (shown.state, shown.reason) == ("active", None)


@pytest.mark.parametrize(
    ("running", "stored"),
    [(True, ()), (False, ((None, "running"),))],
    ids=["running", "to-run"],
)
def test_a_member_without_usable_facts_does_not_confirm_the_document(
    running: bool, stored: tuple[tuple[str | None, str], ...]
) -> None:
    member = _known_member(None, 1, last_error="missing-local-facts:foo:model")
    shown = _read(_app(_known(2, member), running=running, stored=stored))
    assert (shown.revision, shown.document_digest) == (1, "doc-1")
    assert (shown.state, shown.reason) == ("degraded", "missing-local-facts:foo:model")


def test_a_member_that_is_stored_as_stopped_is_not_waited_for() -> None:
    member = _known_member(None, 1, last_error="missing-local-facts:foo:no-record")
    shown = _read(_app(_known(2, member), stored=((None, "stopped"),)))
    assert (shown.revision, shown.state, shown.reason) == (2, "active", None)


def test_a_member_whose_process_ended_shows_the_error_of_the_process() -> None:
    member = _known_member(MemberSettings.NOT_IN_EFFECT, 1, last_error="older")
    shown = _read(_app(_known(2, member), ended="exit 1"))
    assert (shown.revision, shown.state, shown.reason) == (1, "degraded", "exit 1")


def test_a_running_member_does_not_speak_for_a_declared_one_that_never_ran() -> None:
    declared = _known_member(None, name="w1", last_error="missing-local-facts:w1:no-record")
    own = _known_member(MemberSettings.IN_EFFECT, 2)
    shown = _read(_app(_known(2, own, declared), running=True, stored=((None, "running"),)))
    assert (shown.revision, shown.state, shown.reason) == (2, "active", None)


def test_evidence_about_a_newer_document_brings_its_own_revision() -> None:
    member = _known_member(MemberSettings.IN_EFFECT, 3, policy_digest="policy-3")
    shown = _read(_app(_known(3, member), running=True))
    assert (shown.revision, shown.document_digest, shown.state) == (3, "doc-3", "active")
    assert shown.observed == (3, "doc-3")
    assert (shown.members[_URI].policy_revision, shown.members[_URI].policy_digest) == (
        3, "policy-3",
    )


@pytest.mark.parametrize(
    ("path", "public"),
    [
        ("/home/synthetic-person/private/pkg.whl", "~/private/pkg.whl"),
        ("/Users/synthetic-person/private/pkg.whl", "~/private/pkg.whl"),
        ("/root/private/pkg.whl", "~/private/pkg.whl"),
        ("C:\\Users\\synthetic-person\\private\\pkg.whl", "~\\private\\pkg.whl"),
        ("/srv/people/synthetic-person/private/pkg.whl", "~/private/pkg.whl"),
    ],
)
def test_an_ordinary_error_names_no_home(
    monkeypatch: pytest.MonkeyPatch, path: str, public: str
) -> None:
    monkeypatch.setenv("HOME", "/srv/people/synthetic-person")
    member = _known_member(MemberSettings.NOT_IN_EFFECT, 1, last_error=f"open {path} failed")
    shown = _read(_app(_known(2, member), running=True))
    assert shown.reason == shown.members[_URI].reason == f"open {public} failed"


def test_an_ordinary_error_names_no_credential() -> None:
    error = "refused: Authorization: Bearer synthetic-token-1234567890"
    member = _known_member(MemberSettings.NOT_IN_EFFECT, 1, last_error=error)
    shown = _read(_app(_known(2, member), running=True))
    assert shown.reason == shown.members[_URI].reason == "refused: Authorization: [REDACTED]"
