"""CRDT map content is one file, with independent block updates."""

import json

import pytest
from pycrdt import Map

from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.model import _ContentDocument
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import StagedDoc


def wire(**blocks):
    return json.dumps(blocks, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def test_concurrent_edits_to_different_blocks_merge_and_reopen():
    initial = _ContentDocument(client_id=1)
    initial.set(wire(a="甲", b="乙"), blocks=True)
    left = _ContentDocument(client_id=2, update=initial.export())
    right = _ContentDocument(client_id=3, update=initial.export())
    left.set(wire(a="A", b="乙"), blocks=True)
    right.set(wire(a="甲", b="B", c="新增"), blocks=True)
    l_delta, r_delta = left.export(), right.export()
    left.update(r_delta)
    right.update(l_delta)
    assert left.value() == right.value() == wire(a="A", b="B", c="新增")
    reopened = _ContentDocument(update=left.export())
    assert reopened.value() == left.value()
    assert set(reopened.doc.get("blocks", type=Map).keys()) == {"a", "b", "c"}
    assert StagedDoc("content", left.export()).materialize().text == left.value()


def test_blocks_and_plain_text_cannot_overwrite_each_other():
    fs = LocalOrgFs(author="user:alice")
    space = fs.create_space("meeting").space_id
    fs.write_text(space, "notes", wire(one="text"), create_only=True, blocks=True)
    snapshot = fs.read_text_snapshot(space, "notes")
    fs.write_text(space, "notes", wire(one="edit"), expect_version=snapshot.version, blocks=True)
    assert fs.read_text(space, "notes")[0] == wire(one="edit")
    with pytest.raises(OrgFsError, match="stale-write"):
        fs.write_text(space, "notes", wire(one="late"), expect_version=snapshot.version, blocks=True)
    with pytest.raises(OrgFsError):
        fs.write_text(space, "notes", "plain")
    fs.write_text(space, "other", "ordinary")
    with pytest.raises(OrgFsError):
        fs.write_text(space, "other", wire(one="foo"), blocks=True)
    assert fs.read_text(space, "other")[0] == "ordinary"
