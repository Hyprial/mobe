"""The conversation file is shared by all writers. Only the current layout is visible."""

import json
from dataclasses import replace

from mobe.core.domain.messaging.conversations import ConversationDocuments, BlockStore
from tests.daemon.conversations.groups.test_group_log import (
    GROUP, OWNER, WORKER, LocalOrgFs, _log, added, created, home_space, message,
)
from tests.daemon.conversations.two_node.support import entry


def test_same_block_storage_for_group_and_direct_ignores_old_layout():
    fs = LocalOrgFs(author=OWNER)
    left, right = _log(fs), _log(fs)
    left.append(GROUP, [created(1), added(WORKER, at=2)])
    right.append(GROUP, [message("m1", OWNER, at=3)])
    space = home_space(fs)
    cell = "c." + "a" * 26
    first = entry(cell, "d1", 10, sender=OWNER, recipient=WORKER)
    second = entry(cell, "d2", 11, sender=WORKER, recipient=OWNER)
    for item in (first, second, second):
        store = BlockStore(fs=lambda: fs, space_for=lambda _: space)
        store.append(OWNER, cell, [item])
    assert {n.path for n in fs.listdir(space, "conversations", recursive=True)} == {
        f"conversations/{GROUP}.blocks", f"conversations/{cell}.blocks",
    }
    for key, ids in ((GROUP, {"e-created", added(WORKER, at=2).key, "m1"}), (cell, {"d1", "d2"})):
        wire, _ = fs.read_text(space, f"conversations/{key}.blocks")
        blocks = json.loads(wire)
        assert set(blocks) == ids
        assert json.loads(blocks[sorted(ids)[-1]])["kind"] == "message"
    for path in ("cells", "cells/conversation", f"cells/conversation/{cell}",
                 f"cells/conversation/{cell}/rec-left", f"conversations/{GROUP}",
                 f"conversations/{GROUP}/log-left"):
        fs.mkdir(space, path)
    fs.write_text(space, f"conversations/{GROUP}/log-left/000000.jsonl",
                  message("old", OWNER, at=1).to_line(), create_only=True)
    old = entry(cell, "old", 1, sender=OWNER, recipient=WORKER)
    fs.write_text(space, f"cells/conversation/{cell}/rec-left/000000.jsonl", old.to_line(), create_only=True)
    assert left.groups() == (GROUP,)
    assert [e.key for e in right.read(GROUP)] == ["e-created", added(WORKER, at=2).key, "m1"]
    reader = ConversationDocuments(fs=lambda: fs, spaces=lambda _: [space])
    assert [e.message_id for e in reader.cell_entries(cell)] == ["d1", "d2"]
    assert set(reader.known_cells()) == {cell}


def test_sender_copy_and_inbox_share_one_body_but_keep_delivery_keys():
    from mobe.core.domain.messaging.conversations.record.blocks import parse_records

    fs = LocalOrgFs(author=OWNER)
    space = fs.create_space("home").space_id
    cell = "c." + "b" * 26
    first = entry(cell, "d1", 10, sender=OWNER, recipient=WORKER)
    inbox = replace(first, key="inbox:11:d1", source="inbox", position=11)
    store = BlockStore(fs=lambda: fs, space_for=lambda _: space)
    store.append(OWNER, cell, [first])
    store.append(OWNER, cell, [inbox, inbox])
    content, _ = fs.read_text(space, f"conversations/{cell}.blocks")
    assert list(json.loads(content)) == ["d1"]
    assert content.count(first.to_json()["body"]) == 1
    assert parse_records(content) == {first.key: first, inbox.key: inbox}
