"""Issue #2361: when the Windows read-only attribute of a checkout file is changed.

``lstat`` is given the attributes Windows reports, so every system runs these
tests.  The attribute follows the owner's write bit, as it does on Windows.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.projection import checkout as module
from tests.support.actor_hosts import module_actor_host_registry

_READ_ONLY = stat.FILE_ATTRIBUTE_READONLY


@pytest.fixture
def extra(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Attributes that ``lstat`` adds for a file name."""

    added: dict[str, int] = {}
    lstat = Path.lstat

    def windows_lstat(path: Path) -> SimpleNamespace:
        info = lstat(path)
        attributes = 0 if info.st_mode & stat.S_IWUSR else _READ_ONLY
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_nlink=info.st_nlink,
            st_ino=info.st_ino,
            st_dev=info.st_dev,
            st_file_attributes=attributes | added.get(path.name, 0),
        )

    monkeypatch.setattr(Path, "lstat", windows_lstat)
    return added


@pytest.fixture
def target(tmp_path: Path, extra: dict[str, int]) -> Iterator[Path]:
    path = tmp_path / "note.txt"
    path.write_text("one")
    path.chmod(0o444)
    yield path
    for left in tmp_path.iterdir():
        os.chmod(left, 0o600)


def _writable(path: Path) -> bool:
    return bool(os.stat(path).st_mode & stat.S_IWUSR)


def test_a_plain_file_is_writable_for_the_operation_only(target: Path) -> None:
    with pytest.raises(OSError, match="refused"):
        with module._read_only_attribute_cleared(target):
            assert _writable(target)
            raise OSError("refused")

    assert not _writable(target)


def test_a_file_with_another_hard_link_is_left_alone(target: Path, tmp_path: Path) -> None:
    os.link(target, tmp_path / "other-name.txt")

    with module._read_only_attribute_cleared(target):
        assert not _writable(target)


def test_a_reparse_point_is_left_alone(target: Path, extra: dict[str, int]) -> None:
    extra[target.name] = stat.FILE_ATTRIBUTE_REPARSE_POINT

    with module._read_only_attribute_cleared(target):
        assert not _writable(target)


def test_another_file_at_the_path_keeps_its_mode(target: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.txt"
    other.write_text("other")

    with pytest.raises(OSError, match="refused"):
        with module._read_only_attribute_cleared(target):
            target.rename(tmp_path / "moved.txt")
            other.rename(target)
            raise OSError("refused")

    assert target.read_text() == "other"
    assert _writable(target)


@pytest.mark.parametrize("gone", [True, False], ids=["file-is-gone", "chmod-is-refused"])
def test_a_failed_restore_does_not_hide_the_first_error(
    target: Path, monkeypatch: pytest.MonkeyPatch, gone: bool
) -> None:
    with monkeypatch.context() as patched, pytest.raises(OSError, match="refused first"):
        with module._read_only_attribute_cleared(target):
            if gone:
                target.unlink()
            else:

                def refuse(*_args: object, **_kwargs: object) -> None:
                    raise PermissionError(13, "restore refused")

                patched.setattr(Path, "chmod", refuse)
            raise OSError("refused first")


def test_a_failed_cleanup_does_not_hide_the_failed_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    facade = LocalOrgFs(
        blobs=None,
        author="user:owner",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    )
    space = facade.create_space("shared").space_id
    facade.write_text(space, "note.txt", "one")
    manager = module.CheckoutManager(facade, None, space, tmp_path / "checkout")

    def refuse(message: str) -> object:
        def refused(*_args: object, **_kwargs: object) -> None:
            raise OSError(message)

        return refused

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", refuse("replacement failed"))
        patched.setattr(os, "unlink", refuse("cleanup failed"))
        with pytest.raises(OSError, match="replacement failed"):
            manager.materialize()

    manager.materialize()
    assert (manager.root / "note.txt").read_text() == "one"
    assert {path.name for path in manager.root.iterdir()} == {"note.txt", module.ORGFS_CHECKOUT_STATUS_FILE}
    manager.disable()
