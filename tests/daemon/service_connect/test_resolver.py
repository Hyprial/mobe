from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from mobe.core.edge.services.service_connect import ProtectedResolver, ServiceConnectError
from mobe.kernel import current_uid, harden_private_path, posix_metadata_enforced, private_metadata_violation
from tests.support.windows_suite.private_paths import make_nonprivate

from .support import ADDRESS, SERVER_PUBLIC, write_access


def test_protected_record_resolves_exact_device_port_without_repr_leak(tmp_path) -> None:
    path = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(path, space_id="space-services")
    resolver = ProtectedResolver(path)

    snapshot = resolver.load()
    record = snapshot.resolve_device("sub2api", 8080)
    assert record.device_id == "sub2api"
    assert record.server_public == SERVER_PUBLIC
    assert record.address == ADDRESS
    assert record.generation == 7
    assert ADDRESS not in repr(record)
    assert SERVER_PUBLIC not in repr(record)
    assert snapshot.catalog_trust is not None
    assert snapshot.catalog_trust.space_id == "space-services"


@pytest.mark.parametrize(
    "mutate,code",
    [
        (lambda value: value["devices"][0].update(enabled=False), "SERVICE_DEVICE_UNAVAILABLE"),
        (lambda value: value["devices"][0].update(ports=[9000]), "SERVICE_NOT_AUTHORIZED"),
        (lambda value: value["devices"].append(dict(value["devices"][0])), "SERVICE_REGISTRY_INVALID"),
    ],
)
def test_disabled_denied_and_duplicate_records_fail_closed(tmp_path, mutate, code) -> None:
    path = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(path)
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)
    resolver = ProtectedResolver(path)

    with pytest.raises(ServiceConnectError) as raised:
        resolver.load().resolve_device("sub2api", 8080)
    assert raised.value.code == code
    assert ADDRESS not in str(raised.value)


def test_permissions_owner_symlink_and_duplicate_json_keys_are_rejected(tmp_path) -> None:
    path = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(path)
    make_nonprivate(path)
    with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
        ProtectedResolver(path).load()

    harden_private_path(path, mode=0o600)
    target = path.with_name("real.json")
    path.replace(target)
    path.symlink_to(target.name)
    with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
        ProtectedResolver(path).load()

    path.unlink()
    target.replace(path)
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw.replace('"schemaVersion": 1', '"schemaVersion": 1, "schemaVersion": 1'), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(ServiceConnectError) as raised:
        ProtectedResolver(path).load()
    assert raised.value.code == "SERVICE_REGISTRY_INVALID"

    assert private_metadata_violation(path, path.lstat(), mode=0o600) is None


def test_same_generation_changed_material_is_rejected_but_new_generation_is_allowed(tmp_path) -> None:
    path = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(path)
    resolver = ProtectedResolver(path)
    resolver.load()
    value = json.loads(path.read_text(encoding="utf-8"))
    value["devices"][0]["address"] = "tcChangedPrivateAddressForTestsOnly"
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(ServiceConnectError, match="revision is inconsistent"):
        resolver.load()

    value["devices"][0]["generation"] = 8
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)
    assert resolver.load().resolve_device("sub2api", 8080).generation == 8


def _assert_foreign_owner_is_rejected(path, monkeypatch) -> None:
    if posix_metadata_enforced():
        with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
            ProtectedResolver(path, expected_uid=current_uid() + 1).load()
        return

    import win32security

    get_security_info = win32security.GetNamedSecurityInfo
    foreign_sid = win32security.CreateWellKnownSid(win32security.WinWorldSid, None)

    def foreign_owner(name, *args):
        descriptor = get_security_info(name, *args)
        if name == str(path):
            return SimpleNamespace(
                GetSecurityDescriptorOwner=lambda: foreign_sid,
                GetSecurityDescriptorDacl=descriptor.GetSecurityDescriptorDacl,
            )
        return descriptor

    with monkeypatch.context() as patch:
        patch.setattr(win32security, "GetNamedSecurityInfo", foreign_owner)
        with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
            ProtectedResolver(path).load()


def test_relative_ancestor_symlink_hardlink_oversize_and_uid_mismatch_fail_closed(
    tmp_path, monkeypatch,
) -> None:
    path = tmp_path / "state" / "tailcat" / "service-access.json"
    write_access(path)

    with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
        ProtectedResolver("relative/service-access.json").load()

    _assert_foreign_owner_is_rejected(path, monkeypatch)

    linked_dir = tmp_path / "state" / "linked-tailcat"
    linked_dir.symlink_to(path.parent, target_is_directory=True)
    with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
        ProtectedResolver(linked_dir / "service-access.json").load()
    linked_dir.unlink()

    hardlink = path.with_name("hardlink.json")
    os.link(path, hardlink)
    try:
        with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
            ProtectedResolver(path).load()
    finally:
        hardlink.unlink()

    path.write_bytes(b"{" + b" " * (1024 * 1024 + 10) + b"}")
    path.chmod(0o600)
    with pytest.raises(ServiceConnectError, match="protected service access unavailable"):
        ProtectedResolver(path).load()
