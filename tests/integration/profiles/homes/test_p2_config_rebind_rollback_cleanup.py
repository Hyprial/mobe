"""Rollback cleanup must be exact: provenance, preserved parents, honest failure.

Reviewer finding B2: rollback removed ``config-revisions`` whenever it was
empty without recording whether this transaction created it, and swallowed
every ``OSError`` -- so a pre-existing directory was deleted and a failing
``rmdir`` was still reported as ``rolled-back``.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.domain.cells.kinds.agent.config_rebind import service, tree
from mobe.kernel import harden_private_path, posix_metadata_enforced, private_metadata_violation
from tests.support.windows_suite.private_paths import make_nonprivate

from .config_rebind_support import (
    close_application,
    new_application,
    private_tree,
    receipt_phases,
)


@pytest.mark.parametrize(
    ("crash_label", "phase", "code"),
    [
        ("receipt-prepared", "prepared", "AGENT_CONFIG_REBIND_RECEIPT_INVALID"),
        ("tree-published", "prepared", "AGENT_CONFIG_REBIND_TARGET_DRIFT"),
        ("publish-recorded", "published", "AGENT_CONFIG_REBIND_TARGET_DRIFT"),
        ("binding-updated", "published", "AGENT_CONFIG_REBIND_TARGET_DRIFT"),
        ("complete-recorded", "complete", "AGENT_CONFIG_REBIND_TARGET_DRIFT"),
    ],
)
def test_rebind_rejects_after_image_privacy_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash_label: str, phase: str, code: str
) -> None:
    root = tmp_path / "daemon"
    source = private_tree(tmp_path / "staging", {"native/pi/AGENTS.md": b"replacement\n"})
    args = {"name": "drift", "source": str(source)}
    first = new_application(root)
    try:
        first.handle("agent.create", {"name": "drift", "preferredHarness": "pi"})
        home = _home(first, "drift")

        def interrupt(label: str) -> None:
            if label == crash_label:
                raise RuntimeError(f"interrupted at {label}")

        monkeypatch.setattr(service, "_crash_point", interrupt)
        with pytest.raises(RuntimeError, match=f"interrupted at {crash_label}"):
            first.handle("agent.config.rebind", args)
        binding = first.agents.require("drift").config
    finally:
        close_application(first)

    transaction = next((home / "state" / "config-rebind").iterdir())
    receipt = _receipt(home, transaction.name)
    assert receipt["schemaVersion"] == 1
    assert receipt["phase"] == phase
    target = home / "config-revisions" / transaction.name
    after_image = transaction / "new" if crash_label == "receipt-prepared" else target
    changed = after_image / "native" / "pi" / "AGENTS.md"
    if posix_metadata_enforced():
        inspect_metadata = tree.private_metadata_violation

        def inspect(path, metadata, *, mode):
            if path == changed:
                return "unsafe-acl"
            return inspect_metadata(path, metadata, mode=mode)

        monkeypatch.setattr(tree, "private_metadata_violation", inspect)
    else:
        make_nonprivate(changed)
        assert private_metadata_violation(changed, changed.lstat(), mode=0o600) == "unsafe-acl"
    assert tree.tree_snapshot(after_image) == receipt["afterTree"]

    def reject_hardening(path, *, mode):
        assert path != changed, "resume must leave the existing DACL intact"
        original_harden(path, mode=mode)

    original_harden = tree.harden_private_path
    monkeypatch.setattr(tree, "harden_private_path", reject_hardening)
    monkeypatch.setattr(service, "_crash_point", lambda _label: None)
    second = new_application(root)
    try:
        with pytest.raises(DaemonRequestError) as refused:
            second.handle("agent.config.rebind", args)
        assert refused.value.code == code
        assert second.agents.require("drift").config == binding
        assert _receipt(home, transaction.name)["phase"] == phase
        assert tree.tree_snapshot(after_image) == receipt["afterTree"]
        if crash_label == "receipt-prepared":
            assert not target.exists()
        if not posix_metadata_enforced():
            assert private_metadata_violation(changed, changed.lstat(), mode=0o600) == "unsafe-acl"
    finally:
        close_application(second)


def test_rebind_syncs_new_directory_entries_before_advancing_receipt(
    application: DaemonApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application
    app.handle("agent.create", {"name": "durable", "preferredHarness": "pi"})
    home = _home(app, "durable")
    receipt_root = home / "state" / "config-rebind"
    source = private_tree(tmp_path / "staging", {"native/pi/AGENTS.md": b"replacement\n"})
    events: list[str | Path] = []
    original_sync = service._fsync_directory

    def sync(path: Path) -> None:
        original_sync(path)
        events.append(path)

    monkeypatch.setattr(service, "_fsync_directory", sync)
    monkeypatch.setattr(service, "_crash_point", events.append)
    result = app.handle("agent.config.rebind", {"name": "durable", "source": str(source)})
    transaction = receipt_root / str(result["receiptId"])
    prepared = events[:events.index("receipt-prepared")]
    assert prepared.index(receipt_root.parent) < prepared.index(transaction)
    assert prepared.index(transaction) < prepared.index(receipt_root)
    published = events[events.index("receipt-prepared"):events.index("tree-published")]
    assert published.index(home / "config-revisions") < published.index(home)
    assert transaction in published
    assert events.index("tree-published") < events.index("binding-updated")


def test_rollback_retries_readonly_retired_copy(
    application: DaemonApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application
    app.handle("agent.create", {"name": "readonly", "preferredHarness": "pi"})
    before = app.agents.require("readonly").config
    home = _home(app, "readonly")
    source = private_tree(tmp_path / "staging", {"native/pi/AGENTS.md": b"replacement\n"})
    original = source / "native" / "pi" / "AGENTS.md"
    if not posix_metadata_enforced():
        original.chmod(stat.S_IREAD)
    original_mode = stat.S_IMODE(original.stat().st_mode)
    result = app.handle("agent.config.rebind", {"name": "readonly", "source": str(source)})
    target = Path(str(result["target"]))
    copied = target / original.relative_to(source)
    assert stat.S_IMODE(copied.stat().st_mode) == original_mode
    receipt_id = str(result["receiptId"])
    transaction = home / "state" / "config-rebind" / receipt_id
    retired = transaction / "retired-target" / original.relative_to(source)
    rollback = {"name": "readonly", "rollbackReceiptId": receipt_id}

    def interrupt_cleanup(path: Path) -> None:
        assert path == transaction / "retired-target"
        raise RuntimeError("interrupted after binding restoration")

    with monkeypatch.context() as patch:
        patch.setattr(service, "remove_tree", interrupt_cleanup)
        with pytest.raises(RuntimeError, match="interrupted after binding restoration"):
            app.handle("agent.config.rebind", rollback)
    assert _receipt(home, receipt_id)["phase"] == "binding-restored"
    assert app.agents.require("readonly").config == before
    assert retired.is_file()
    native_permissions = not posix_metadata_enforced()
    if not native_permissions:
        retired.chmod(stat.S_IREAD)
    readonly_mode = retired.stat().st_mode
    lstat = Path.lstat

    def with_readonly_attribute(path: Path):
        info = lstat(path)
        if path == retired and not info.st_mode & stat.S_IWUSR:
            return SimpleNamespace(
                st_mode=info.st_mode, st_nlink=info.st_nlink, st_uid=info.st_uid,
                st_dev=info.st_dev, st_ino=info.st_ino, st_file_attributes=stat.FILE_ATTRIBUTE_READONLY,
            )
        return info

    unlink = os.unlink
    deny_retry = True
    denied: list[Path] = []

    def delete_copy(path, *, dir_fd=None):
        if Path(path).name == retired.name:
            if retired.stat().st_mode & stat.S_IWUSR:
                if deny_retry:
                    denied.append(Path(path))
                    raise OSError(errno.EIO, "retry failed", str(path))
            elif not native_permissions:
                raise PermissionError(errno.EACCES, "read-only file", str(path))
        if dir_fd is None:
            unlink(path)
        else:
            unlink(path, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        if not native_permissions:
            patch.setattr(Path, "lstat", with_readonly_attribute)
        patch.setattr(os, "unlink", delete_copy)
        with pytest.raises(DaemonRequestError) as refused:
            app.handle("agent.config.rebind", rollback)
        assert refused.value.code == "AGENT_CONFIG_REBIND_CLEANUP_FAILED"
        assert denied == [retired]
        assert retired.stat().st_mode == readonly_mode
        assert _receipt(home, receipt_id)["phase"] == "binding-restored"
        deny_retry = False
        assert app.handle("agent.config.rebind", rollback)["state"] == "rolled-back"
    assert _receipt(home, receipt_id)["phase"] == "rolled-back"
    assert app.handle("agent.config.rebind", rollback)["state"] == "rolled-back"
    assert not (transaction / "retired-target").exists()
    assert not target.exists()
    assert stat.S_IMODE(original.stat().st_mode) == original_mode
    assert original.read_bytes() == b"replacement\n"


def _home(app: DaemonApplication, actor: str) -> Path:
    return Path(app._agent_registry.home_receipt(actor).path)


def _receipt(home: Path, receipt_id: str) -> dict[str, object]:
    return json.loads(
        (home / "state" / "config-rebind" / receipt_id / "receipt.json").read_text(
            encoding="utf-8"
        )
    )


def _rebind_and_roll_back(app: DaemonApplication, tmp_path: Path, name: str) -> None:
    source = private_tree(
        tmp_path / f"{name}-source", {"native/pi/AGENTS.md": b"replacement\n"}
    )
    rebound = app.handle("agent.config.rebind", {"name": name, "source": str(source)})
    rolled = app.handle(
        "agent.config.rebind",
        {"name": name, "rollbackReceiptId": rebound["receiptId"]},
    )
    assert rolled["state"] == "rolled-back"


def test_rollback_preserves_a_pre_existing_empty_revision_parent(
    application: DaemonApplication, tmp_path: Path
) -> None:
    app = application
    app.handle("agent.create", {"name": "preexisting", "preferredHarness": "pi"})
    home = _home(app, "preexisting")
    revisions = home / "config-revisions"
    revisions.mkdir(mode=0o700)
    harden_private_path(revisions, mode=0o700)
    original_mode = revisions.stat().st_mode

    _rebind_and_roll_back(app, tmp_path, "preexisting")

    assert revisions.is_dir()
    assert revisions.stat().st_mode == original_mode
    assert list(revisions.iterdir()) == []


def test_rollback_removes_the_revision_parent_it_created(
    application: DaemonApplication, tmp_path: Path
) -> None:
    app = application
    app.handle("agent.create", {"name": "created", "preferredHarness": "pi"})
    home = _home(app, "created")
    revisions = home / "config-revisions"
    assert not revisions.exists()

    _rebind_and_roll_back(app, tmp_path, "created")

    assert not revisions.exists()


def test_rollback_keeps_an_empty_revision_parent_after_a_restart(
    tmp_path: Path,
) -> None:
    root = tmp_path / "preexisting-restart"
    first = new_application(root)
    try:
        first.handle("agent.create", {"name": "kept-parent", "preferredHarness": "pi"})
        home = _home(first, "kept-parent")
        revisions = home / "config-revisions"
        revisions.mkdir(mode=0o700)
        harden_private_path(revisions, mode=0o700)
        original_mode = revisions.stat().st_mode
        source = private_tree(
            tmp_path / "kept-parent-source", {"native/pi/AGENTS.md": b"replacement\n"}
        )
        rebound = first.handle(
            "agent.config.rebind", {"name": "kept-parent", "source": str(source)}
        )
    finally:
        close_application(first)

    second = new_application(root)
    try:
        rolled = second.handle(
            "agent.config.rebind",
            {"name": "kept-parent", "rollbackReceiptId": rebound["receiptId"]},
        )
        assert rolled["state"] == "rolled-back"
        assert revisions.is_dir()
        assert revisions.stat().st_mode == original_mode
    finally:
        close_application(second)


def test_rollback_propagates_a_failed_revision_parent_cleanup(
    application: DaemonApplication, tmp_path: Path
) -> None:
    app = application
    app.handle("agent.create", {"name": "denied", "preferredHarness": "pi"})
    before = app.agents.require("denied").config
    source = private_tree(
        tmp_path / "denied-source", {"native/pi/AGENTS.md": b"replacement\n"}
    )
    rebound = app.handle("agent.config.rebind", {"name": "denied", "source": str(source)})
    home = _home(app, "denied")
    revisions = home / "config-revisions"
    assert revisions.is_dir()
    real_rmdir = Path.rmdir
    denied: list[Path] = []

    def refusing_rmdir(self: Path) -> None:
        if self == revisions:
            denied.append(self)
            raise PermissionError(errno.EACCES, "permission denied", str(self))
        real_rmdir(self)

    rollback = {"name": "denied", "rollbackReceiptId": rebound["receiptId"]}
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(Path, "rmdir", refusing_rmdir)
        with pytest.raises(DaemonRequestError) as refused:
            app.handle("agent.config.rebind", rollback)

    assert denied == [revisions]
    assert refused.value.code == "AGENT_CONFIG_REBIND_CLEANUP_FAILED"
    assert revisions.is_dir()
    phases = receipt_phases(app, "denied")
    assert phases[str(rebound["receiptId"])] == "binding-restored"
    assert app.agents.require("denied").config == before
    assert not Path(str(rebound["target"])).exists()

    resumed = app.handle("agent.config.rebind", rollback)
    assert resumed["state"] == "rolled-back"
    assert not revisions.exists()
    assert receipt_phases(app, "denied")[str(rebound["receiptId"])] == "rolled-back"


def test_failed_cleanup_survives_a_restart_and_resumes(
    tmp_path: Path,
) -> None:
    root = tmp_path / "denied-restart"
    source = private_tree(
        tmp_path / "denied-restart-source", {"native/pi/AGENTS.md": b"replacement\n"}
    )
    first = new_application(root)
    try:
        first.handle("agent.create", {"name": "resumed", "preferredHarness": "pi"})
        before = first.agents.require("resumed").config
        rebound = first.handle(
            "agent.config.rebind", {"name": "resumed", "source": str(source)}
        )
        home = _home(first, "resumed")
        revisions = home / "config-revisions"
        real_rmdir = Path.rmdir

        def refusing_rmdir(self: Path) -> None:
            if self == revisions:
                raise PermissionError(errno.EACCES, "permission denied", str(self))
            real_rmdir(self)

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(Path, "rmdir", refusing_rmdir)
            with pytest.raises(DaemonRequestError) as refused:
                first.handle(
                    "agent.config.rebind",
                    {"name": "resumed", "rollbackReceiptId": rebound["receiptId"]},
                )
        assert refused.value.code == "AGENT_CONFIG_REBIND_CLEANUP_FAILED"
        assert _receipt(home, str(rebound["receiptId"]))["phase"] == "binding-restored"
    finally:
        close_application(first)

    second = new_application(root)
    try:
        resumed = second.handle(
            "agent.config.rebind",
            {"name": "resumed", "rollbackReceiptId": rebound["receiptId"]},
        )
        assert resumed["state"] == "rolled-back"
        assert second.agents.require("resumed").config == before
        assert not revisions.exists()
    finally:
        close_application(second)


def test_rollback_ignores_a_non_empty_revision_parent(
    application: DaemonApplication, tmp_path: Path
) -> None:
    app = application
    app.handle("agent.create", {"name": "shared-parent", "preferredHarness": "pi"})
    source = private_tree(
        tmp_path / "shared-source", {"native/pi/AGENTS.md": b"replacement\n"}
    )
    rebound = app.handle(
        "agent.config.rebind", {"name": "shared-parent", "source": str(source)}
    )
    home = _home(app, "shared-parent")
    revisions = home / "config-revisions"
    assert _receipt(home, str(rebound["receiptId"]))["revisionParentCreated"] is True
    # A revision directory this transaction did not create (a stale crash
    # survivor) keeps the parent non-empty; cleanup must not fail on it.
    stranger = revisions / "0123456789abcdef0123456789abcdef"
    stranger.mkdir(mode=0o700)
    stranger.chmod(0o700)

    rolled = app.handle(
        "agent.config.rebind",
        {"name": "shared-parent", "rollbackReceiptId": rebound["receiptId"]},
    )

    assert rolled["state"] == "rolled-back"
    assert revisions.is_dir()
    assert sorted(path.name for path in revisions.iterdir()) == [stranger.name]


def _interrupt_after_parent_creation(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """The review's repro: lose the process right after the parent is created."""

    import mobe.core.domain.cells.kinds.agent.config_rebind.service as rebind_service

    original = rebind_service._validate_revision_parent
    state = {"interrupted": False}

    def interrupt(parent: Path, *, create: bool) -> bool:
        created = original(parent, create=create)
        if created and not state["interrupted"]:
            state["interrupted"] = True
            raise RuntimeError("simulated loss after the revision parent was created")
        return created

    monkeypatch.setattr(rebind_service, "_validate_revision_parent", interrupt)
    return state


def test_interrupted_revision_parent_creation_keeps_its_ownership(
    application: DaemonApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = application
    app.handle("agent.create", {"name": "claimed", "preferredHarness": "pi"})
    home = _home(app, "claimed")
    revisions = home / "config-revisions"
    source = private_tree(
        tmp_path / "claimed-source", {"native/pi/AGENTS.md": b"replacement\n"}
    )
    state = _interrupt_after_parent_creation(monkeypatch)

    with pytest.raises(
        RuntimeError, match="simulated loss after the revision parent was created"
    ):
        app.handle("agent.config.rebind", {"name": "claimed", "source": str(source)})
    assert state["interrupted"] is True
    assert revisions.is_dir()
    transaction = next((home / "state" / "config-rebind").iterdir())
    recorded = json.loads((transaction / "receipt.json").read_text()).get(
        "revisionParentCreated"
    )

    rolled = app.handle(
        "agent.config.rebind",
        {"name": "claimed", "rollbackReceiptId": transaction.name},
    )
    assert rolled["state"] == "rolled-back"
    assert not revisions.exists()
    assert recorded is True


def test_interrupted_revision_parent_creation_keeps_its_ownership_across_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "claimed-restart"
    source = private_tree(
        tmp_path / "claimed-restart-source",
        {"native/pi/AGENTS.md": b"replacement\n"},
    )
    first = new_application(root)
    try:
        first.handle("agent.create", {"name": "claimed", "preferredHarness": "pi"})
        home = _home(first, "claimed")
        revisions = home / "config-revisions"
        state = _interrupt_after_parent_creation(monkeypatch)
        with pytest.raises(
            RuntimeError, match="simulated loss after the revision parent was created"
        ):
            first.handle(
                "agent.config.rebind", {"name": "claimed", "source": str(source)}
            )
        assert state["interrupted"] is True
        assert revisions.is_dir()
        transaction = next((home / "state" / "config-rebind").iterdir())
        receipt_id = transaction.name
    finally:
        close_application(first)

    second = new_application(root)
    try:
        rolled = second.handle(
            "agent.config.rebind",
            {"name": "claimed", "rollbackReceiptId": receipt_id},
        )
        assert rolled["state"] == "rolled-back"
        assert not revisions.exists()
    finally:
        close_application(second)
