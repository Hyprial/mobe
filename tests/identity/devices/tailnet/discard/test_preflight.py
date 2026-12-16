import json
import os
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.identity import TailnetCredentialError, TransportCredentialError
from mobe.kernel import mkdir_private_directory, posix_metadata_enforced, private_metadata_violation
from tests.support.windows_suite.private_paths import make_nonprivate
from . import Context, inventory, stage, targets


def denied_without_mutation(w, h, home):
    before = inventory(home)
    error = None
    try:
        w.discard_staged(h, confirmed=True)
    except (TailnetCredentialError, TransportCredentialError, OSError) as caught:
        error = caught
    assert inventory(home) == before, "preflight allowed actual staging deletion"
    assert isinstance(error, (TailnetCredentialError, TransportCredentialError))
    assert error.__context__ is None
    assert error.__cause__ is None
    return error


def test_discard_refuses_nonprivate_home_without_deleting(tmp_path, monkeypatch):
    from mobe.core.edge.services.tailnet.credentials import staging

    w = Context(tmp_path).workflow()
    h = stage(w)
    if posix_metadata_enforced():
        def refuse_home(path, metadata, *, mode):
            if path == tmp_path:
                assert mode is None
                return "unsafe-acl"
            return private_metadata_violation(path, metadata, mode=mode)

        monkeypatch.setattr(staging, "private_metadata_violation", refuse_home, raising=False)
    else:
        make_nonprivate(tmp_path)
    assert denied_without_mutation(w, h, tmp_path).code == "TRANSPORT_STORAGE_UNSAFE"


def test_discard_accepts_existing_owned_home_with_portable_privacy(tmp_path):
    home = tmp_path / "home"
    if posix_metadata_enforced():
        directory = tmp_path / "directory"
        directory.mkdir()
        alias = tmp_path / "alias"
        alias.symlink_to(directory, target_is_directory=True)
        home = alias / "home"
    mkdir_private_directory(home)
    w = Context(home).workflow()
    h = stage(w)
    key, enrollment = targets(home, w, h)
    if posix_metadata_enforced():
        home.chmod(0o750)
    assert w.discard_staged(h, confirmed=True)["phase"] == "DISCARDED"
    assert not key.exists()
    assert not enrollment.exists()


@pytest.mark.parametrize(
    "field",
    ["operationId", "owner", "deviceUid", "expectedCredentialGeneration", "spkiSha256"],
)
def test_enrollment_five_fields_match_frozen_operation_before_delete(tmp_path, field):
    w = Context(tmp_path).workflow()
    h = stage(w)
    _, enrollment = targets(tmp_path, w, h)
    payload = json.loads(enrollment.read_bytes())
    payload[field] = {
        "operationId": str(uuid4()),
        "owner": "other",
        "deviceUid": uuid4().hex,
        "expectedCredentialGeneration": 1,
        "spkiSha256": "0" * 64,
    }[field]
    enrollment.write_text(json.dumps(payload))
    denied_without_mutation(w, h, tmp_path)


@pytest.mark.parametrize(
    "case",
    ["key-spki", "home", "path", "installed-spki", "missing-key", "missing-enrollment"],
)
def test_frozen_paths_key_binding_and_installed_key_are_checked(tmp_path, case):
    w = Context(tmp_path).workflow()
    h = stage(w)
    key, enrollment = targets(tmp_path, w, h)
    op = w._operations[h]
    if case == "key-spki":
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key.write_bytes(
            other.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    elif case == "home":
        op.staged = replace(op.staged, _home=tmp_path / "other")
    elif case == "path":
        other = key.with_name("other.pem")
        other.write_bytes(key.read_bytes())
        other.chmod(0o600)
        op.staged = replace(op.staged, _key_path=other)
    elif case == "installed-spki":
        committed = tmp_path / "secrets/transport/device-key.pem"
        committed.write_bytes(key.read_bytes())
        committed.chmod(0o600)
    elif case == "missing-key":
        key.unlink()
    else:
        enrollment.unlink()
    denied_without_mutation(w, h, tmp_path)


def _alter_lstat(patch, target, field, change):
    lstat = Path.lstat

    def altered(path):
        metadata = lstat(path)
        if path != target:
            return metadata
        fields, extra = metadata.__reduce__()[1]
        fields = list(fields)
        fields[field] = change(fields[field])
        return os.stat_result(fields, extra)

    patch.setattr(Path, "lstat", altered)


def _wrong_owner(patch, target):
    if posix_metadata_enforced():
        _alter_lstat(patch, target, stat.ST_UID, lambda uid: uid + 1)
        return

    from mobe.kernel.impl.manysys.fs import private_access

    windows = private_access._windows_security()
    security = windows.security
    wrong_sid = security.CreateWellKnownSid(security.WinWorldSid, None)

    class WrongOwnerSecurity:
        def __getattr__(self, name):
            return getattr(security, name)

        def GetNamedSecurityInfo(self, name, *args):
            descriptor = security.GetNamedSecurityInfo(name, *args)
            if Path(name) != target:
                return descriptor
            return SimpleNamespace(
                GetSecurityDescriptorOwner=lambda: wrong_sid,
                GetSecurityDescriptorDacl=descriptor.GetSecurityDescriptorDacl,
            )

    patch.setattr(private_access, "_windows_security", lambda: replace(windows, security=WrongOwnerSecurity()))


@pytest.mark.parametrize("target", ["key", "enrollment", "committed"])
@pytest.mark.parametrize(
    "kind", ["symlink", "hardlink", "fifo", "directory", "mode", "uid"]
)
def test_all_file_safety_checks_precede_first_unlink(
    tmp_path, monkeypatch, target, kind
):
    w = Context(tmp_path).workflow()
    h = stage(w)
    key, enrollment = targets(tmp_path, w, h)
    path = {
        "key": key,
        "enrollment": enrollment,
        "committed": tmp_path / "secrets/transport/device-key.pem",
    }[target]
    if target == "committed":
        path.write_bytes(key.read_bytes())
        path.chmod(0o600)
    if kind == "mode":
        make_nonprivate(path)
    elif kind == "uid":
        _wrong_owner(monkeypatch, path)
    elif kind == "fifo" and not hasattr(os, "mkfifo"):
        before = inventory(tmp_path)
        with monkeypatch.context() as patch:
            _alter_lstat(patch, path, stat.ST_MODE, lambda mode: stat.S_IFIFO | stat.S_IMODE(mode))
            assert denied_without_mutation(w, h, tmp_path).code == "TRANSPORT_STORAGE_UNSAFE"
        assert inventory(tmp_path) == before
        return
    else:
        path.unlink()
        if kind == "symlink":
            path.symlink_to(tmp_path / "outside-missing")
        if kind == "hardlink":
            outside = tmp_path / "other-file"
            outside.write_text("unrelated")
            outside.chmod(0o600)
            os.link(outside, path)
        if kind == "fifo":
            os.mkfifo(path, 0o600)
        if kind == "directory":
            path.mkdir(mode=0o700)
    assert denied_without_mutation(w, h, tmp_path).code == "TRANSPORT_STORAGE_UNSAFE"


@pytest.mark.parametrize(
    "directory",
    [
        "home",
        "secrets",
        "secrets/transport",
        "secrets/transport/staged",
        "operation",
        "state",
        "state/transport",
    ],
)
def test_directory_owner_is_checked_without_deleting(tmp_path, monkeypatch, directory):
    w = Context(tmp_path).workflow()
    h = stage(w)
    key, _ = targets(tmp_path, w, h)
    path = (
        tmp_path
        if directory == "home"
        else key.parent
        if directory == "operation"
        else tmp_path / directory
    )
    _wrong_owner(monkeypatch, path)
    assert denied_without_mutation(w, h, tmp_path).code == "TRANSPORT_STORAGE_UNSAFE"


@pytest.mark.parametrize("target", ["operation", "state"])
@pytest.mark.parametrize("kind", ["symlink", "mode"])
def test_directory_type_and_mode_are_checked(tmp_path, target, kind):
    w = Context(tmp_path).workflow()
    h = stage(w)
    key, enrollment = targets(tmp_path, w, h)
    path = key.parent if target == "operation" else enrollment.parent
    if kind == "mode":
        make_nonprivate(path)
    else:
        moved = path.with_name(path.name + "-moved")
        path.rename(moved)
        path.symlink_to(moved, target_is_directory=True)
    assert denied_without_mutation(w, h, tmp_path).code == "TRANSPORT_STORAGE_UNSAFE"


def test_unsupported_algorithm_key_parser_failure_preserves_staging_conflict_and_files(
    tmp_path, monkeypatch
):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization

    detail = "synthetic unsupported algorithm detail"
    w = Context(tmp_path).workflow()
    h = stage(w)
    key, enrollment = targets(tmp_path, w, h)
    before = inventory(tmp_path)

    def unsupported(*_args, **_kwargs):
        raise UnsupportedAlgorithm(detail)

    monkeypatch.setattr(serialization, "load_pem_private_key", unsupported)
    with pytest.raises(TransportCredentialError) as caught:
        w.discard_staged(h, confirmed=True)
    error = caught.value
    assert error.code == "TRANSPORT_STAGING_CONFLICT"
    assert str(error) == "transport staging key is unreadable"
    assert detail not in str(error)
    assert detail not in repr(error)
    assert error.__context__ is None
    assert error.__cause__ is None
    assert key.is_file()
    assert enrollment.is_file()
    assert inventory(tmp_path) == before
