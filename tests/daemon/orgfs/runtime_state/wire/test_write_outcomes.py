"""Check write outcome replies against a fresh read of the actual OrgFS files."""

from __future__ import annotations

import json
import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.commit import StateCommit
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import DocRegistry
from mobe.core.edge.adapters.storage.replicated_spaces.state.files import FileStateStore
from mobe.core.edge.adapters.storage.replicated_spaces.state.interface import CommitNotWritten
from mobe.core.edge.api.ipc.ipc_request_owner import IpcRequestOwner
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import ipc_errors
from tests.support.runtime._owned_applications import owned_applications as owned_applications

from .test_request_surface import _application


CASES = {
    "create": ("create", {"name": "team"}, {}, {}, set(), set()),
    "new-text": ("write", {"text": "new"}, {}, {"a": "new"}, set(), set()),
    "existing-text": ("write", {"text": "new"}, {"a": "old"}, {"a": "new"}, set(), set()),
    "bytes": ("write", {"contentB64": "bmV3"}, {}, {"a": "bmV3"}, set(), set()),
    "import": ("import", {}, {}, {"a": "bmV3"}, set(), set()),
    "mkdir": ("mkdir", {}, {}, {"a": "dir"}, set(), set()),
    "move": ("move", {"sourcePath": "a", "destinationPath": "b"}, {"a": "old"}, {"b": "old"}, set(), set()),
    "trash": ("remove", {}, {"a": "old"}, {}, set(), {"a"}),
    "permanent": ("remove", {"permanent": True}, {"a": "old"}, {}, set(), set()),
    "restore": ("restore", {"node": "a"}, {}, {"a": "old"}, {"a"}, set()),
    "invite": ("invite", {"user": "user:bob"}, {}, {}, set(), set()),
    "remove-member": ("remove_member", {"user": "user:bob"}, {}, {}, set(), set()),
}


def _call(app, method, **params):
    return METHOD_REGISTRY.invoke(app, f"orgfs.{method}", params, trusted_message_origin="ipc")


@pytest.fixture
def app(tmp_path, monkeypatch):
    application = _application(tmp_path / "original", monkeypatch)
    application._restore_done.set()
    actor_host = application._agent_session_domains.actor_hosts.host_for("ipc")
    application._ipc_request_owner = IpcRequestOwner(actor_host=actor_host)
    with monkeypatch.context() as patch:
        patch.setattr(application, "_inbox", object())
        patch.setattr(application, "_harnesses", object())
        patch.setattr(application, "_presence", object())
        yield application


def _request(app, method, params):
    frame = {"version": 1, "id": "write-1", "method": f"orgfs.{method}", "params": params}
    return app._response(json.dumps(frame).encode())


def test_unknown_outcome_declarations_are_limited_to_these_writes():
    declaring = {
        spec.name: spec for spec in METHOD_REGISTRY.specs
        if spec.name.startswith("orgfs.")
        and ipc_errors.SUBMIT_OUTCOME_UNKNOWN in {error.code for error in spec.errors}
    }
    assert set(declaring) == {f"orgfs.{method}" for method, *_ in CASES.values()}
    assert all(spec.mutates and spec.retry == "never" for spec in declaring.values())


def _snapshot(app, space_id):
    files = {}
    for node in _call(app, "ls", spaceId=space_id)["nodes"]:
        path = node["path"]
        if node["kind"] == "dir":
            files[path] = "dir"
        else:
            data = _call(app, "read", spaceId=space_id, path=path, waitSeconds=0)
            files[path] = data.get("text", data.get("contentB64"))
    trashed = {node["path"] for node in _call(app, "trash", spaceId=space_id)["nodes"]}
    members = {row["user"] for row in _call(app, "members", spaceId=space_id)["members"]}
    return files, trashed, members


def _arm_after_save(app, fs, patch, case, completed, faults):
    def fail(*_args, **_kwargs):
        assert len(completed) == 1
        faults.append("after-save")
        raise OSError("injected after the save")

    if case == "permanent":
        patch.setattr(fs, "retained_blob_digests", fail)
    elif case in {"trash", "remove-member"}:
        real = fs._commit if case == "remove-member" else fs._write_tree

        def finish_then_fail(*args, **kwargs):
            real(*args, **kwargs)
            fail()

        hook = "_commit" if case == "remove-member" else "_write_tree"
        patch.setattr(fs, hook, finish_then_fail)
    else:
        patch.setattr(app, "_orgfs_json", fail)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("phase", ["before", "unknown", "saved"])
def test_daemon_write_outcome(app, tmp_path, monkeypatch, case, phase):
    fs = app._require_orgfs_runtime().facade
    method, options, old_files, new_files, old_trash, new_trash = CASES[case]
    params = dict(options)
    space_id = None
    if case != "create":
        space_id = _call(app, "create", name="team")["space_id"]
        params["spaceId"] = space_id
        if method in {"write", "import", "mkdir", "remove"}:
            params["path"] = "a"
        if "a" in old_files or old_trash:
            _call(app, "write", spaceId=space_id, path="a", text="old")
        if old_trash:
            _call(app, "remove", spaceId=space_id, path="a")
        if case == "remove-member":
            _call(app, "invite", spaceId=space_id, user="user:bob")
    if case == "import":
        source = tmp_path / "source.bin"
        source.write_bytes(b"new")
        params.update(source=str(source), **{"from": "user:owner@example.com"})

    attempts = []
    completed = []
    faults = []
    real_commit = FileStateStore.commit
    real_factory = fs._store_factory

    def commit(store, batch):
        attempts.append(store.space_id)
        if phase == "before":
            faults.append("before")
            raise CommitNotWritten("injected before the write")
        real_commit(store, batch)
        completed.append(store.space_id)
        if phase == "unknown":
            faults.append("unknown")
            raise OSError("injected ambiguous store failure")

    def open_store(target, create):
        if target in completed:
            faults.append("reopen")
            raise OSError("injected reopen failure")
        return real_factory(target, create)

    def discard(_space_id):
        faults.append("discard")
        raise OSError("injected discard failure")

    with monkeypatch.context() as patch:
        patch.setattr(FileStateStore, "commit", commit)
        if phase == "unknown":
            patch.setattr(fs, "_store_factory", open_store)
            if case == "create":
                patch.setattr(fs, "_store_discard", discard)
        if phase == "saved":
            _arm_after_save(app, fs, patch, case, completed, faults)
        response = _request(app, method, params)

    assert len(attempts) == 1, response
    assert completed == ([] if phase == "before" else attempts)
    wanted_faults = {
        "before": ["before"], "saved": ["after-save"], "unknown": ["unknown", "reopen"],
    }[phase]
    if phase == "unknown" and case == "create":
        wanted_faults = [*wanted_faults, "discard"]
    assert faults == wanted_faults

    clone_dir = tmp_path / "reopened"
    shutil.copytree(tmp_path / "original" / "state", clone_dir / "state")
    reopened = _application(clone_dir, monkeypatch)
    if case == "create":
        spaces = _call(reopened, "spaces")["spaces"]
        assert {row["space_id"] for row in spaces} == set(completed)
    else:
        files, trash, members = _snapshot(reopened, space_id)
        assert (files, trash) == ((old_files, old_trash) if phase == "before" else (new_files, new_trash))
        assert ("user:bob" in members) == (case == ("remove-member" if phase == "before" else "invite"))

    assert set(response) == {"version", "id", "error"}
    assert (response["version"], response["id"]) == (1, "write-1")
    error = response["error"]
    if phase == "before":
        assert (error["code"], error.get("data")) == ("unavailable", {})
    else:
        assert (error["code"], error.get("data")) == (ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": phase})
        assert phase in error["message"]


def test_creation_reports_saved_when_candidate_publication_fails(app, tmp_path, monkeypatch):
    bridge = app._require_org_context_bridge()
    completed = []
    faults = []
    real_commit = FileStateStore.commit

    def commit(store, batch):
        real_commit(store, batch)
        completed.append(store.space_id)

    def fail():
        assert len(completed) == 1
        faults.append("candidate-publication")
        raise OrgFsError(ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"})

    monkeypatch.setattr(FileStateStore, "commit", commit)
    monkeypatch.setattr(bridge, "publish_accepted", fail)
    response = _request(app, "create", {"name": "context"})
    assert faults == ["candidate-publication"]
    assert len(completed) == 1
    clone_dir = tmp_path / "reopened"
    shutil.copytree(tmp_path / "original" / "state", clone_dir / "state")
    spaces = _call(_application(clone_dir, monkeypatch), "spaces")["spaces"]
    assert [(row["space_id"], row["name"]) for row in spaces] == [(completed[0], "context")]
    assert response["error"] == {
        "code": ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
        "message": "OrgFS write was saved but follow-up work failed.",
        "data": {"commitState": "saved"},
    }


@pytest.mark.parametrize("discard_fails", [False, True])
def test_creation_that_fails_after_its_commit_answers_what_is_on_disk(app, tmp_path, monkeypatch, discard_fails):
    fs = app._require_orgfs_runtime().facade
    completed = []
    faults = []
    real_commit = FileStateStore.commit

    def commit(store, batch):
        real_commit(store, batch)
        completed.append(store.space_id)

    def refresh(_registry, *_args, **_kwargs):
        faults.append("vectors")
        raise OSError("injected vector read failure")

    def rebuild(_commit, _space, registry):
        faults.append("rebuild")
        registry.broken = True
        return False

    def discard(_space_id):
        faults.append("discard")
        raise OSError("injected discard failure")

    with monkeypatch.context() as patch:
        patch.setattr(FileStateStore, "commit", commit)
        patch.setattr(DocRegistry, "refresh_vectors", refresh)
        patch.setattr(StateCommit, "_rebuild", rebuild)
        if discard_fails:
            patch.setattr(fs, "_store_discard", discard)
        response = _request(app, "create", {"name": "team"})

    assert len(completed) == 1, response
    assert faults == ["vectors", "rebuild", *["discard"] * discard_fails]
    clone_dir = tmp_path / "reopened"
    shutil.copytree(tmp_path / "original" / "state", clone_dir / "state")
    spaces = _call(_application(clone_dir, monkeypatch), "spaces")["spaces"]
    assert [row["space_id"] for row in spaces] == (completed if discard_fails else [])
    error = response["error"]
    if discard_fails:
        assert (error["code"], error["data"]) == (ipc_errors.SUBMIT_OUTCOME_UNKNOWN, {"commitState": "unknown"})
    else:
        assert error["code"] == "unavailable"
