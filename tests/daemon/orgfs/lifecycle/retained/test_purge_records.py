"""Only the ordinary deletion record of an unfinished leave waits for the leave replay.

Tests named ``test_control_*`` also pass without the change.
"""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.space_purge import _SpacePurgeIntent
from tests.daemon.orgfs.lifecycle.retained.support import OTHERS, SHARED, UNREADABLE
from tests.daemon.orgfs.runtime_state.support import snapshot


def _refused_record(state, target=None):
    return _SpacePurgeIntent(state, refused_reason="owner-metadata-missing", retirement=target)


def test_control_repeated_leave_does_not_handle_the_record_of_a_refused_space(departure, monkeypatch):
    departure.interrupt(monkeypatch, "before-record")
    departure.add_other("refused")
    departure.member.runtime._save_space_purge_intent(departure.acl, _refused_record("prepared"))
    before, lines = snapshot(departure.path(departure.acl)), departure.listen()
    with pytest.raises(OrgFsError) as error:
        departure.leave()
    assert error.value.code == "space-purge-refused"
    assert lines.seen == []
    assert not departure.record_path.exists()
    assert snapshot(departure.path(departure.acl)) == before
    assert not departure.completed()


@pytest.mark.parametrize("kind", [None, *OTHERS])
@pytest.mark.parametrize("state", ["prepared", "detached"])
def test_control_purge_replay_checks_a_refused_record_that_was_not_renamed(departure, monkeypatch, state, kind):
    """The leftover passes every other check, so only the other directory can protect it."""
    departure.interrupt(monkeypatch, "before-record")
    if kind is not None:
        departure.add_other(kind)
    runtime, leftover = departure.member.runtime, departure.path(departure.acl)
    departure.member.close()
    for file in (leftover / "meta.state", leftover / "meta.delta", *(leftover / "docs").iterdir()):
        file.unlink(missing_ok=True)
    target = None if state == "prepared" else (runtime._purge_target(leftover), None)
    runtime._save_space_purge_intent(departure.acl, _refused_record(state, target))
    before = snapshot(leftover)
    with departure.daemon(monkeypatch) as (_runtime, lines):
        if kind is None:
            assert (lines.failed_purges, lines.seen) == ([], [])
        else:
            reason = "org-not-deleted" if OTHERS[kind] == SHARED else UNREADABLE
            assert lines.failed_purges == [(departure.acl, reason)]
            assert lines.seen == [("error", "resume-failed", None, None)]
    assert not departure.record_path.exists()
    assert departure.completed() is (kind is None)
    if kind is None:
        assert not leftover.exists()
    else:
        assert snapshot(leftover) == before


def test_control_record_beside_a_completed_receipt_is_finished(departure, monkeypatch):
    departure.receipt_path.parent.mkdir(parents=True)
    departure.receipt_path.write_text(json.dumps({**departure.receipt(), "complete": True}))
    departure.member.runtime._write_space_purge_intent(departure.acl, "prepared")
    departure.member.close()
    with departure.daemon(monkeypatch):
        assert not departure.record_path.exists()
        assert not departure.path(departure.acl).exists()


def test_control_record_of_an_unrelated_space_is_finished(departure, monkeypatch):
    unrelated = departure.member.fs.create_space("unrelated").space_id
    departure.interrupt(monkeypatch, "before-record")
    departure.member.runtime._write_space_purge_intent(unrelated, "prepared")
    departure.member.close()
    with departure.daemon(monkeypatch):
        assert not departure.record_path.with_name(f"{unrelated}.json").exists()
        assert not departure.path(unrelated).exists()


def test_control_record_without_any_receipt_is_finished(departure, monkeypatch):
    departure.member.runtime._write_space_purge_intent(departure.acl, "prepared")
    departure.member.close()
    assert not departure.receipt_path.parent.exists()
    with departure.daemon(monkeypatch) as (_runtime, lines):
        assert (lines.failed_purges, lines.seen) == ([], [])
        assert not departure.record_path.exists()
        assert not departure.path(departure.acl).exists()


@pytest.mark.parametrize(
    "content", [b"{", b"[]", b"{}", b"[" * 100_000, None], ids=["cut", "list", "empty", "nested", "directory"],
)
def test_control_unreadable_receipt_does_not_stop_a_deletion(departure, monkeypatch, content):
    unrelated = departure.member.fs.create_space("unrelated").space_id
    damaged = departure.receipt_path.with_name(f"{uuid4()}.json")
    damaged.parent.mkdir(parents=True)
    if content is None:
        damaged.mkdir()
    else:
        damaged.write_bytes(content)
    departure.member.runtime._write_space_purge_intent(unrelated, "prepared")
    departure.member.close()
    with departure.daemon(monkeypatch):
        assert not departure.record_path.with_name(f"{unrelated}.json").exists()
        assert not departure.path(unrelated).exists()


@pytest.mark.parametrize("damage", [
    "acl-only", "file-name", "directory-is-acl", "local-owner", "other-owner", "other-name", "org-missing", "org-number",
    "directory-number", "owner-number",
])
def test_control_receipt_that_the_leave_replay_refuses_does_not_stop_a_deletion(departure, monkeypatch, damage):
    """The directory is still there, except for ``local-owner``, where only the owner can refuse the receipt."""
    acl, valid = departure.acl, departure.receipt()
    if damage == "local-owner":
        departure.interrupt(monkeypatch, "before-record")
    receipt = {
        "acl-only": {"acl": acl},
        "file-name": valid,
        "directory-is-acl": {**valid, "directory": acl},
        "local-owner": {**valid, "owner": departure.member.author},
        "other-owner": {**valid, "owner": "user:other"},
        "other-name": {**valid, "org": "group-other"},
        "org-missing": {key: value for key, value in valid.items() if key != "org"},
        "org-number": {**valid, "org": 5},
        "directory-number": {**valid, "directory": 5},
        "owner-number": {**valid, "owner": 5},
    }[damage]
    name = {"file-name": str(uuid4()), "directory-is-acl": acl, "directory-number": "5"}.get(damage, departure.directory)
    departure.receipt_path.parent.mkdir(parents=True, exist_ok=True)
    departure.receipt_path.with_name(f"{name}.json").write_text(json.dumps(receipt))
    departure.member.runtime._write_space_purge_intent(acl, "prepared")
    departure.member.close()
    with departure.daemon(monkeypatch) as (_runtime, lines):
        assert lines.failed_purges == []
        assert lines.seen == [("error", "resume-failed", None, None)]
        assert not departure.record_path.exists()
        assert not departure.path(acl).exists()


@pytest.mark.parametrize("damage", ["org-missing", "org-number"])
def test_record_waits_for_a_receipt_whose_name_is_no_longer_needed(departure, monkeypatch, damage):
    """The directory is gone, so the leave replay does not read ``org`` and finishes the leave."""
    departure.interrupt(monkeypatch, "prepared")
    departure.add_other("loaded")
    receipt = departure.receipt()
    del receipt["org"]
    if damage == "org-number":
        receipt["org"] = 5
    departure.receipt_path.write_text(json.dumps(receipt))
    departure.member.close()
    departure.assert_kept_over_starts(monkeypatch, [("warn", "acl-retained", departure.acl, SHARED)])


@pytest.mark.parametrize("failing", ["list", "read"])
def test_record_waits_while_the_receipts_cannot_be_read(departure, monkeypatch, failing):
    departure.interrupt(monkeypatch, "prepared")
    departure.add_other("loaded")
    departure.member.close()
    before, record = snapshot(departure.path(departure.acl)), departure.record_path.read_bytes()
    blocked = departure.receipt_path.parent if failing == "list" else departure.receipt_path

    def guarded(original):
        def call(path=".", *args, **kwargs):
            if isinstance(path, (str, Path)) and Path(path) == blocked:
                raise PermissionError("injected read error")
            return original(path, *args, **kwargs)
        return call

    with monkeypatch.context() as patch:
        for owner, name in ((os, "listdir"), (os, "scandir"), (Path, "read_text")):
            patch.setattr(owner, name, guarded(getattr(owner, name)))
        with departure.daemon(monkeypatch) as (_runtime, lines):
            assert lines.failed_purges == [(departure.acl, None)]
            assert lines.seen == ([] if failing == "list" else [("error", "resume-failed", None, None)])
    assert snapshot(departure.path(departure.acl)) == before
    assert departure.record_path.read_bytes() == record
    assert not departure.completed()
    departure.assert_kept_over_starts(monkeypatch, [("warn", "acl-retained", departure.acl, SHARED)])


def test_missing_record_is_passed_on(departure):
    assert departure.member.runtime._defer_departure_acl(departure.acl, None) is None
