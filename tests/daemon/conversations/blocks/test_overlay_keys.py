"""Each CRDT overlay must belong to the exact identity in its map key."""

import pytest

from mobe.core.domain.messaging.interface import (
    BlockEdit,
    BlockOverlays,
    BlockPublish,
    PublishRight,
    parse_block_overlays,
)


@pytest.mark.parametrize(("prefix", "target", "record", "bucket"), [
    ("edit:", "b-1", BlockEdit("b-1", "user:owner", "new text", 10), "edits"),
    ("publish:", "b-1", BlockPublish("b-1", True, "user:owner", 10, 10), "publishes"),
    ("publish:", "b-1", BlockPublish("b-1", False, None, None, 11), "publishes"),
    ("publish-right:", "user:member", PublishRight("user:member", True, 3, 10, "user:owner"), "publish_rights"),
])
@pytest.mark.parametrize("suffix", ["", "different", "trailing-space"])
def test_overlay_key_must_match_the_record(prefix, target, record, bucket, suffix):
    raw = record.to_wire()
    valid = parse_block_overlays({prefix + target: raw})
    assert getattr(valid, bucket) == {target: record}
    key = prefix + (target + " " if suffix == "trailing-space" else suffix)
    assert parse_block_overlays({key: raw}) == BlockOverlays()


def test_invalid_overlays_cannot_displace_valid_entries_in_the_same_document():
    edit = BlockEdit("first", "user:owner", "keep", 1)
    pub = BlockPublish("first", True, "user:owner", 2, 2)
    right = PublishRight("user:member", False, 1, 2, "user:owner")
    doc = {
        "edit:first": edit.to_wire(),
        "publish:first": pub.to_wire(),
        "publish-right:user:member": right.to_wire(),
        "edit:": BlockEdit("first", "user:owner", "ignore", 3).to_wire(),
        "publish:": BlockPublish("first", False, None, None, 4).to_wire(),
        "publish-right:": PublishRight("user:member", True, 1, 5, "user:owner").to_wire(),
    }
    assert parse_block_overlays(doc) == BlockOverlays(
        edits={"first": edit}, publishes={"first": pub}, publish_rights={"user:member": right},
    )


@pytest.mark.parametrize("field", ["pluginCursor", "unknownField"])
def test_edit_with_unrecognized_fields_is_ignored_in_full(field):
    import json

    edit = BlockEdit("slot", "author", "invalid", 100, plugin_name="recap")
    raw = json.dumps(json.loads(edit.to_wire()) | {field: "obsolete"})
    assert BlockEdit.from_wire(raw, expected_block_id="slot") is None
    assert parse_block_overlays({"edit:slot": raw}) == BlockOverlays()
