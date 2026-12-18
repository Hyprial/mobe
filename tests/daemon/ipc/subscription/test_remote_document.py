"""Commit and readability boundaries for replicated document notifications."""

import pytest

from mobe.core.app.composition.cells.spaces import CellSpaces
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.membership import Accepted
from tests.daemon.orgfs.coordinator.support import OWNER, Node, clone_node, doc_id_of


@pytest.mark.parametrize("owner_home", [True, False])
def test_remote_document_signal_requires_a_readable_owner_home_commit(owner_home):
    source = Node(OWNER, "node-source")
    target = None
    paths = []
    try:
        if owner_home:
            home = CellSpaces(source.fs).private_space(OWNER)
            assert home is not None
            space = home.space_id
        else:
            space = source.fs.create_space("unrelated").space_id
        target = clone_node(source, space, OWNER, "node-target", on_remote_document=paths.append)
        supplier = source.fs.sync_host(space)
        receiver = target.fs.sync_host(space)
        path = "conversations/scoped.blocks"
        source.fs.mkdir(space, "conversations")
        source.fs.write_text(space, path, "newly replicated content")

        def replicate(doc_id):
            update = supplier.read_update(doc_id, receiver.read_vectors((doc_id,))[doc_id])
            assert update is not None
            assert receiver.apply_remote(doc_id, *update, "node-source") == Accepted()
            return update

        replicate("tree")
        with pytest.raises(OrgFsError) as pending:
            target.fs.read_text(space, path)
        assert pending.value.code == "content-pending"
        assert paths == []

        doc_id = doc_id_of(source.fs, space, path)
        update = replicate(doc_id)
        assert target.fs.read_text(space, path)[0] == "newly replicated content"
        expected = [path] if owner_home else []
        assert paths == expected
        assert receiver.apply_remote(doc_id, *update, "node-source") == Accepted()
        assert paths == expected
    finally:
        if target is not None:
            target.close()
        source.close()
