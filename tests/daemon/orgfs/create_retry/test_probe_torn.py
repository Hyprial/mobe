"""Recovery of torn directory delta tails through startup and create retry."""

import shutil
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.state import Batch
from mobe.core.edge.adapters.storage.replicated_spaces.state.codec import DELTA_MAGIC, encode_batch, scan_delta
from tests.daemon.orgfs.batch_commit.conftest import runtime as runtime

from .support import space_path


@pytest.mark.parametrize("doc", ["tree", "meta"])
@pytest.mark.parametrize("pending", ["none", "same-doc", "other-doc"])
@pytest.mark.parametrize("startup", [False, True], ids=["live", "startup"])
@pytest.mark.parametrize("name", ["first", "second"])
def test_torn_tail_after_interrupted_append(tmp_path, runtime, doc, pending, startup, name):
    sid = str(uuid4())
    home = tmp_path / "home"
    node = runtime(home)
    original = node.facade.create_space("first", space_id=sid)
    node.facade.write_text(sid, "child.md", "original body")
    node.close()
    path = space_path(home, sid)
    live = None if startup else runtime(tmp_path / "live")
    if live is not None:
        orphan = space_path(tmp_path / "live", sid)
        shutil.copytree(path, orphan)
        path = orphan

    delta = path / f"{doc}.delta"
    whole = delta.read_bytes()
    with delta.open("ab") as stream:
        stream.write(b"torn")
    if pending != "none":
        target = doc if pending == "same-doc" else {"meta": "tree", "tree": "meta"}[doc]
        complete = scan_delta((path / f"{target}.delta").read_bytes())
        batch = Batch(appends=((target, complete.records[0]),))
        (path / "batch.pending").write_bytes(encode_batch(batch))

    again = runtime(home) if startup else live
    if startup:
        assert again.facade.spaces() == (original,)
    if name != "first":
        tail_before = delta.read_bytes()
        batch_path = path / "batch.pending"
        batch_before = batch_path.read_bytes() if batch_path.exists() else None
        with pytest.raises(OrgFsError) as raised:
            again.facade.create_space(name, space_id=sid)
        assert raised.value.code == "already-exists"
        assert again.facade.spaces() == ((original,) if startup else ())
        assert delta.read_bytes() == tail_before
        assert (batch_path.read_bytes() if batch_path.exists() else None) == batch_before
    assert again.facade.create_space("first", space_id=sid) == original
    assert again.facade.spaces() == (original,)
    assert again.facade.read_text(sid, "child.md")[0] == "original body"
    assert not (path / "batch.pending").exists()
    assert delta.read_bytes() == (DELTA_MAGIC if pending == "same-doc" else whole)
    again.close()
