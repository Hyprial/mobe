"""A group's public recap revisions and the overlays they may contribute to reader history."""

from dataclasses import dataclass
import hashlib
import json

from mobe.core.domain.messaging.conversations.record.kinds import BlockEdit, BlockOverlays, BlockPublish
from mobe.kernel import is_agent_id_segment, parse_user_uri


def _content(row, edited):
    content = [row.conversation_id, row.entry_id, row.sender, edited, row.body.decode(), list(row.tags)]
    return hashlib.sha256(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _block(row, edit, pub):
    edited = edit.edited_at_ms if edit and edit.author == row.sender else None
    return {
        'conversationId': row.conversation_id, 'blockId': row.entry_id, 'author': row.sender,
        'editedAtMs': edited, 'contentRevision': _content(row, edited), 'publicationRevision': pub.updated_at_ms,
        'published': pub.published, 'publishedBy': pub.published_by, 'publishedAtMs': pub.published_at_ms,
    }


@dataclass(frozen=True)
class Publication:
    author: str
    revision: str
    edited: int | None
    state: BlockPublish

    def matches(self, row):
        return (row.kind == 'recap' and not row.body_omitted and row.sender == self.author
                and _content(row, self.edited) == self.revision)

    def succeeds(self, old):
        if self.author != old.author or self.state.updated_at_ms < old.state.updated_at_ms:
            return False
        if self.state.updated_at_ms == old.state.updated_at_ms:
            if self.state != old.state or self.state.published:
                return self == old
        if self.edited == old.edited:
            return self.revision == old.revision
        return self.edited is not None and (old.edited is None or self.edited > old.edited)


def _timestamp(value):
    return type(value) is int and value >= 0


def _record(row, item):
    edited = item.get('editedAtMs')
    updated = item.get('publicationRevision')
    published = item.get('published')
    by = item.get('publishedBy')
    at = item.get('publishedAtMs')
    if (row.kind != 'recap' or row.body_omitted or type(published) is not bool or not _timestamp(updated)
            or (edited is not None and not _timestamp(edited))):
        return None
    if published:
        if (not isinstance(by, str) or not (is_agent_id_segment(by) or parse_user_uri(by))
                or not _timestamp(at) or at > updated):
            return None
    elif by is not None or at is not None:
        return None
    pub = BlockPublish(row.entry_id, published, by, at, updated)
    edit = BlockEdit(row.entry_id, row.sender, row.body.decode(), edited, row.tags) if edited is not None else None
    if item != _block(row, edit, pub):
        return None
    return Publication(row.sender, item['contentRevision'], edited, pub)


def verify(expected, records):
    rows = {row.entry_id: row for row in expected}
    verified = {}
    for item in records:
        if not isinstance(item, dict) or not isinstance(item.get('blockId'), str):
            return None
        bid = item['blockId']
        if bid in verified or bid not in rows:
            return None
        record = _record(rows[bid], item)
        if record is None:
            return None
        verified[bid] = record
    return verified


def overlays(read, records):
    edits, publishes = {}, {}
    for row in read.entries:
        record = records.get(row.entry_id)
        if record and record.matches(row):
            publishes[row.entry_id] = record.state
            if record.edited is not None:
                edits[row.entry_id] = BlockEdit(row.entry_id, row.sender, row.body.decode(), record.edited, row.tags)
    return BlockOverlays(edits, publishes)


def published(read, rows, admission):
    eligible = {row.entry_id for row in read.entries if row.kind == 'recap' and row.recap_admission == admission}
    records = []
    for row in rows:
        pub = read.overlays.publishes.get(row.entry_id)
        if row.entry_id in eligible and pub and not row.body_omitted:
            records.append(_block(row, read.overlays.edits.get(row.entry_id), pub))
    return records
