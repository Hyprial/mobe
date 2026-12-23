"""Issue #2368: a file another program has open must not stop the whole checkout update.

Windows refuses to replace or delete such a file; Linux and macOS allow both.
The first tests raise the Windows error for chosen names, so every system runs
them.  The last ones hold real open files and expect what the system really does.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout import (
    ORGFS_CHECKOUT_STATUS_FILE,
    CheckoutManager,
    make_checkout_writable,
)
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from tests.support.actor_hosts import module_actor_host_registry


class _Checkout:
    def __init__(self, root: Path) -> None:
        self.facade = LocalOrgFs(
            blobs=None,
            author="user:owner",
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        )
        self.space = self.facade.create_space("shared").space_id
        self.logged: list[str] = []
        self.manager = CheckoutManager(
            self.facade, None, self.space, root, on_deferred=lambda path, _error: self.logged.append(path)
        )
        self.root = self.manager.root

    def write(self, path: str, text: str) -> None:
        self.facade.write_text(self.space, path, text)

    def texts(self) -> dict[str, str]:
        return _texts(self.root)

    def listed(self) -> dict[str, str]:
        return _listed(self.root)


def _texts(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text()
        for path in root.rglob("*")
        if path.is_file() and path.name != ORGFS_CHECKOUT_STATUS_FILE
    }


def _listed(root: Path) -> dict[str, str]:
    value = json.loads((root / ORGFS_CHECKOUT_STATUS_FILE).read_text())
    listed = {item["path"]: item["reason"] for item in value["unmaterialized"]}
    assert len(listed) == len(value["unmaterialized"])
    return listed


@pytest.fixture
def checkout(tmp_path: Path) -> Iterator[_Checkout]:
    made = _Checkout(tmp_path / "checkout")
    yield made
    make_checkout_writable(made.root)


@pytest.fixture
def busy(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Names of files that answer every replacement and removal as Windows does."""

    names: set[str] = set()

    def guard(real: Callable[..., None], code: int, position: int) -> Callable[..., None]:
        def refused(*args: object, **kwargs: object) -> None:
            if os.path.basename(os.fspath(args[position])) in names:
                error = PermissionError(13, "refused")
                error.winerror = code
                raise error
            real(*args, **kwargs)

        return refused

    monkeypatch.setattr(os, "replace", guard(os.replace, 5, 1))
    monkeypatch.setattr(os, "unlink", guard(os.unlink, 32, 0))
    return names


def test_other_files_are_updated_and_the_busy_one_follows_later(checkout: _Checkout, busy: set[str]) -> None:
    for name in ("a.txt", "busy.txt", "gone.txt", "z.txt"):
        checkout.write(name, "one")
    checkout.manager.materialize()
    for name in ("a.txt", "busy.txt", "z.txt"):
        checkout.write(name, "two")
    checkout.write("new.txt", "two")
    checkout.facade.remove(checkout.space, "gone.txt")
    busy.add("busy.txt")

    checkout.manager.reconcile()
    checkout.manager.reconcile()
    checkout.manager.retry_deferred()

    assert checkout.texts() == {"a.txt": "two", "busy.txt": "one", "new.txt": "two", "z.txt": "two"}
    assert checkout.listed() == {"busy.txt": "update-deferred"}
    assert checkout.logged == ["busy.txt"]
    assert not (checkout.root / "busy.txt").stat().st_mode & stat.S_IWUSR

    busy.clear()
    checkout.manager.retry_deferred()

    assert checkout.texts()["busy.txt"] == "two"
    assert checkout.listed() == {}
    assert not checkout.manager.has_deferred


def test_a_retry_leaves_every_other_file_alone(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("a.txt", "one")
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    checkout.manager.reconcile()
    before = (checkout.root / "a.txt").stat()

    busy.clear()
    checkout.manager.retry_deferred()

    after = (checkout.root / "a.txt").stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert checkout.texts()["busy.txt"] == "two"


def test_an_open_file_that_is_already_current_is_not_listed(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    busy.add("busy.txt")

    checkout.manager.reconcile()

    assert checkout.listed() == {}
    assert not checkout.manager.has_deferred


def test_a_removed_directory_keeps_only_its_busy_file_until_it_is_released(
    checkout: _Checkout, busy: set[str]
) -> None:
    checkout.facade.mkdir(checkout.space, "docs")
    checkout.write("docs/busy.txt", "one")
    checkout.write("docs/other.txt", "one")
    checkout.write("a.txt", "one")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "docs")
    checkout.write("a.txt", "two")
    busy.add("busy.txt")

    checkout.manager.reconcile()

    assert checkout.texts() == {"a.txt": "two", "docs/busy.txt": "one"}
    assert checkout.listed()["docs/busy.txt"] == "removal-deferred"

    busy.clear()
    checkout.manager.retry_deferred()

    assert checkout.texts() == {"a.txt": "two"}
    assert not (checkout.root / "docs").exists()
    assert checkout.listed() == {}


def test_a_directory_waits_for_the_busy_file_that_has_its_name(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("name", "file")
    checkout.write("a.txt", "one")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "name")
    checkout.facade.mkdir(checkout.space, "name")
    checkout.write("name/inner.txt", "inner")
    checkout.write("a.txt", "two")
    busy.add("name")

    checkout.manager.reconcile()

    assert checkout.texts() == {"a.txt": "two", "name": "file"}
    assert checkout.listed() == {"name": "update-deferred", "name/inner.txt": "update-deferred"}

    busy.clear()
    checkout.manager.retry_deferred()

    assert checkout.texts() == {"a.txt": "two", "name/inner.txt": "inner"}
    assert checkout.listed() == {}


def test_a_deferred_file_below_a_busy_file_can_be_removed_again(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("name", "file")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "name")
    checkout.facade.mkdir(checkout.space, "name")
    checkout.write("name/inner.txt", "inner")
    busy.add("name")
    checkout.manager.reconcile()
    checkout.facade.remove(checkout.space, "name/inner.txt")

    checkout.manager.retry_deferred()

    assert checkout.texts() == {"name": "file"}
    assert checkout.listed() == {"name": "update-deferred"}

    busy.clear()
    checkout.manager.retry_deferred()

    assert (checkout.root / "name").is_dir()
    assert checkout.texts() == {}
    assert checkout.listed() == {}


def test_a_file_waits_for_the_directory_that_keeps_a_busy_file(checkout: _Checkout, busy: set[str]) -> None:
    checkout.facade.mkdir(checkout.space, "name")
    checkout.write("name/inner.txt", "inner")
    checkout.write("a.txt", "one")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "name")
    checkout.write("name", "file")
    checkout.write("a.txt", "two")
    busy.add("inner.txt")

    checkout.manager.reconcile()

    assert checkout.texts() == {"a.txt": "two", "name/inner.txt": "inner"}
    assert checkout.listed() == {"name": "update-deferred", "name/inner.txt": "removal-deferred"}

    busy.clear()
    checkout.manager.retry_deferred()

    assert checkout.texts() == {"a.txt": "two", "name": "file"}
    assert checkout.listed() == {}


def test_the_status_after_a_retry_names_the_current_document(checkout: _Checkout, busy: set[str]) -> None:
    def entries() -> list[tuple[str, str, str]]:
        value = json.loads((checkout.root / ORGFS_CHECKOUT_STATUS_FILE).read_text())
        return [(item["nodeId"], item["path"], item["reason"]) for item in value["unmaterialized"]]

    def node_id() -> str:
        return str(checkout.facade.stat(checkout.space, "busy.txt").node_id)

    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    checkout.manager.reconcile()
    first = node_id()
    assert entries() == [(first, "busy.txt", "update-deferred")]

    checkout.facade.remove(checkout.space, "busy.txt")
    checkout.manager.retry_deferred()
    assert entries() == [("", "busy.txt", "removal-deferred")]

    checkout.write("busy.txt", "three")
    checkout.manager.retry_deferred()
    assert node_id() != first
    assert entries() == [(node_id(), "busy.txt", "update-deferred")]


def test_a_file_that_is_busy_again_is_logged_again(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    for count, text in enumerate(("two", "three"), start=1):
        checkout.write("busy.txt", text)
        busy.add("busy.txt")
        checkout.manager.reconcile()
        checkout.manager.retry_deferred()
        assert checkout.logged == ["busy.txt"] * count
        busy.clear()
        checkout.manager.retry_deferred()
        assert checkout.listed() == {}


def test_a_current_file_that_stays_writable_is_listed_and_logged_once(
    checkout: _Checkout, busy: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    make_checkout_writable(checkout.root)
    busy.add("busy.txt")
    chmod = Path.chmod

    def refuse(path: Path, mode: int, **kwargs: object) -> None:
        if path.name == "busy.txt":
            error = PermissionError(13, "refused")
            error.winerror = 5
            raise error
        chmod(path, mode, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "chmod", refuse)
        for update in (checkout.manager.reconcile, checkout.manager.retry_deferred, checkout.manager.retry_deferred):
            update()
            assert checkout.listed() == {"busy.txt": "update-deferred"}
        assert checkout.logged == ["busy.txt"]

    checkout.manager.retry_deferred()

    assert checkout.listed() == {}
    assert not checkout.manager.has_deferred
    assert not (checkout.root / "busy.txt").stat().st_mode & stat.S_IWUSR


def test_a_file_takes_the_place_of_a_directory(checkout: _Checkout) -> None:
    checkout.facade.mkdir(checkout.space, "name")
    checkout.write("name/inner.txt", "inner")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "name")
    checkout.write("name", "file")

    checkout.manager.reconcile()

    assert checkout.texts() == {"name": "file"}


def test_a_busy_status_file_does_not_stop_the_update(checkout: _Checkout, busy: set[str]) -> None:
    checkout.write("a.txt", "one")
    checkout.manager.materialize()
    status = checkout.root / ORGFS_CHECKOUT_STATUS_FILE
    before = status.read_text()
    checkout.write("a.txt", "two")
    busy.add(ORGFS_CHECKOUT_STATUS_FILE)

    checkout.manager.reconcile()

    assert checkout.texts() == {"a.txt": "two"}
    assert status.read_text() == before
    assert checkout.manager.has_deferred

    busy.clear()
    checkout.manager.retry_deferred()

    assert status.read_text() != before
    assert not checkout.manager.has_deferred


def test_other_refusals_still_fail_the_update(checkout: _Checkout, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout.write("a.txt", "one")

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "refused")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        checkout.manager.materialize()


def test_a_retry_leaves_a_file_with_an_outside_name_alone(
    checkout: _Checkout, busy: set[str], tmp_path: Path
) -> None:
    checkout.write("a.txt", "one")
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    checkout.manager.reconcile()
    outside = tmp_path / "outside.txt"
    os.link(checkout.root / "a.txt", outside)
    outside.chmod(0o644)
    busy.clear()

    checkout.manager.retry_deferred()

    assert outside.stat().st_mode & stat.S_IWUSR


def test_only_a_background_update_that_stays_failed_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []
    runtime = OrgFsRuntime(
        tmp_path / "runtime",
        node_id="node-a",
        author="user:a",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
        logger=lambda _level, event, **fields: logged.append(f"{event}: {fields.get('detail')}"),
    )
    root: Path | None = None
    try:
        space = runtime.facade.create_space("shared").space_id
        root = Path(str(runtime.checkout(space, True)["path"]))
        owner = runtime._checkouts[space]
        passes: list[str] = []
        real = owner.manager.reconcile

        def broken() -> None:
            passes.append("failed")
            raise OSError(28, "no space")

        def fine() -> None:
            real()
            passes.append("updated")

        def update(reconcile: Callable[[], None]) -> None:
            patched.setattr(owner.manager, "reconcile", reconcile)
            seen = len(passes)
            owner.request_reconcile()
            assert _eventually(lambda: len(passes) > seen and owner._active is None and not owner._dirty)

        def failures() -> list[str]:
            return [line for line in logged if line.startswith("orgfs.checkout.update-failed")]

        with monkeypatch.context() as patched:
            update(broken)
            update(fine)
            owner.request_retry()
            assert failures() == []

            for _ in range(2):
                update(broken)
                owner.request_retry()
            assert len(failures()) == 1
            assert "no space" in failures()[0]

            update(fine)
            owner.request_retry()
            update(broken)
            owner.request_retry()
            assert len(failures()) == 2
    finally:
        runtime.close()
        if root is not None:
            make_checkout_writable(root)


def test_a_path_that_became_a_link_is_no_longer_deferred(
    checkout: _Checkout, busy: set[str], tmp_path: Path
) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    checkout.manager.reconcile()
    busy.clear()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    make_checkout_writable(checkout.root)
    (checkout.root / "busy.txt").unlink()
    (checkout.root / "busy.txt").symlink_to(outside)

    checkout.manager.retry_deferred()

    assert checkout.listed() == {"busy.txt": "unsafe-path"}
    assert not checkout.manager.has_deferred
    assert outside.read_text() == "outside"


def test_a_leftover_temporary_file_is_removed_by_the_retry(
    checkout: _Checkout, busy: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    unlink = os.unlink
    held = [True]

    def refuse_temporary(name: str, *args: object, **kwargs: object) -> None:
        if held[0] and os.path.basename(name).startswith(".busy.txt."):
            error = PermissionError(13, "refused")
            error.winerror = 32
            raise error
        unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse_temporary)
    checkout.manager.reconcile()
    assert len(checkout.texts()) == 2

    held[0] = False
    busy.clear()
    checkout.manager.retry_deferred()

    assert checkout.texts() == {"busy.txt": "two"}
    assert checkout.listed() == {}


def test_a_refused_permission_change_does_not_stop_the_update(
    checkout: _Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout.facade.mkdir(checkout.space, "docs")
    checkout.write("docs/busy.txt", "one")
    checkout.write("a.txt", "one")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "docs")
    checkout.write("a.txt", "two")
    chmod = Path.chmod
    refused = [True]

    def refuse(path: Path, mode: int, **kwargs: object) -> None:
        if refused[0] and path.name == "busy.txt":
            error = PermissionError(13, "refused")
            error.winerror = 5
            raise error
        chmod(path, mode, **kwargs)

    monkeypatch.setattr(Path, "chmod", refuse)
    checkout.manager.reconcile()
    assert checkout.texts() == {"a.txt": "two", "docs/busy.txt": "one"}

    refused[0] = False
    checkout.manager.retry_deferred()
    assert checkout.texts() == {"a.txt": "two"}
    assert checkout.listed() == {}


def test_a_status_that_could_not_be_written_is_written_by_the_retry(
    checkout: _Checkout, busy: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout.write("busy.txt", "one")
    checkout.manager.materialize()
    checkout.write("busy.txt", "two")
    busy.add("busy.txt")
    checkout.manager.reconcile()
    busy.clear()
    replace = os.replace

    def full(source: object, target: object) -> None:
        if os.path.basename(os.fspath(target)) == ORGFS_CHECKOUT_STATUS_FILE:
            raise OSError(28, "no space")
        replace(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", full)
        with pytest.raises(OSError, match="no space"):
            checkout.manager.retry_deferred()
    assert checkout.listed() == {"busy.txt": "update-deferred"}

    checkout.manager.retry_deferred()

    assert checkout.listed() == {}


def test_only_a_directory_that_is_not_empty_is_excused(checkout: _Checkout, busy: set[str], monkeypatch) -> None:
    checkout.facade.mkdir(checkout.space, "docs")
    checkout.write("docs/busy.txt", "one")
    checkout.manager.materialize()
    checkout.facade.remove(checkout.space, "docs")
    busy.add("busy.txt")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(5, "input/output error")

    monkeypatch.setattr(os, "rmdir", broken)
    with pytest.raises(OSError, match="input/output error"):
        checkout.manager.reconcile()


_HOLD = "import sys; held = open(sys.argv[1], 'rb'); print('held', flush=True); sys.stdin.read()"


def _refuses_while_open(directory: Path) -> bool:
    target, source = directory / "target", directory / "source"
    target.write_text("one")
    source.write_text("two")
    with target.open("rb"):
        try:
            os.replace(source, target)
        except PermissionError:
            return True
    return False


def _eventually(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        with suppress(FileNotFoundError, PermissionError):
            if condition():
                return True
        time.sleep(0.05)
    return False


def _settled(passes: list[str]) -> None:
    """Wait until the late change notices have caused no pass for one second."""

    seen, quiet_since = len(passes), time.monotonic()
    deadline = quiet_since + 20
    while time.monotonic() - quiet_since < 1.0:
        assert time.monotonic() < deadline
        if len(passes) != seen:
            seen, quiet_since = len(passes), time.monotonic()
        time.sleep(0.05)


@pytest.mark.parametrize("real_file", [True, False], ids=["open-in-a-process", "simulated"])
def test_maintenance_finishes_a_file_another_program_had_open(
    tmp_path: Path, busy: set[str], real_file: bool
) -> None:
    refuses = _refuses_while_open(tmp_path) if real_file else True
    passes: list[str] = []
    logged: list[tuple[str, object]] = []
    runtime = OrgFsRuntime(
        tmp_path / "runtime",
        node_id="node-a",
        author="user:a",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
        logger=lambda _level, event, **fields: logged.append((event, fields.get("path"))),
    )
    root: Path | None = None
    holder: subprocess.Popen[bytes] | None = None
    try:
        space = runtime.facade.create_space("shared").space_id
        for name in ("a.txt", "busy.txt", "gone.txt"):
            runtime.facade.write_text(space, name, "one")
        root = Path(str(runtime.checkout(space, True)["path"]))
        manager = runtime._checkouts[space].manager
        for name in ("materialize", "retry_deferred"):
            real = getattr(manager, name)
            setattr(manager, name, lambda real=real, name=name: (passes.append(name), real())[1])
        if real_file:
            holder = subprocess.Popen(
                [sys.executable, "-c", _HOLD, str(root / "busy.txt")], stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
            assert holder.stdout is not None and holder.stdout.readline().strip() == b"held"
        else:
            busy.add("busy.txt")
        runtime.facade.write_text(space, "busy.txt", "two")
        runtime.facade.write_text(space, "a.txt", "two")
        runtime.facade.write_text(space, "new.txt", "two")
        runtime.facade.remove(space, "gone.txt")
        runtime._checkouts[space].reconcile()
        _settled(passes)

        assert _texts(root) == {"a.txt": "two", "busy.txt": "one" if refuses else "two", "new.txt": "two"}
        assert _listed(root) == ({"busy.txt": "update-deferred"} if refuses else {})
        expected_log = [("orgfs.checkout.update-deferred", "busy.txt")] if refuses else []
        assert [entry for entry in logged if entry[0].startswith("orgfs.checkout.")] == expected_log

        if holder is not None:
            holder.communicate(timeout=20)
        busy.clear()
        passes.clear()
        runtime.anti_entropy_tick(0.0)
        assert _texts(root)["busy.txt"] == ("one" if refuses else "two")
        assert passes == []
        runtime.anti_entropy_tick(10_000.0)

        assert _eventually(lambda: _texts(root)["busy.txt"] == "two" and _listed(root) == {})
        assert passes == (["retry_deferred"] if refuses else [])
    finally:
        if holder is not None and holder.poll() is None:
            holder.kill()
            holder.wait(timeout=20)
        runtime.close()
        if root is not None:
            make_checkout_writable(root)
