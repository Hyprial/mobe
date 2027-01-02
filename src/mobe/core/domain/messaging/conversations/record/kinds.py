"""Posting, independent CRDT overlays and projection of typed conversation blocks.

Decision notes (feed/recap Slice 3, #746 §2 & §4, 2026-12-13):
- Edits (``edit:<blockId>``), publication (``publish:<blockId>``) and whitelist
  toggles (``publish-right:<memberId>``) live as independent keys in the same
  conversation ``.blocks`` CRDT map so base entries stay immutable and direct
  body-release digests never break.
- ``publish-right:<memberId>`` binds to ``joinedAtMs`` so re-added members do
  not inherit prior publish grants.
- Optional ``pluginName``/``coveredCursor`` stay private on ``edit:<blockId>``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mobe.core.domain.messaging.conversations.ids import endpoint_key

EDIT_KEY_PREFIX = "edit:"
PUBLISH_KEY_PREFIX = "publish:"
PUBLISH_OPERATION_KEY_PREFIX = "publish-operation:"
PUBLISH_RIGHT_KEY_PREFIX = "publish-right:"
BLOCK_EDIT_FORMAT = "mobe-block-edit/v1"
BLOCK_PUBLISH_FORMAT = "mobe-block-publish/v1"
PUBLISH_RIGHT_FORMAT = "mobe-publish-right/v1"


def edit_key(block_id: str) -> str:
    return f"{EDIT_KEY_PREFIX}{block_id}"


def publish_key(block_id: str) -> str:
    return f"{PUBLISH_KEY_PREFIX}{block_id}"


def publish_operation_key(operation_key: str) -> str:
    return f"{PUBLISH_OPERATION_KEY_PREFIX}{operation_key}"


def publish_right_key(member_id: str) -> str:
    return f"{PUBLISH_RIGHT_KEY_PREFIX}{member_id}"


def tags_for(kind: str, tags: object) -> tuple[str, ...]:
    if kind != "recap" or not isinstance(tags, list) or len(tags) > 8:
        raise ValueError("tags require a recap and at most eight entries")
    if any(not isinstance(tag, str) or not re.fullmatch(r"[^#\s]{1,32}", tag) for tag in tags):
        raise ValueError("invalid recap tag")
    return tuple(dict.fromkeys(tags))


def posted_block(params: dict[str, Any]) -> dict[str, Any]:
    kind = params.get("kind", "message")
    if kind == "message" and "tags" not in params:
        return {}
    if kind != "recap":
        raise ValueError("expected message or recap, tags are only valid for recaps")
    message = params.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError("a recap needs 1-4000 characters")
    return {"kind": "recap", "tags": list(tags_for(kind, params.get("tags", [])))}


def direct_metadata(payload: bytes) -> dict[str, Any]:
    try:
        data = json.loads(payload)
        if isinstance(data, dict) and data.get("kind") == "recap":
            return posted_block(data)
    except (ValueError, RecursionError):
        return {}
    return {}


def recap_fields(block_id: str, sender: str, tags: tuple[str, ...] | list[str]) -> dict[str, Any]:
    return {"kind": "recap", "blockId": block_id, "author": endpoint_key(sender), "tags": list(tags), "published": False}


def _non_empty(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _non_neg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _dump_wire(doc: dict[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _load_wire(raw: str, fmt: str) -> dict[str, Any] | None:
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) and doc.get("format") == fmt else None


def recap_input_allowed(
    item: Mapping[str, Any], *, source: str, members: set[str], reader: str, plugin_written: bool,
) -> bool:
    """The authenticated history projection is the only source of recap speech."""
    sender, target = item.get("from"), item.get("to")
    if not isinstance(sender, str) or not isinstance(target, str):
        return False
    if not source or not reader or reader not in members:
        return False
    members = {endpoint_key(value) for value in members}
    reader = endpoint_key(reader)
    if endpoint_key(sender) not in members:
        return False
    if target != source and (endpoint_key(target) not in members or reader not in {endpoint_key(sender), endpoint_key(target)}):
        return False
    return (
        item.get("conversationId") == source and item.get("kind") == "message"
        and item.get("messageClass") == "interaction" and "system" not in item
        and "bodyOmitted" not in item and plugin_written is False
        and _non_empty(item.get("messageId")) is not None
        and isinstance(item.get("message"), str) and bool(item["message"].strip())
    )


def stable_agent_block_id(conversation_id: str, author: str, plugin_name: str) -> str:
    """Namespace one plugin slot by its conversation, authenticated member and plugin."""
    _validate_coverage(plugin_name, None)
    key = json.dumps([conversation_id, endpoint_key(author), plugin_name], separators=(",", ":"))
    return str(uuid5(NAMESPACE_URL, f"mobe:session-block:{key}"))


def _validate_coverage(name: str | None, cursor: str | None) -> None:
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("invalid plugin name")
    if cursor is not None and (not name or not isinstance(cursor, str) or not cursor.strip()):
        raise ValueError("invalid plugin coverage")


@dataclass(frozen=True, slots=True)
class SessionBlock:
    block_id: str
    conversation_id: str
    kind: str
    author: str
    body: str
    tags: tuple[str, ...] = ()
    created_at_ms: int = 0
    edited_at_ms: int | None = None
    covered_cursor: str | None = None
    plugin_name: str | None = None
    published: bool = False

    def __post_init__(self) -> None:
        _validate_coverage(self.plugin_name, self.covered_cursor)


@dataclass(frozen=True, slots=True)
class BlockEdit:
    block_id: str
    author: str
    message: str
    edited_at_ms: int
    tags: tuple[str, ...] | None = None
    plugin_name: str | None = None
    covered_cursor: str | None = None

    def to_wire(self) -> str:
        _validate_coverage(self.plugin_name, self.covered_cursor)
        doc: dict[str, Any] = {
            "format": BLOCK_EDIT_FORMAT, "blockId": self.block_id,
            "author": self.author, "message": self.message, "editedAtMs": self.edited_at_ms,
        }
        if self.tags is not None:
            doc["tags"] = list(self.tags)
        if self.plugin_name is not None:
            doc["pluginName"] = self.plugin_name
        if self.covered_cursor is not None:
            doc["coveredCursor"] = self.covered_cursor
        return _dump_wire(doc)

    @classmethod
    def from_wire(cls, raw: str, *, expected_block_id: str) -> BlockEdit | None:
        doc = _load_wire(raw, BLOCK_EDIT_FORMAT)
        if doc is None or doc.keys() - {
            "format", "blockId", "author", "message", "editedAtMs", "tags", "pluginName", "coveredCursor",
        }:
            return None
        bid, author, msg, at_ms = _non_empty(doc.get("blockId")), _non_empty(doc.get("author")), doc.get("message"), _non_neg_int(doc.get("editedAtMs"))
        if bid is None or bid != expected_block_id or author is None or not isinstance(msg, str) or at_ms is None:
            return None
        tags: tuple[str, ...] | None = None
        if "tags" in doc:
            try:
                tags = tags_for("recap", doc["tags"])
            except ValueError:
                return None
        p_name = _non_empty(doc.get("pluginName")) if "pluginName" in doc else None
        p_cur = _non_empty(doc.get("coveredCursor")) if "coveredCursor" in doc else None
        if ("pluginName" in doc and p_name is None) or ("coveredCursor" in doc and p_cur is None):
            return None
        try:
            _validate_coverage(p_name, p_cur)
        except ValueError:
            return None
        return cls(bid, author, msg, at_ms, tags, p_name, p_cur)


@dataclass(frozen=True, slots=True)
class BlockPublish:
    block_id: str
    published: bool
    published_by: str | None
    published_at_ms: int | None
    updated_at_ms: int

    @staticmethod
    def confirmation_operation(
        operation_key: str,
        block_id: str,
        caller: str,
        message_digest: str,
        tags_digest: str,
        edited_at_ms: int | None,
        expected_published_version_ms: int | None,
        published: bool,
        published_by: str | None,
        published_at_ms: int | None,
        published_version_ms: int,
    ) -> "BlockPublishOperation":
        return BlockPublishOperation(
            operation_key,
            block_id,
            caller,
            message_digest,
            tags_digest,
            edited_at_ms,
            expected_published_version_ms,
            published,
            published_by,
            published_at_ms,
            published_version_ms,
        )

    @staticmethod
    def operation_overlay_key(operation_key: str) -> str:
        return publish_operation_key(operation_key)

    def to_wire(self) -> str:
        return _dump_wire({
            "format": BLOCK_PUBLISH_FORMAT, "blockId": self.block_id, "published": self.published,
            "publishedBy": self.published_by, "publishedAtMs": self.published_at_ms, "updatedAtMs": self.updated_at_ms,
        })

    @classmethod
    def from_wire(cls, raw: str, *, expected_block_id: str) -> BlockPublish | None:
        doc = _load_wire(raw, BLOCK_PUBLISH_FORMAT)
        if doc is None:
            return None
        bid, pub, updated = _non_empty(doc.get("blockId")), doc.get("published"), _non_neg_int(doc.get("updatedAtMs"))
        if bid is None or bid != expected_block_id or not isinstance(pub, bool) or updated is None:
            return None
        by, at_ms = doc.get("publishedBy"), doc.get("publishedAtMs")
        if pub:
            return cls(bid, True, str(by), int(at_ms), updated) if _non_empty(by) and _non_neg_int(at_ms) is not None else None
        return cls(bid, False, None, None, updated) if by is None and at_ms is None else None


PUBLISH_OPERATION_FORMAT = "mobe-block-publish-operation/v1"


@dataclass(frozen=True, slots=True)
class BlockPublishOperation:
    operation_key: str
    block_id: str
    caller: str
    message_digest: str
    tags_digest: str
    edited_at_ms: int | None
    expected_published_version_ms: int | None
    published: bool
    published_by: str | None
    published_at_ms: int | None
    published_version_ms: int

    def to_wire(self) -> str:
        return _dump_wire({
            "format": PUBLISH_OPERATION_FORMAT,
            "operationKey": self.operation_key,
            "blockId": self.block_id,
            "caller": self.caller,
            "messageDigest": self.message_digest,
            "tagsDigest": self.tags_digest,
            "editedAtMs": self.edited_at_ms,
            "expectedPublishedVersionMs": self.expected_published_version_ms,
            "published": self.published,
            "publishedBy": self.published_by,
            "publishedAtMs": self.published_at_ms,
            "publishedVersionMs": self.published_version_ms,
        })

    @classmethod
    def from_wire(cls, raw: str, *, expected_operation_key: str) -> "BlockPublishOperation | None":
        doc = _load_wire(raw, PUBLISH_OPERATION_FORMAT)
        if doc is None or doc.keys() - {
            "format", "operationKey", "blockId", "caller", "messageDigest", "tagsDigest",
            "editedAtMs", "expectedPublishedVersionMs", "published", "publishedBy", "publishedAtMs",
            "publishedVersionMs",
        }:
            return None
        operation_key = _non_empty(doc.get("operationKey"))
        block_id = _non_empty(doc.get("blockId"))
        caller = _non_empty(doc.get("caller"))
        message_digest = _non_empty(doc.get("messageDigest"))
        tags_digest = _non_empty(doc.get("tagsDigest"))
        version = _non_neg_int(doc.get("publishedVersionMs"))
        if operation_key != expected_operation_key or not block_id or not caller or not message_digest or not tags_digest or version is None:
            return None
        edited = doc.get("editedAtMs")
        expected = doc.get("expectedPublishedVersionMs")
        if edited is not None and _non_neg_int(edited) is None:
            return None
        if expected is not None and _non_neg_int(expected) is None:
            return None
        published = doc.get("published")
        if not isinstance(published, bool):
            return None
        published_by = doc.get("publishedBy")
        published_at = doc.get("publishedAtMs")
        if published_by is not None and not _non_empty(published_by):
            return None
        if published_at is not None and _non_neg_int(published_at) is None:
            return None
        return cls(
            operation_key, block_id, caller, message_digest, tags_digest,
            edited, expected, published, published_by, published_at, version,
        )


@dataclass(frozen=True, slots=True)
class PublishRight:
    member_id: str
    can_publish: bool
    joined_at_ms: int
    updated_at_ms: int
    updated_by: str

    def to_wire(self) -> str:
        return _dump_wire({
            "format": PUBLISH_RIGHT_FORMAT, "memberId": self.member_id, "canPublish": self.can_publish,
            "joinedAtMs": self.joined_at_ms, "updatedAtMs": self.updated_at_ms, "updatedBy": self.updated_by,
        })

    @classmethod
    def from_wire(cls, raw: str, *, expected_member_id: str) -> PublishRight | None:
        doc = _load_wire(raw, PUBLISH_RIGHT_FORMAT)
        if doc is None:
            return None
        mid, can = _non_empty(doc.get("memberId")), doc.get("canPublish")
        joined, updated, by = _non_neg_int(doc.get("joinedAtMs")), _non_neg_int(doc.get("updatedAtMs")), _non_empty(doc.get("updatedBy"))
        if mid is None or mid != expected_member_id or not isinstance(can, bool) or joined is None or updated is None or by is None:
            return None
        return cls(mid, can, joined, updated, by)


@dataclass(frozen=True, slots=True)
class BlockCoverage:
    """The first plugin write stores only coverage until the first author edit replaces it."""

    block_id: str
    author: str
    plugin_name: str
    covered_cursor: str | None

    def to_wire(self) -> str:
        _validate_coverage(self.plugin_name, self.covered_cursor)
        return _dump_wire({
            "format": "mobe-block-coverage/v1", "blockId": self.block_id, "author": self.author,
            "pluginName": self.plugin_name, "coveredCursor": self.covered_cursor,
        })

    @classmethod
    def from_wire(cls, raw: str, expected_id: str) -> BlockCoverage | None:
        doc = _load_wire(raw, "mobe-block-coverage/v1")
        if doc is None or not expected_id or doc.get("blockId") != expected_id:
            return None
        author, plugin = _non_empty(doc.get("author")), _non_empty(doc.get("pluginName"))
        if not author or not plugin or "coveredCursor" not in doc:
            return None
        cursor = doc["coveredCursor"]
        try:
            _validate_coverage(plugin, cursor)
        except ValueError:
            return None
        return cls(expected_id, author, plugin, cursor)


@dataclass(frozen=True, slots=True)
class BlockOverlays:
    edits: Mapping[str, BlockEdit] = field(default_factory=dict)
    publishes: Mapping[str, BlockPublish] = field(default_factory=dict)
    publish_operations: Mapping[str, BlockPublishOperation] = field(default_factory=dict)
    publish_rights: Mapping[str, PublishRight] = field(default_factory=dict)
    initial: Mapping[str, BlockCoverage] = field(default_factory=dict)

    def coverage(self, block_id: str, author: str) -> BlockCoverage | None:
        value = self.edits.get(block_id) or self.initial.get(block_id)
        if not value or value.author != author or not value.plugin_name:
            return None
        return BlockCoverage(block_id, author, value.plugin_name, value.covered_cursor)


EMPTY_OVERLAYS = BlockOverlays()


def parse_block_overlays(values: Mapping[str, str]) -> BlockOverlays:
    edits: dict[str, BlockEdit] = {}
    publishes: dict[str, BlockPublish] = {}
    operations: dict[str, BlockPublishOperation] = {}
    rights: dict[str, PublishRight] = {}
    initial: dict[str, BlockCoverage] = {}
    for key, raw in values.items():
        if key.startswith(EDIT_KEY_PREFIX):
            bid = key[len(EDIT_KEY_PREFIX):]
            if edit := BlockEdit.from_wire(raw, expected_block_id=bid):
                edits[bid] = edit
            elif coverage := BlockCoverage.from_wire(raw, bid):
                initial[bid] = coverage
        elif key.startswith(PUBLISH_KEY_PREFIX) and (v := BlockPublish.from_wire(raw, expected_block_id=key[len(PUBLISH_KEY_PREFIX):])):
            publishes[v.block_id] = v
        elif key.startswith(PUBLISH_OPERATION_KEY_PREFIX) and (v := BlockPublishOperation.from_wire(raw, expected_operation_key=key[len(PUBLISH_OPERATION_KEY_PREFIX):])):
            operations[v.operation_key] = v
        elif key.startswith(PUBLISH_RIGHT_KEY_PREFIX) and (v := PublishRight.from_wire(raw, expected_member_id=key[len(PUBLISH_RIGHT_KEY_PREFIX):])):
            rights[v.member_id] = v
    return BlockOverlays(edits=edits, publishes=publishes, publish_operations=operations, publish_rights=rights, initial=initial)


def merge_overlays(items: Iterable[BlockOverlays]) -> BlockOverlays:
    edits: dict[str, BlockEdit] = {}
    publishes: dict[str, BlockPublish] = {}
    operations: dict[str, BlockPublishOperation] = {}
    rights: dict[str, PublishRight] = {}
    initial: dict[str, BlockCoverage] = {}
    for item in items:
        initial.update(item.initial)
        for k, v in item.edits.items():
            if (p := edits.get(k)) is None or (v.edited_at_ms, v.to_wire()) > (p.edited_at_ms, p.to_wire()):
                edits[k] = v
        for k, v in item.publishes.items():
            if (p := publishes.get(k)) is None or (v.updated_at_ms, v.to_wire()) > (p.updated_at_ms, p.to_wire()):
                publishes[k] = v
        for k, v in item.publish_operations.items():
            if (p := operations.get(k)) is None or v.published_version_ms > p.published_version_ms:
                operations[k] = v
        for k, v in item.publish_rights.items():
            if (p := rights.get(k)) is None or (v.joined_at_ms, v.updated_at_ms, v.to_wire()) > (p.joined_at_ms, p.updated_at_ms, p.to_wire()):
                rights[k] = v
    return BlockOverlays(edits=edits, publishes=publishes, publish_operations=operations, publish_rights=rights, initial=initial)


def effective_can_publish(member_id: str, *, is_owner: bool, joined_at_ms: int, overlays: BlockOverlays) -> bool:
    right = overlays.publish_rights.get(member_id)
    return right.can_publish if right is not None and right.joined_at_ms == joined_at_ms else is_owner


def apply_block_overlay(
    entry: dict[str, Any],
    *,
    block_id: str,
    kind: str,
    overlays: BlockOverlays | None,
    author: str | None,
) -> dict[str, Any]:
    if overlays is None:
        return entry
    if (
        (edit := overlays.edits.get(block_id)) is not None
        and not entry.get("bodyOmitted")
        and author is not None
        and edit.author == author
    ):
        entry["message"] = edit.message
        entry["editedAtMs"] = edit.edited_at_ms
        if kind == "recap" and edit.tags is not None:
            entry["tags"] = list(edit.tags)
    if kind == "recap" and (pub := overlays.publishes.get(block_id)):
        entry["published"] = pub.published
        entry["publishedVersionMs"] = pub.updated_at_ms
        if pub.published and pub.published_by is not None and pub.published_at_ms is not None:
            entry["publishedBy"] = pub.published_by
            entry["publishedAtMs"] = pub.published_at_ms
        else:
            entry.pop("publishedBy", None)
            entry.pop("publishedAtMs", None)
    return entry
