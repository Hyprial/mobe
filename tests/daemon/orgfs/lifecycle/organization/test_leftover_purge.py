"""Purge leftovers of an organization this device joined again after a recorded deletion."""

import json
import shutil
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import StateTree, new_client_id
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore, apply_stored_update
from tests.daemon.orgfs.lifecycle.test_leftover_purge import _assert_refused, _capture_join, _leftover, _rewrite
from tests.daemon.orgfs.runtime_state.support import Peers, eventually


ORGANIZATION_LEFTOVERS = {
    "no-space-json": {},
    "no-metadata": {"keep_json": True, "keep_meta": False},
    "bare": {"keep_meta": False},
}


def _assert_safety_conditions_apply(runtime, sid, path, local_digest):
    tree_file = path / "tree.delta"
    original = tree_file.read_bytes()

    def change_row(**fields):
        tree = StateTree(client_id=new_client_id())
        refusal = runtime.facade._refused_spaces[sid][1]["reason"]
        apply_stored_update(tree.doc, FileStateStore.preview_purge_document(path, "tree", refusal=refusal))
        key = next(key for key in tree.nodes.keys() if key != "root")
        row = {**json.loads(tree.nodes[key]), **fields}
        changed = json.dumps({name: value for name, value in row.items() if value is not None}, separators=(",", ":"))
        _rewrite(tree_file, tree.doc, lambda _doc: tree.nodes.__setitem__(key, changed))

    document, pending = path / "docs" / "local.delta", path / "batch.pending"
    for reason, violate in (
        ("local-content", lambda: document.write_bytes(b"retained content")),
        ("pending-write", lambda: pending.write_bytes(b"uncommitted data")),
        ("local-content", lambda: change_row(blob_hash=local_digest)),
        ("unknown-tree-author", lambda: change_row(author=None)),
        ("local-tree-author", lambda: change_row(author="user:b")),
    ):
        violate()
        _assert_refused(runtime, sid, path, reason)
        document.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
        tree_file.write_bytes(original)


@pytest.mark.parametrize("named_by_id", [False, True])
@pytest.mark.parametrize("purged", ["directory", "acl"])
@pytest.mark.parametrize("state", list(ORGANIZATION_LEFTOVERS))
@pytest.mark.parametrize("other_state", ["open", *ORGANIZATION_LEFTOVERS, "absent"])
def test_leftover_of_a_rejoined_organization_is_kept(tmp_path, monkeypatch, named_by_id, purged, state, other_state):
    peers = Peers(tmp_path / "peers")
    try:
        owner = peers.add("node-a", "user:a")
        member = peers.add("node-b", "user:b")
        ids = {"directory": str(uuid4()), "acl": str(uuid4())}
        org = f"group-{ids['directory']}" if named_by_id else "group-team"
        names = {"directory": org, "acl": f"{org}-acl"}
        member.runtime._record_deleted_org(org)
        captured = {
            kind: _capture_join(owner, member, tmp_path, monkeypatch, names[kind], space_id=ids[kind])[1] for kind in ids
        }
        owner.fs.update_space_meta(ids["directory"], {"aclSpaceId": ids["acl"]})

        def bound():
            assert member.fs.space_meta(ids["directory"]).get("aclSpaceId") == ids["acl"]

        eventually(bound)
        assert member.runtime._deleted_org_state(org) == "deleted"
        peers.disconnect(member)
        member.close()
        other = "acl" if purged == "directory" else "directory"
        other_path = member.spaces_root / ids[other]
        metadata = {file.name: file.read_bytes() for file in other_path.glob("meta.*")}
        if other_state == "absent":
            shutil.rmtree(other_path)
        elif other_state != "open":
            _leftover(member, ids[other], captured[other], **ORGANIZATION_LEFTOVERS[other_state])
            if other_state == "no-space-json":
                for file in other_path.glob("meta.*"):
                    file.unlink()
                for name, content in metadata.items():
                    (other_path / name).write_bytes(content)
        path = _leftover(member, ids[purged], captured[purged], **ORGANIZATION_LEFTOVERS[state])
        runtime = member.open()
        if state == "no-space-json" or other_state in {"open", "no-space-json"}:
            _assert_refused(runtime, ids[purged], path, "org-not-deleted")
        else:
            holder = member.fs.create_space("holder").space_id
            digest = member.fs.write_bytes(holder, "local.bin", b"local binary").blob_hash
            _assert_safety_conditions_apply(runtime, ids[purged], path, digest)
            assert runtime.purge_space(ids[purged])["purged"]
    finally:
        peers.close()
