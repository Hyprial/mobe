"""U1 security assertions use disposable state and synthetic identities only."""
from __future__ import annotations

import json
import shutil
import stat

import pytest

import mobe.identity as identity
from mobe.core.app.application import DaemonApplication
from mobe.kernel import DaemonRequestError, machine_fallback_fingerprint, MachineIdentity
from mobe.core.engine.interface import export_bundle
from tests.support.user_keys import (
    current_signing,
    database,
    day,
    digest,
    forget_database,
    OldFiles,
    signing_rows,
    signing_view,
)


def api():
    surface = getattr(identity, "UserKey", None)
    assert surface is not None, "daemon-owned user signing-key core must exist"
    return surface


def store(tmp_path, **overrides):
    fingerprint = overrides.pop("fingerprint", "synthetic-machine")
    args = dict(state_dir=tmp_path / "state", owner="alice@test.invalid",
                subject="synthetic-sub", device_uid="test-device",
                identity=MachineIdentity("known", "test", fingerprint))
    args.update(overrides)
    return api().Store(**args)


def test_private_material_is_local_and_status_is_public(tmp_path):
    keys = store(tmp_path)
    state = tmp_path / "state"
    first = keys.ensure()
    assert first == keys.ensure()
    assert first["state"] == "unbound"
    record = signing_view(state)
    private = current_signing(state)["private_key"]
    assert record["key_id"] == first["keyId"]
    assert record["subject"] == "synthetic-sub"
    assert "casdoorSub" not in record and "casdoorSub" not in first
    assert "subject" not in first
    path = database(state)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert "privateKey" not in first
    leaked = private in json.dumps([first, keys.status()])
    assert not leaked
    agent = tmp_path / "agents" / "synthetic-agent"
    agent.mkdir(parents=True)
    (agent / "config.json").write_text("{}")
    bundle = tmp_path / "bundle"
    manifest = export_bundle(agent, bundle, owner=keys.owner, actor="synthetic-agent",
                             source_machine="synthetic-node", created_at="2026-10-31T00:00:00Z")
    assert [entry.path for entry in manifest.entries] == ["config.json"]
    for exported in bundle.rglob("*"):
        if exported.is_file():
            leaked = private.encode() in exported.read_bytes()
            assert not leaked
    before = digest(state)
    shutil.move(str(agent), str(tmp_path / "moved-agent"))
    shutil.rmtree(tmp_path / "moved-agent")
    assert keys.ensure()["keyId"] == first["keyId"]
    assert digest(state) == before
    assert not list((tmp_path / "agents").rglob("key.json"))
    assert not list((tmp_path / "agents").rglob("keys.sqlite"))


@pytest.mark.parametrize("level", ["identity", "keys.sqlite", "user-keys", "owner", "key.json"])
def test_symlink_never_followed(tmp_path, level):
    keys = store(tmp_path)
    keys.ensure()
    state = tmp_path / "state"
    external = tmp_path / "external"
    external.mkdir()
    if level in ("identity", "keys.sqlite"):
        target = {"identity": database(state).parent, "keys.sqlite": database(state)}[level]
        sentinel = external / "keys.sqlite"
    else:
        old = OldFiles(state, keys.owner)
        old.write_current(current_signing(state))
        forget_database(state)
        target = {"user-keys": old.root.parent, "owner": old.root, "key.json": old.current}[level]
        sentinel = external / old.root.name / "key.json" if level == "user-keys" else external / "key.json"
    sentinel.parent.mkdir(exist_ok=True)
    sentinel.write_text("DO-NOT-READ-OR-WRITE")
    if target.is_dir():
        shutil.rmtree(target)
        target.symlink_to(external, target_is_directory=True)
    else:
        target.unlink()
        target.symlink_to(sentinel)
    with pytest.raises(api().Error) as caught:
        keys.ensure()
    assert caught.value.code == "USER_KEY_QUARANTINED"
    assert sentinel.read_text() == "DO-NOT-READ-OR-WRITE"
    assert "DO-NOT-READ" not in str(caught.value)


@pytest.mark.parametrize("level,mode", [("identity", 0o755), ("keys.sqlite", 0o644),
                                        ("owner", 0o755), ("key.json", 0o644)])
def test_loose_modes_refused(tmp_path, level, mode):
    keys = store(tmp_path)
    keys.ensure()
    state = tmp_path / "state"
    path = database(state)
    if level in ("owner", "key.json"):
        old = OldFiles(state, keys.owner)
        old.write_current(current_signing(state))
        forget_database(state)
        (old.root if level == "owner" else old.current).chmod(mode)
    else:
        (path.parent if level == "identity" else path).chmod(mode)
    with pytest.raises(api().Error) as caught:
        keys.status()
    assert caught.value.code == "USER_KEY_QUARANTINED"


@pytest.mark.parametrize("status", ["absent", "unreadable"])
def test_non_known_identity_keeps_existing_signing_key(tmp_path, status):
    original = store(tmp_path, fingerprint="old-machine")
    first = original.ensure()
    before = digest(tmp_path / "state")
    current = store(
        tmp_path,
        identity=MachineIdentity(status, "linux-machine-id", None if status == "unreadable" else "new-machine"),
    )

    assert current.status()["keyId"] == first["keyId"]
    assert digest(tmp_path / "state") == before


@pytest.mark.parametrize("field", ["subject", "device_uid"])
def test_unreadable_identity_still_refuses_another_user_or_device(tmp_path, field):
    original = store(tmp_path)
    original.ensure()
    before = digest(tmp_path / "state")
    current = store(
        tmp_path, identity=MachineIdentity("unreadable", "linux-machine-id", None), **{field: "other"}
    )

    with pytest.raises(api().Error) as caught:
        current.load_for_signing()
    assert caught.value.code == "USER_KEY_QUARANTINED"
    assert digest(tmp_path / "state") == before


def test_known_fallback_signing_key_is_upgraded_without_rotation(tmp_path):
    fallback = machine_fallback_fingerprint()
    original = store(tmp_path, fingerprint=fallback)
    first = original.ensure()
    current = store(
        tmp_path,
        identity=MachineIdentity("known", "linux-machine-id", "new-machine"),
    )

    result = current.status()

    assert result["keyId"] == first["keyId"]
    assert signing_view(tmp_path / "state")["machine_fingerprint"] == "new-machine"


def test_known_other_machine_quarantines_signing_key_and_logs_sources(tmp_path, caplog):
    original = store(tmp_path, fingerprint="old-machine")
    original.ensure()
    current = store(
        tmp_path,
        identity=MachineIdentity("known", "linux-machine-id", "new-machine"),
    )

    assert current.status()["state"] == "quarantined"
    assert "machine identity quarantined: unknown -> linux-machine-id" in caplog.text
    assert "old-machine" not in caplog.text
    assert "new-machine" not in caplog.text
    assert "alice@test.invalid" not in caplog.text
    assert "test-device" not in caplog.text


def test_copied_home_quarantines_then_login_rekeys_and_sets_the_old_key_aside(tmp_path):
    original = store(tmp_path)
    old = original.ensure()
    state = tmp_path / "state"
    private = current_signing(state)["private_key"]
    copied = store(tmp_path, fingerprint="another-machine")
    assert copied.status()["state"] == "quarantined"
    assert signing_view(state)["state"] == "quarantined"
    new = copied.ensure()
    assert new["keyId"] != old["keyId"]
    assert new["state"] == "unbound"
    [aside] = [{name: value for name, value in row.items() if name != "private_key"}
               for row in signing_rows(state) if not row["is_current"]]
    assert (aside["key_id"], aside["state"], aside["set_aside_on"]) == (
        old["keyId"], "quarantined", day().isoformat())
    assert signing_view(state)["key_id"] == new["keyId"]
    reused = current_signing(state)["private_key"] == private
    assert not reused
    leaked = private in json.dumps([new, copied.status()])
    assert not leaked


@pytest.mark.parametrize("field", ["subject", "casdoorSub"])
def test_signing_rejects_tampered_subject_schema(tmp_path, field):
    keys = store(tmp_path)
    keys.ensure()
    state = tmp_path / "state"
    path = OldFiles(state, keys.owner).write_current(current_signing(state))
    forget_database(state)
    record = json.loads(path.read_text())
    record[field] = "synthetic-sub" if field == "casdoorSub" else "other-sub"
    if field == "casdoorSub":
        record.pop("subject", None)
    path.write_text(json.dumps(record))
    with pytest.raises(api().Error) as caught:
        keys.load_for_signing()
    assert caught.value.code == "USER_KEY_QUARANTINED"


def test_signing_rejects_duplicate_subject_fields(tmp_path):
    keys = store(tmp_path)
    keys.ensure()
    state = tmp_path / "state"
    path = OldFiles(state, keys.owner).write_current(current_signing(state))
    forget_database(state)
    original = path.read_text()
    path.write_text('{"subject":"other-sub",' + original.lstrip()[1:])
    with pytest.raises(api().Error) as caught:
        keys.load_for_signing()
    assert caught.value.code == "USER_KEY_QUARANTINED"


def test_slug_collision_is_not_key_adoption(tmp_path):
    first = store(tmp_path, owner="alice@test.invalid").ensure()
    second = store(tmp_path, owner="alice-test.invalid").ensure()
    assert second["keyId"] != first["keyId"]
    assert store(tmp_path, owner="alice@test.invalid").status()["keyId"] == first["keyId"]


def test_slug_collision_never_adopts_the_old_file_of_the_other_owner(tmp_path):
    keys = store(tmp_path, owner="alice@test.invalid")
    keys.ensure()
    state = tmp_path / "state"
    path = OldFiles(state, keys.owner).write_current(current_signing(state))
    forget_database(state)
    before = path.read_bytes()
    with pytest.raises(api().Error):
        store(tmp_path, owner="alice-test.invalid").ensure()
    unchanged = path.read_bytes() == before
    assert unchanged and not database(state).exists()


@pytest.mark.parametrize("owner", ["..", ".", "", "/"])
def test_path_traversal_owner_refused(tmp_path, owner):
    with pytest.raises(api().Error):
        store(tmp_path, owner=owner).ensure()


def test_sub_change_cannot_reuse_same_owner_key(tmp_path):
    keys = store(tmp_path)
    old = keys.ensure()
    changed = store(tmp_path, subject="different-sub")
    assert changed.status()["state"] == "quarantined"
    assert changed.ensure()["keyId"] != old["keyId"]


@pytest.mark.parametrize("method", ["userKey.sign", "userKey.rotate", "userKey.revoke"])
def test_worker_cannot_claim_operator_through_ipc(tmp_path, method):
    # Exercise the real public router even on the RED parent, without starting
    # a daemon. Production readiness and stores are outside this auth assertion.
    import threading
    app = object.__new__(DaemonApplication)
    app._restore_done = threading.Event()
    app._restore_done.set()
    app._inbox = app._harnesses = app._presence = object()
    app.owner = "alice@test.invalid"
    app.state_dir = tmp_path / "state"
    app.mobe_home = tmp_path
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, {"purpose": "org.join", "payload": {},
                            "caller": "operator", "actor": "user:alice@test.invalid"},
                   _trusted_message_origin="worker")
    assert caught.value.code == "LOCAL_OPERATOR_REQUIRED"
