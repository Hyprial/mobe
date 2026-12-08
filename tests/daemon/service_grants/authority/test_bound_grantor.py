"""A published device row does not authorize a new grant or a renewal after binding loss."""

import json

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
from mobe.core.domain.cells.service_grants import service as grant_service
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.service_grants.binding import SUBJECTS, commit_login
from tests.daemon.service_grants.fixes.test_ipc_hardening import _publish_local_device, routed as routed
from tests.daemon.service_grants.test_service_grants_core import ORG, _write_user_provider

PARAMS = {
    "org": ORG, "port": 8447, "device": "bob/device-b", "name": "cache",
    "credential": {"entryId": "cache", "fieldName": "KEY"},
}


@pytest.mark.parametrize("renew", [False, True], ids=["create", "renew"])
@pytest.mark.parametrize("change", [
    "missing-login", "corrupt-login",
    "missing-pin", "logout", "pin-owner", "pin-issuer", "pin-sub", "serving-sub", "serving-issuer", "no-resolver",
])
def test_unverified_grantor_is_refused_before_key_read_or_document_change(routed, monkeypatch, renew, change):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    _write_user_provider(app.mobe_home, "cache", {"KEY": "isolated-grant-fixture"})
    if renew:
        original = app.handle("service.grant", PARAMS)["grant"]["grantId"]
        original_record = store.read_service_grant(ORG, "alice", original)
    before = store.list_service_grants(ORG)
    settings = app.mobe_home / "settings.json"
    record = json.loads(settings.read_text())
    if change == "missing-login":
        (app.mobe_home / "secrets" / "login.json").unlink()
    elif change == "corrupt-login":
        (app.mobe_home / "secrets" / "login.json").write_text("{")
    elif change == "missing-pin":
        del record["homeAccount"]
    elif change == "logout":
        record.pop("owner")
    elif change == "pin-owner":
        record["homeAccount"]["owner"] = "bob"
    elif change == "pin-issuer":
        record["homeAccount"]["issuer"] = "https://other.invalid"
    elif change == "pin-sub":
        record["homeAccount"]["userId"] = SUBJECTS["bob"]
    elif change == "serving-sub":
        app.user_id = SUBJECTS["bob"]
    elif change == "serving-issuer":
        app.user_issuer = "https://other.invalid"
    else:
        monkeypatch.setattr(app, "_bound_grantor", None)
    settings.write_text(json.dumps(record))
    reads = []
    monkeypatch.setattr(grant_service, "_read_secret", lambda *_args: reads.append(True) or b"fixture")
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", {**PARAMS, "note": "new value"})
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert not reads
    assert store.list_service_grants(ORG) == before
    assert not [e for e in app.events if e[2] == "service.grant.updated"]
    if renew:
        assert store.read_service_grant(ORG, "alice", original) == original_record
        listed = app.handle("service.grants", {"org": ORG})
        assert [grant["grantId"] for grant in listed["granted"]] == [original]
        revoked = app.handle("service.revoke", {"org": ORG, "grantId": original})
        assert revoked["revoked"] is True


@pytest.mark.parametrize("boundary", ["before-key-read", "after-key-read"])
def test_changed_binding_during_grant_cannot_publish(routed, monkeypatch, boundary):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    reads = []

    def read_key(*_args):
        reads.append(True)
        app.user_issuer = "https://other.invalid"
        return b"isolated-key"

    if boundary == "before-key-read":
        check_room = grant_service.ServiceGrantService._check_room

        def check_and_unbind(service, org):
            check_room(service, org)
            app.user_id = None

        monkeypatch.setattr(grant_service.ServiceGrantService, "_check_room", check_and_unbind)
    monkeypatch.setattr(grant_service, "_read_secret", read_key)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", PARAMS)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert reads == ([True] if boundary == "after-key-read" else [])
    assert store.list_service_grants(ORG) == []


@pytest.mark.parametrize("loss", ["before-request", "after-lookup"])
def test_unbound_credential_free_grant_does_not_clean_old_documents(routed, monkeypatch, loss):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    params = {"org": ORG, "port": 8447, "device": "@members"}
    monkeypatch.setattr(grant_service, "_now_ms", lambda: 100)
    old = app.handle("service.grant", {**params, "expiresAtMs": 101})["grant"]["grantId"]
    before = store.read_service_grant(ORG, "alice", old)
    monkeypatch.setattr(grant_service, "_now_ms", lambda: 101 + grant_service.CLEANUP_AFTER_MS + 1)
    if loss == "before-request":
        app.user_id = None
    else:
        current = grant_service.ServiceGrantService._current

        def select_and_logout(*args, **kwargs):
            selected = current(*args, **kwargs)
            app.user_id = None
            return selected

        monkeypatch.setattr(grant_service.ServiceGrantService, "_current", select_and_logout)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", params)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert store.service_grant_ids(ORG, "alice") == [old]
    assert store.read_service_grant(ORG, "alice", old) == before


def test_renewal_does_not_revoke_duplicates_after_binding_loss(routed, monkeypatch):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    params = {"org": ORG, "port": 8447, "device": "@members"}
    original = app.handle("service.grant", params)["grant"]["grantId"]
    document = store.read_service_grant(ORG, "alice", original)
    extra = grant_service.generate_grant_id()
    store.put_service_grant(ORG, "alice", extra, {**document, "grantId": extra})
    before = store.list_service_grants(ORG)
    effective = grant_service.ServiceGrantService._own_effective

    def list_and_logout(*args, **kwargs):
        matches = effective(*args, **kwargs)
        app.user_id = None
        return matches

    monkeypatch.setattr(grant_service.ServiceGrantService, "_own_effective", list_and_logout)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", params)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert store.list_service_grants(ORG) == before


def test_binding_loss_mid_cleanup_refuses_and_reports_what_it_removed(routed, monkeypatch):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    clock = [100]
    monkeypatch.setattr(grant_service, "_now_ms", lambda: clock[0])
    params = {"org": ORG, "port": 8447, "device": "bob/device-b"}
    first = app.handle("service.grant", {**params, "expiresAtMs": 101})["grant"]["grantId"]
    document = store.read_service_grant(ORG, "alice", first)
    second = grant_service.generate_grant_id()
    store.put_service_grant(ORG, "alice", second, {**document, "grantId": second})
    clock[0] = 101 + grant_service.CLEANUP_AFTER_MS + 1
    remove = OrgFsDirectoryStore.remove_service_grant
    removed: list[str] = []

    def remove_then_unbind(self, org, owner, grant_id):
        outcome = remove(self, org, owner, grant_id)
        removed.append(grant_id)
        app.user_id = None
        return outcome

    monkeypatch.setattr(OrgFsDirectoryStore, "remove_service_grant", remove_then_unbind)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", params)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert len(removed) == 1
    assert store.service_grant_ids(ORG, "alice") == [second if removed[0] == first else first]
    cleaned = [event for event in app.events if event[2] == "service.grant.cleaned"]
    assert cleaned == [("info", "service", "service.grant.cleaned", {
        "org": ORG, "grantor": "alice", "grantIds": removed,
    })]


def test_port_withdrawal_keeps_remaining_documents_after_binding_loss(routed, monkeypatch):
    from mobe.core.domain.cells.service_grants.ipc import build_service

    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    ids = {
        app.handle("service.grant", {"org": ORG, "port": 8447, "device": target})["grant"]["grantId"]
        for target in ("@members", "bob/device-b")
    }
    put = OrgFsDirectoryStore.put_service_grant

    def write_then_logout(self, org, owner, grant_id, document):
        outcome = put(self, org, owner, grant_id, document)
        app.user_id = None
        return outcome

    monkeypatch.setattr(OrgFsDirectoryStore, "put_service_grant", write_then_logout)
    result = build_service(app).revoke_all_for_port(8447)
    assert len(result["revoked"]) == 1
    remaining, = ids - {result["revoked"][0]["grantId"]}
    assert result["failed"] == [{"org": ORG, "grantId": remaining, "code": ipc_errors.SERVICE_NOT_AUTHORIZED}]
    assert store.read_service_grant(ORG, "alice", remaining)["revokedAtMs"] is None


def test_renewal_stops_revoking_duplicates_when_grantor_logs_out(routed, monkeypatch):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)
    params = {"org": ORG, "port": 8447, "device": "@members"}
    original = app.handle("service.grant", params)["grant"]["grantId"]
    document = store.read_service_grant(ORG, "alice", original)
    duplicates = [grant_service.generate_grant_id() for _ in range(2)]
    for duplicate in duplicates:
        store.put_service_grant(ORG, "alice", duplicate, {
            **document, "grantId": duplicate, "grantedAtMs": document["grantedAtMs"] + 1,
        })
    put = OrgFsDirectoryStore.put_service_grant

    def write_then_logout(self, org, owner, grant_id, record):
        outcome = put(self, org, owner, grant_id, record)
        app.user_id = None
        return outcome

    monkeypatch.setattr(OrgFsDirectoryStore, "put_service_grant", write_then_logout)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", params)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert store.read_service_grant(ORG, "alice", original) == document
    assert sum(store.read_service_grant(ORG, "alice", gid)["revokedAtMs"] is not None for gid in duplicates) == 1


def test_same_account_relogin_during_key_read_cannot_publish(routed, monkeypatch):
    app, store = routed["app"], routed["store"]
    _publish_local_device(routed)

    def relogin(*_args):
        commit_login(app.mobe_home, 2)
        return b"isolated-key"

    monkeypatch.setattr(grant_service, "_read_secret", relogin)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle("service.grant", PARAMS)
    assert refused.value.code == ipc_errors.SERVICE_NOT_AUTHORIZED
    assert store.list_service_grants(ORG) == []


def test_same_account_relogin_can_list_and_revoke_existing_grant(routed):
    app = routed["app"]
    _publish_local_device(routed)
    grant = app.handle("service.grant", {"org": ORG, "port": 8447, "device": "@members"})["grant"]
    commit_login(app.mobe_home, 2)
    listed = app.handle("service.grants", {"org": ORG})
    assert [row["grantId"] for row in listed["granted"]] == [grant["grantId"]]
    result = app.handle("service.revoke", {"org": ORG, "grantId": grant["grantId"]})
    assert result["revoked"] is True
