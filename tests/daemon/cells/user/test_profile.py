"""Owner display names use the committed local login and the existing user cell."""

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sqlite3

import pytest

from mobe.core.app.composition.cells.wiring import cell_runtime, close_cell_runtime
from mobe.core.app.onboarding.lifecycle.user_cell import ensure_login_cell
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs, OrgFsError
from mobe.identity import IdentityTransactionLock, read_identity_snapshot, remove_logout_artifacts
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.cells.user.devices.test_device_operator import Application
from tests.daemon.cells.user.test_login_recovery import CELL_ID, commit


@pytest.fixture
def app(tmp_path):
    home = tmp_path / "profile"
    commit(home)
    instance = Application(home, LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    with IdentityTransactionLock.acquire(home):
        ensure_login_cell(home, instance.state_dir, read_identity_snapshot(home))
    try:
        yield instance
    finally:
        close_cell_runtime(instance)


def read(app, **params):
    return app.handle("user.profile.get", params, _trusted_message_origin="ipc")


def save(app, name, revision=1, *, origin="ipc", **extra):
    params = {"displayName": name, "expectedRevision": revision, **extra}
    return app.handle("user.profile.set", params, _trusted_message_origin=origin)


def test_display_name_survives_reopen_and_only_changes_the_owner_cell_name(app):
    assert read(app) == {"displayName": None, "revision": 1}
    runtime = cell_runtime(app)
    before = runtime.lookup(CELL_ID)
    original = read_identity_snapshot(app.mobe_home)
    saved = {"displayName": "初夏 海", "revision": 2}
    assert save(app, "  初夏 海 ") == saved
    assert read(app) == saved
    after = runtime.lookup(CELL_ID)
    assert after == replace(before, name="初夏 海", revision=2, updated_at_ms=after.updated_at_ms)
    assert save(app, "初夏 海", 2) == saved
    assert read_identity_snapshot(app.mobe_home) == original
    close_cell_runtime(app)
    reopened = Application(app.mobe_home, app.fs)
    try:
        assert read(reopened) == saved
    finally:
        close_cell_runtime(reopened)


def test_revision_zero_is_stale_and_an_astral_character_counts_once(app):
    with pytest.raises(DaemonRequestError) as refused:
        save(app, "stale", 0)
    assert refused.value.code == "PROFILE_REVISION_CONFLICT"
    assert refused.value.data == {"displayName": None, "revision": 1}
    name = "🌱" * 64
    assert save(app, name) == read(app) == {"displayName": name, "revision": 2}


def test_binding_without_login_cell_never_initializes_one(tmp_path):
    home = tmp_path / "no-cell"
    commit(home)
    instance = Application(home, LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    try:
        for call in (lambda: read(instance), lambda: save(instance, "x")):
            with pytest.raises(DaemonRequestError) as refused:
                call()
            assert refused.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert cell_runtime(instance).lookup(CELL_ID) is None
    finally:
        close_cell_runtime(instance)


def test_old_and_concurrent_writers_see_the_current_value(app):
    def attempt(name):
        try:
            return True, save(app, name)
        except DaemonRequestError as error:
            assert error.code == "PROFILE_REVISION_CONFLICT"
            return False, error.data

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("春", "夏")))
    current = read(app)
    assert current["revision"] == 2
    assert current["displayName"] in ("春", "夏")
    assert sorted(results) == [(False, current), (True, current)]
    assert attempt("秋") == (False, current)
    assert read(app) == current


@pytest.mark.parametrize("bad", ["", "  ", "a" * 65, "a\nb", "a\x00b", "a\x7fb", "a\x85b"])
def test_invalid_display_names_do_not_advance_revision(app, bad):
    with pytest.raises(DaemonRequestError) as refused:
        save(app, bad)
    assert refused.value.code == ipc_errors.INVALID_ARGUMENT
    assert read(app)["revision"] == 1


@pytest.mark.parametrize("change", ["owner", "user_id", "user_issuer", "logout", "writer", "closed"])
def test_unverified_or_unavailable_home_cannot_read_or_write_a_name(app, change):
    if change == "logout":
        remove_logout_artifacts(app.mobe_home)
    elif change == "writer":
        app.fs = LocalOrgFs(author="user:bob", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    elif change == "closed":
        close_cell_runtime(app)
    else:
        setattr(app, change, "different")
    for call in (lambda: read(app), lambda: save(app, "Other")):
        with pytest.raises(DaemonRequestError) as refused:
            call()
        assert refused.value.code in (ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.DAEMON_UNAVAILABLE)


def test_operator_and_parameters_cannot_select_another_principal(app):
    for call in (lambda: read(app, owner="bob"), lambda: save(app, "Other", userId="bob"),
                 lambda: save(app, "Other", True), lambda: save(app, "Other", -1),
                 lambda: save(app, "Other", origin="worker")):
        with pytest.raises(DaemonRequestError) as refused:
            call()
        assert refused.value.code in (ipc_errors.LOCAL_OPERATOR_REQUIRED, ipc_errors.INVALID_ARGUMENT)
    assert read(app) == {"displayName": None, "revision": 1}


def test_uncommitted_storage_failure_has_no_success_or_visible_name(app, monkeypatch):
    runtime = cell_runtime(app)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("private storage detail")

    with monkeypatch.context() as patch:
        patch.setattr(runtime._cache, "put", fail)
        with pytest.raises(DaemonRequestError) as refused:
            save(app, "not committed")
        assert refused.value.code == ipc_errors.DAEMON_UNAVAILABLE
        assert "private storage detail" not in str(refused.value)
    assert read(app) == {"displayName": None, "revision": 1}


def test_profile_orgfs_failure_is_async_and_does_not_change_request_outcome(app, monkeypatch):
    real_write = app.fs.write_text
    attempts = []

    def uncertain(*args, **kwargs):
        attempts.append(args)
        raise OrgFsError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"})

    monkeypatch.setattr(app.fs, "write_text", uncertain)
    assert save(app, "local intent") == {"displayName": "local intent", "revision": 2}
    runtime = cell_runtime(app)
    runtime.run_once()
    assert attempts
    assert runtime.dirty()
    monkeypatch.setattr(app.fs, "write_text", real_write)
    runtime.run_once()
    assert not runtime.dirty()
    assert read(app) == {"displayName": "local intent", "revision": 2}


@pytest.mark.parametrize("peer", [None, 1003])
def test_every_local_process_reads_and_saves_the_profile(app, peer):
    app._ipc_peer.pid = peer
    assert read(app) == {"displayName": None, "revision": 1}
    assert save(app, "Agent") == {"displayName": "Agent", "revision": 2}


@pytest.mark.parametrize("origin", ["worker", "mobile", "http", None])
def test_another_origin_cannot_read_or_save_the_profile(app, origin):
    for method, params in (("user.profile.get", {}), ("user.profile.set", {"displayName": "X", "expectedRevision": 1})):
        with pytest.raises(DaemonRequestError) as refused:
            app.handle(method, params, _trusted_message_origin=origin)
        assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert read(app) == {"displayName": None, "revision": 1}
