"""A failing disk gives the same answers for one entry as for a whole-text write (#2636)."""

from __future__ import annotations

import itertools
import shutil

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document import blocks
from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps
from mobe.error.codes import SUBMIT_OUTCOME_UNKNOWN

PATH = "a.conversation"
STEPS = (
    "pending.write", "pending.fsync", "pending.rename", "pending.fsync-dir",
    "delta.write", "delta.fsync", "pending.unlink", "pending.unlink-fsync-dir",
)


def answer_of(write) -> str:
    try:
        write()
    except OrgFsError as error:
        return "unknown" if error.code == SUBMIT_OUTCOME_UNKNOWN else error.code
    return "success"


def one_entry(facade, space, values, key, value):
    facade.put_entry(space, PATH, key, value)


def whole_text(facade, space, values, key, value):
    version = facade.stat(space, PATH).version if values else None
    facade.write_text(space, PATH, blocks.encode({**values, key: value}), blocks=True, expect_version=version)


@pytest.mark.parametrize("lasting", (False, True))
@pytest.mark.parametrize("step", STEPS)
def test_the_answer_matches_the_disk_and_the_old_write(runtime, tmp_path, monkeypatch, step, lasting) -> None:
    copies = itertools.count()
    results = []
    for name, write in (("entry", one_entry), ("text", whole_text)):
        home = tmp_path / name
        facade = runtime(home).facade
        space = facade.create_space("home").space_id
        write(facade, space, {}, "old", "1")
        fired: list[str] = []

        def before(_ops, at, fired=fired):
            if at == step and (lasting or not fired):
                fired.append(at)
                raise OSError(f"injected at {at}")

        def on_disk(home=home, space=space) -> set[str]:
            copy = tmp_path / f"copy-{next(copies)}"
            shutil.copytree(home, copy)
            return set(runtime(copy, node="node-check").facade.entry_keys(space, PATH))

        with monkeypatch.context() as faulty:
            faulty.setattr(FileOps, "before", before)
            first = answer_of(lambda: write(facade, space, {"old": "1"}, "new", "2"))
        assert fired, (name, first)
        found = on_disk()
        if first != "unknown":
            assert ("new" in found) == (first == "success"), first
        again = answer_of(lambda: write(facade, space, {"old": "1"}, "new", "2"))
        assert ("new" in on_disk()) or again != "success"
        results.append((first, again, found))
    assert results[0] == results[1]
