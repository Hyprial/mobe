"""New device records must be private before the transport reader sees them."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.domain.cells.kinds.user.device import store
from mobe.identity.interface import TransportCredentialError, write_device_record
from mobe.kernel import (
    PrivateAccessUnsupported,
    inspect_private_file,
    mkdir_private_directory,
    posix_metadata_enforced,
    read_private_file,
    secure_private_directory,
)
from tests.support.windows_suite.private_paths import make_nonprivate

from . import support


@pytest.fixture
def windows_record_writer(monkeypatch):
    if posix_metadata_enforced():
        monkeypatch.setattr(store, "posix_metadata_enforced", lambda: False)


@pytest.mark.usefixtures("windows_record_writer")
@pytest.mark.parametrize("existing_parent", [False, True], ids=["new-parent", "existing-parent"])
def test_device_records_are_private_before_publication(tmp_path, monkeypatch, existing_parent):
    record = support.device_record(uuid4().hex)
    directory = tmp_path / "state" / "tailcat"
    if existing_parent:
        mkdir_private_directory(directory, parents=True)
    expected = {
        directory / "device.json": record.as_record(),
        directory / "device-identity.json": record.as_identity_record(),
    }
    real_open, real_replace = os.open, os.replace
    created = set()
    published = []

    def open_file(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        if flags & os.O_EXCL and Path(path).parent == directory:
            try:
                make_nonprivate(Path(path))
            except BaseException:
                os.close(descriptor)
                raise
            created.add(Path(path))
        return descriptor

    def replace(source, target, *args, **kwargs):
        if Path(target) in expected:
            assert Path(source) in created
            inspect_private_file(Path(source))
            published.append(Path(target))
        return real_replace(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", open_file)
        patch.setattr(os, "replace", replace)
        write_device_record(tmp_path, record)
    assert published == list(expected)
    for path, document in expected.items():
        encoded = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")
        assert read_private_file(path)[0] == encoded
    assert not any(path.exists() for path in created)
    assert support.stage(tmp_path, device_uid=record.device_uid).device_uid == record.device_uid


@pytest.mark.parametrize("filename", ["device.json", "device-identity.json"])
def test_transport_refuses_existing_nonprivate_device_records(tmp_path, filename):
    record = support.device_record(uuid4().hex)
    write_device_record(tmp_path, record)
    target = tmp_path / "state" / "tailcat" / filename
    before = target.read_bytes()
    make_nonprivate(target)

    with pytest.raises(TransportCredentialError) as caught:
        support.stage(tmp_path, device_uid=record.device_uid)
    assert caught.value.code == "TRANSPORT_STORAGE_UNSAFE"
    assert str(caught.value) == "transport credential file ancestry is unsafe"
    assert target.read_bytes() == before
    with pytest.raises(PrivateAccessUnsupported):
        inspect_private_file(target)
    assert not (tmp_path / "state" / "transport").exists()


@pytest.mark.usefixtures("windows_record_writer")
def test_device_record_write_keeps_existing_unsafe_directory_untouched(tmp_path):
    directory = tmp_path / "state" / "tailcat"
    mkdir_private_directory(directory, parents=True)
    make_nonprivate(directory)

    with pytest.raises(PermissionError, match="^device record storage is unsafe$") as caught:
        write_device_record(tmp_path, support.device_record(uuid4().hex))
    assert isinstance(caught.value.__cause__, PrivateAccessUnsupported)
    with pytest.raises(PrivateAccessUnsupported):
        secure_private_directory(directory)
    assert list(directory.iterdir()) == []


def test_device_record_write_preserves_existing_parent_mode(tmp_path):
    directory = tmp_path / "state" / "tailcat"
    mkdir_private_directory(directory, parents=True)
    if posix_metadata_enforced():
        directory.chmod(0o755)
    parent_mode = stat.S_IMODE(directory.stat().st_mode)
    record = support.device_record(uuid4().hex)

    write_device_record(tmp_path, record)

    assert stat.S_IMODE(directory.stat().st_mode) == parent_mode
    assert store.read_device_record(tmp_path) == record
