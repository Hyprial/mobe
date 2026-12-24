# Each stop is injected at one durable step of the creation, with the real
# storage underneath; the calls enter through the method registry, because it
# replaces a code that org.create does not declare.
"""A creation that stops after a save says so, and the same call finishes it."""

import errno
import json
from uuid import uuid4

import pytest

from mobe.core.domain.cells.kinds.org.network import ipc, service
from mobe.core.domain.cells.kinds.org.network.create import claim, recovery, sub_org
from mobe.core.domain.cells.kinds.org.network.create import handler as create_handler
from mobe.core.domain.cells.kinds.org.network.create.handler import claim_and_create_default_org
from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_delete
from mobe.core.domain.cells.kinds.org.network.policy import ACL_POLICY_DOC
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.domain.cells.kinds.org.network.state import add_left_org, org_create_intent, update_org_create
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import spaces
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import unknown_outcome
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.org.network.uuid_claim.support import FakeOrgRegistryBackend, IsolatedOrgApp
from tests.daemon.orgfs.create_retry.support import FIRST, SECOND, fail_create_and_cleanup, space_path

UNKNOWN = ipc_errors.SUBMIT_OUTCOME_UNKNOWN
STOP = "injected stop"
CREATE = {"role": "member", "resource": "org", "action": "create"}
READ = {"role": "owner", "resource": "directory/*", "action": "read"}


@pytest.fixture
def registry():
    return FakeOrgRegistryBackend()


@pytest.fixture
def app(tmp_path, registry):
    made = IsolatedOrgApp(tmp_path, node_id="node-test", registry_claim=registry)
    yield made
    made.close()


def _create(app, sid, name="Original"):
    return METHOD_REGISTRY.invoke(app, "org.create", {"name": name, "spaceId": sid})


def _raises(error):
    def stop(*_args, **_kwargs):
        raise error

    return stop


def _stop_intent(module, field):
    def install(patch, _app):
        update = module.update_org_create

        def stop(home, org, **values):
            if values.get(field) is not None:
                raise RuntimeError(STOP)
            return update(home, org, **values)

        patch.setattr(module, "update_org_create", stop)

    return install


def _stop_state(state, error):
    def install(patch, _app):
        put = OrgFsDirectoryStore.put_org_meta

        def stop(store, org, record):
            if record["state"] == state:
                raise error
            return put(store, org, record)

        patch.setattr(OrgFsDirectoryStore, "put_org_meta", stop)

    return install


def _stop_roots(patch, _app):
    patch.setattr(OrgFsDirectoryStore, "ensure_org_directory_roots", _raises(ValueError(STOP)))


def _stop_tailnet(patch, app):
    patch.setitem(app._forwarding_supervisor.failures, "membership-init", "AUTHORITY_UNREACHABLE")


def _stop_reconcile(patch, app):
    patch.setattr(app, "_request_forwarding_reconcile", _raises(RuntimeError(STOP)))


def _stop_registry(error):
    def install(patch, _app):
        patch.setattr(ipc, "org_registry_changed", _raises(error))

    return install


@pytest.mark.parametrize(("install", "cause"), [
    pytest.param(_stop_intent(service, "directory_space_id"), "RuntimeError", id="directory-space"),
    pytest.param(_stop_intent(recovery, "acl_space_id"), "RuntimeError", id="acl-space"),
    pytest.param(
        _stop_state("creating", OrgFsError("unavailable", {"message": STOP})), f"unavailable: {STOP}",
        id="creating-state",
    ),
    pytest.param(
        _stop_state("creating", unknown_outcome("unknown", STOP)), f"{UNKNOWN}: {STOP}", id="undecided-later-write",
    ),
    pytest.param(_stop_roots, "ValueError", id="directory-roots"),
    pytest.param(_stop_tailnet, "AUTHORITY_UNREACHABLE: Fake membership operation refused.", id="tailnet"),
    pytest.param(_stop_state("active", RuntimeError(STOP)), "RuntimeError", id="active-state"),
    pytest.param(_stop_reconcile, "RuntimeError", id="forwarding"),
    pytest.param(_stop_registry(DaemonRequestError("unavailable", STOP)), f"unavailable: {STOP}", id="registry-member"),
    pytest.param(
        _stop_registry(DaemonRequestError("DAEMON_ERROR", "DAEMON_ERROR in registry")),
        "DAEMON_ERROR: DAEMON_ERROR in registry", id="registry-code-prefix",
    ),
    pytest.param(_stop_registry(DaemonRequestError("unavailable", "unavailable")), "unavailable", id="registry-bare-code"),
    pytest.param(
        _stop_registry(DaemonRequestError("unavailable", "unavailable: storage is closing")),
        "unavailable: storage is closing", id="registry-coded-text",
    ),
])
def test_a_stop_after_the_save_says_saved_and_the_same_call_finishes(app, registry, monkeypatch, install, cause):
    sid = str(uuid4())
    with monkeypatch.context() as patch:
        install(patch, app)
        with pytest.raises(DaemonRequestError) as stopped:
            _create(app, sid)
    assert (stopped.value.code, stopped.value.data) == (UNKNOWN, {"commitState": "saved"})
    assert str(stopped.value) == (
        f"The organization was saved, but creation did not finish ({cause}). "
        "Repeat with the same spaceId, name and parent."
    )
    assert sid in app.space_ids()

    result = _create(app, sid)
    assert result["spaceId"] == sid
    assert result["name"] == "Original"
    assert app.space_ids() == {sid, result["aclSpaceId"]}
    assert app.tailnet_ids() == {sid}
    assert json.loads(app._runtime.facade.read_text(sid, ORG_META_DOC)[0])["state"] == "active"
    assert org_create_intent(app.mobe_home, f"group-{sid}") is None
    assert [call["org_id"] for call in registry.calls] == [sid]


def _saved_answer(stopped, cause):
    assert (stopped.value.code, stopped.value.data) == (UNKNOWN, {"commitState": "saved"})
    assert str(stopped.value) == (
        f"The organization was saved, but creation did not finish ({cause}). "
        "Repeat with the same spaceId, name and parent."
    )


@pytest.mark.parametrize("parent", [False, True], ids=["root", "sub-organization"])
def test_a_repeat_whose_prepare_fails_says_saved_until_the_fault_is_gone(app, monkeypatch, parent):
    root = _create(app, str(uuid4()), "Parent") if parent else None
    sid = str(uuid4())
    params = {"name": "Child" if parent else "Original", "spaceId": sid}
    if root is not None:
        params["parent"] = root["org"]

    def create():
        return METHOD_REGISTRY.invoke(app, "org.create", params)

    with monkeypatch.context() as patch:
        _stop_intent(recovery, "acl_space_id")(patch, app)
        with pytest.raises(DaemonRequestError) as stopped:
            create()
    assert stopped.value.data == {"commitState": "saved"}
    assert sid in app.space_ids()

    path = str(app.mobe_home / "state" / "orgfs" / "spaces" / sid / "meta.delta")
    if parent:
        app._forwarding_supervisor.failures["membership-status"] = "MEMBERSHIP_STORE_INVALID"
        cause = "MEMBERSHIP_STORE_INVALID: Fake membership operation refused."
    else:
        monkeypatch.setattr(claim, "prepare_create", _raises(OSError(errno.ENOSPC, "No space left on device", path)))
        cause = "OSError: No space left on device"
    for _attempt in range(2):
        with pytest.raises(DaemonRequestError) as stopped:
            create()
        _saved_answer(stopped, cause)
        assert str(app.mobe_home) not in str(stopped.value)
        assert sid in app.space_ids()

    if parent:
        del app._forwarding_supervisor.failures["membership-status"]
    else:
        monkeypatch.undo()
    result = create()
    assert result["spaceId"] == sid
    assert result["name"] == params["name"]
    assert (result.get("parent") is not None) is parent
    assert json.loads(app._runtime.facade.read_text(sid, ORG_META_DOC)[0])["state"] == "active"
    assert org_create_intent(app.mobe_home, f"group-{sid}") is None


def test_a_first_call_whose_prepare_fails_keeps_its_error(app, monkeypatch):
    sid = str(uuid4())
    monkeypatch.setattr(claim, "prepare_create", _raises(OSError(STOP)))
    with pytest.raises(OSError, match=STOP):
        _create(app, sid)
    assert app.space_ids() == set()
    assert org_create_intent(app.mobe_home, f"group-{sid}") is None


@pytest.mark.parametrize("code", [ipc_errors.INVALID_ARGUMENT, "unknown-space"])
def test_a_repeat_that_can_never_finish_keeps_its_error(app, monkeypatch, code):
    root = _create(app, str(uuid4()), "Parent")
    sid = str(uuid4())
    params = {"name": "Child", "spaceId": sid, "parent": root["org"]}
    with monkeypatch.context() as patch:
        _stop_intent(recovery, "acl_space_id")(patch, app)
        with pytest.raises(DaemonRequestError):
            METHOD_REGISTRY.invoke(app, "org.create", params)
    assert sid in app.space_ids()
    if code == "unknown-space":
        monkeypatch.setattr(sub_org, "walk_parent_chain", _raises(OrgNetworkError(code, "parent org does not exist")))
    else:
        params["parent"] = f"group-{sid}"
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "org.create", params)
    assert refused.value.code == code
    assert "Repeat" not in str(refused.value)
    assert sid in app.space_ids()


@pytest.mark.parametrize("kind", ["permission", "no-space", "text", "value", "runtime"])
def test_an_error_without_a_code_sends_no_local_path(app, monkeypatch, kind):
    sid = str(uuid4())
    path = str(app.mobe_home / "state" / "orgfs" / "spaces" / sid / "meta.delta")
    other = str(app.mobe_home / "state" / "orgfs" / "spaces" / sid / "index")
    errors = {
        "permission": PermissionError(errno.EACCES, "Permission denied", path),
        "no-space": OSError(errno.ENOSPC, "No space left on device", path, None, other),
        "text": OSError(f"could not write {path}"),
        "value": ValueError(path),
        "runtime": RuntimeError(path),
    }
    causes = {
        "permission": "PermissionError: Permission denied",
        "no-space": "OSError: No space left on device",
        "text": "OSError",
        "value": "ValueError",
        "runtime": "RuntimeError",
    }
    error = errors[kind]
    _stop_state("creating", error)(monkeypatch, app)
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    answer = {"code": stopped.value.code, "message": str(stopped.value), "data": stopped.value.data}
    assert answer == {
        "code": UNKNOWN,
        "message": (
            f"The organization was saved, but creation did not finish ({causes[kind]}). "
            "Repeat with the same spaceId, name and parent."
        ),
        "data": {"commitState": "saved"},
    }
    assert str(app.mobe_home) not in json.dumps(answer)
    (level, event, fields), = [row for row in app.events if row[1] == "org.org.create.unfinished"]
    assert (level, event) == ("warn", "org.org.create.unfinished")
    assert fields == {
        "org": f"group-{sid}", "spaceId": sid, "detail": f"{type(error).__name__}: {error}",
    }
    assert path in fields["detail"]


def test_a_detached_runtime_is_not_built_again_for_the_saved_answer(app, monkeypatch):
    sid = str(uuid4())
    calls = []

    def stop(_store, _org, _record):
        monkeypatch.setattr(IsolatedOrgApp, "_orgfs_runtime", None)
        raise OrgFsError("unavailable", {"message": STOP})

    monkeypatch.setattr(OrgFsDirectoryStore, "put_org_meta", stop)
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    assert (stopped.value.code, str(stopped.value)) == ("unavailable", f"unavailable: {STOP}")
    assert sid in app.space_ids()

    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: calls.append(True) or app._runtime)
    error = OrgFsError("unavailable", {"message": STOP})
    with pytest.raises(OrgFsError) as plain:
        with create_handler._report_saved(app, f"group-{sid}", sid, [True]):
            raise error
    assert plain.value is error
    assert calls == []


def test_an_organization_left_before_the_answer_is_not_saved(app, monkeypatch):
    sid = str(uuid4())

    def leave_then_stop(reason, **_fields):
        if reason != "org-create":
            return True
        add_left_org(app.mobe_home, f"group-{sid}")
        raise RuntimeError(STOP)

    monkeypatch.setattr(app, "_request_forwarding_reconcile", leave_then_stop)
    with pytest.raises(RuntimeError, match=STOP):
        _create(app, sid)


def test_an_organization_deleted_before_the_answer_is_not_saved(app, monkeypatch):
    sid = str(uuid4())
    org = f"group-{sid}"

    def delete_then_stop(reason, **_fields):
        if reason != "org-create":
            return True
        preview = ipc_org_delete(app, {"org": org})
        assert preview["phase"] == "pending-confirmation"
        deleted = ipc_org_delete(
            app, {"org": org, "confirmed": True, "operationId": preview["operationId"]},
        )
        assert deleted["phase"] == "complete"
        raise RuntimeError(STOP)

    monkeypatch.setattr(app, "_request_forwarding_reconcile", delete_then_stop)
    with pytest.raises(RuntimeError, match=STOP):
        _create(app, sid)
    assert [row["org"] for row in METHOD_REGISTRY.invoke(app, "org.list", {})["orgs"]] == []
    with pytest.raises(DaemonRequestError) as refused:
        _create(app, sid)
    assert refused.value.code == ipc_errors.ORG_ALREADY_DELETED


def test_an_undecided_directory_space_is_unknown_and_the_same_call_finishes(app, monkeypatch):
    sid = str(uuid4())
    with monkeypatch.context() as patch:
        patch.setattr(spaces, "timestamp", lambda: FIRST)
        fired = fail_create_and_cleanup(patch, space_path(app.state_dir, sid))
        with pytest.raises(DaemonRequestError) as stopped:
            _create(app, sid)
    assert fired["discard.rename"] == 1
    assert (stopped.value.code, stopped.value.data) == (UNKNOWN, {"commitState": "unknown"})
    assert f"may have been saved, but creation did not finish ({UNKNOWN}: " in str(stopped.value)
    assert app.space_ids() == set()

    monkeypatch.setattr(spaces, "timestamp", lambda: SECOND)
    result = _create(app, sid)
    assert result["space"]["createdAt"] == FIRST
    assert app.space_ids() == {sid, result["aclSpaceId"]}


def test_a_saved_space_that_cannot_be_opened_is_saved(app, monkeypatch):
    sid = str(uuid4())
    monkeypatch.setattr(app._runtime.facade, "create_space", _raises(unknown_outcome("saved", STOP)))
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    assert app.space_ids() == set()
    assert (stopped.value.code, stopped.value.data) == (UNKNOWN, {"commitState": "saved"})
    assert f"was saved, but creation did not finish ({UNKNOWN}: {STOP})" in str(stopped.value)


def test_the_unknown_outcome_is_declared_and_never_retried():
    spec = METHOD_REGISTRY.get("org.create").spec
    declared = {error.code: error for error in spec.errors}
    assert "commitState" in declared[UNKNOWN].data_schema["properties"]
    assert spec.retry == "never"


def test_a_directory_space_proved_not_written_keeps_its_error(app, monkeypatch):
    sid = str(uuid4())
    refused = OrgFsError("unavailable", {"message": STOP})
    monkeypatch.setattr(app._runtime.facade, "create_space", _raises(refused))
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    assert (stopped.value.code, str(stopped.value)) == ("unavailable", f"unavailable: {STOP}")
    assert app.space_ids() == set()


def test_an_actor_timeout_after_the_save_keeps_its_error(app, monkeypatch):
    sid = str(uuid4())
    late = OrgNetworkError(ipc_errors.ORG_ACTOR_TIMEOUT, STOP, {"timeoutSeconds": 1.0})
    _stop_state("creating", late)(monkeypatch, app)
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    assert sid in app.space_ids()
    assert (stopped.value.code, stopped.value.data) == (ipc_errors.ORG_ACTOR_TIMEOUT, {"timeoutSeconds": 1.0})


@pytest.mark.parametrize(("ending", "code"), [
    ("deleted", ipc_errors.ORG_ALREADY_DELETED), ("left", "unknown-space"),
])
def test_an_organization_that_ended_during_creation_is_not_offered_for_repeat(app, monkeypatch, ending, code):
    sid = str(uuid4())
    fs = app._runtime.facade
    create = fs.create_space

    def create_then_end(name, *, space_id=None):
        info = create(name, space_id=space_id)
        if ending == "left":
            add_left_org(app.mobe_home, name)
        else:
            fs.mkdir(sid, "directory")
            fs.write_text(sid, ORG_META_DOC, json.dumps({"state": "deleted"}))
        return info

    monkeypatch.setattr(fs, "create_space", create_then_end)
    with pytest.raises(DaemonRequestError) as stopped:
        _create(app, sid)
    assert app.space_ids() == {sid}
    assert stopped.value.code == code
    assert "Repeat" not in str(stopped.value)


def test_a_refused_repeat_with_another_name_keeps_its_error(app, monkeypatch):
    sid = str(uuid4())
    with monkeypatch.context() as patch:
        _stop_intent(recovery, "acl_space_id")(patch, app)
        with pytest.raises(RuntimeError):
            _create(app, sid)
    before = app.space_ids()
    assert sid in before
    with pytest.raises(DaemonRequestError) as refused:
        _create(app, sid, "Other")
    assert refused.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert "another initial name" in str(refused.value)
    assert app.space_ids() == before


def _join_as_another_owner(app, created, *grants):
    app._runtime.facade.invite(created["spaceId"], "user:bob@example")
    _write_grants(app, created, *grants)
    app.owner = "bob@example"


def _write_grants(app, created, *grants):
    document = json.dumps({"version": 1, "grants": list(grants)})
    app._runtime.facade.write_text(created["aclSpaceId"], ACL_POLICY_DOC, document)


@pytest.mark.parametrize(("install", "joined"), [
    pytest.param(_stop_roots, False, id="own-directory-roots"),
    pytest.param(_stop_state("active", OrgFsError("unavailable", {"message": STOP})), False, id="own-active-state"),
    pytest.param(_stop_reconcile, False, id="own-forwarding"),
    pytest.param(_stop_roots, True, id="joined-directory-roots"),
])
def test_a_complete_organization_keeps_the_error_of_a_later_step(app, monkeypatch, install, joined):
    sid = str(uuid4())
    created = _create(app, sid)
    if joined:
        _join_as_another_owner(app, created, CREATE)
    install(monkeypatch, app)
    with pytest.raises(RuntimeError, match=STOP) as stopped:
        _create(app, sid)
    assert getattr(stopped.value, "code", None) != UNKNOWN
    assert "Repeat" not in str(stopped.value)
    assert org_create_intent(app.mobe_home, f"group-{sid}") is None


@pytest.mark.parametrize("joined", [False, True], ids=["own", "joined"])
def test_a_complete_organization_that_the_policy_refuses_keeps_the_refusal(app, joined):
    sid = str(uuid4())
    created = _create(app, sid)
    if joined:
        _join_as_another_owner(app, created, READ)
    else:
        _write_grants(app, created, READ)
    with pytest.raises(DaemonRequestError) as refused:
        _create(app, sid)
    assert refused.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert "'create' on 'org'" in str(refused.value)


@pytest.mark.parametrize(("acl", "code"), [
    ("gone", "ORG_ACTION_NOT_AUTHORIZED"), ("two-candidates", "ambiguous-space"),
])
def test_a_creation_that_can_never_resume_is_not_offered_for_repeat(app, monkeypatch, acl, code):
    sid = str(uuid4())
    org = f"group-{sid}"
    with monkeypatch.context() as patch:
        _stop_intent(recovery, "acl_space_id")(patch, app)
        with pytest.raises(RuntimeError):
            _create(app, sid)
    if acl == "gone":
        update_org_create(app.mobe_home, org, acl_space_id=str(uuid4()))
    else:
        app._runtime.facade.create_space(f"{org}-acl")
    before = app.space_ids()
    for _attempt in range(2):
        with pytest.raises(DaemonRequestError) as refused:
            _create(app, sid)
        assert refused.value.code == code
        assert "Repeat" not in str(refused.value)
    assert app.space_ids() == before
    assert org_create_intent(app.mobe_home, org) is not None


def test_the_original_error_wins_when_the_saved_check_fails(app, monkeypatch):
    sid = str(uuid4())
    with monkeypatch.context() as patch:
        def stop(_store, _org, _record):
            facade = app._runtime.facade
            spaces = facade.spaces

            def closed():
                patch.setattr(facade, "spaces", spaces)
                raise RuntimeError("orgfs is closed")

            patch.setattr(facade, "spaces", closed)
            raise OrgFsError("unavailable", {"message": STOP})

        patch.setattr(OrgFsDirectoryStore, "put_org_meta", stop)
        with pytest.raises(DaemonRequestError) as stopped:
            _create(app, sid)
    assert (stopped.value.code, str(stopped.value)) == ("unavailable", f"unavailable: {STOP}")
    assert sid in app.space_ids()


@pytest.mark.parametrize("error", [AssertionError(STOP), NameError(STOP), ImportError(STOP)], ids=lambda error: type(error).__name__)
def test_a_programming_error_after_the_save_is_not_an_answer(app, monkeypatch, error):
    sid = str(uuid4())
    _stop_state("creating", error)(monkeypatch, app)
    with pytest.raises(type(error)) as stopped:
        _create(app, sid)
    assert stopped.value is error
    assert sid in app.space_ids()


def test_first_login_keeps_the_original_code(app, monkeypatch):
    _stop_tailnet(monkeypatch, app)
    with pytest.raises(DaemonRequestError) as stopped:
        claim_and_create_default_org(app, "Original")
    assert stopped.value.code == "AUTHORITY_UNREACHABLE"
    assert app.space_ids()
