"""Test-owned roots need inheritable access before ordinary fixture writes."""

import os

from mobe.kernel import private_metadata_violation
import tests.conftest as root


def test_pytest_root_is_hardened_even_if_already_admissible(tmp_path, monkeypatch):
    allocated = tmp_path / "new-root"
    allocated.mkdir(mode=0o700)
    secured = []

    def record(path, *, mode):
        secured.append((path, mode))

    monkeypatch.setattr(root, "harden_private_path", record, raising=False)
    assert root.tmp_path.__wrapped__(allocated) == allocated
    assert secured == [(allocated.resolve(), 0o700)]


def test_files_inherit_account_access_from_the_fixture_root(tmp_path):
    file = tmp_path / "fixture"
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    assert private_metadata_violation(file, file.lstat(), mode=0o600) is None
