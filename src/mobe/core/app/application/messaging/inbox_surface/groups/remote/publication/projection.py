"""Authenticated group history and public recap metadata for one current reader."""

from dataclasses import dataclass, replace
import hashlib

from mobe.core.domain.messaging.interface import BlockEdit, BlockOverlays, BlockPublish, conversation_orgs
from mobe.kernel import is_agent_id_segment, parse_user_uri

from .. import seats
from ..channel import _body_bytes


def project(read, allowed):
    """Keep the membership timeline for validation, and scope all other rows by join order."""
    from ...history import interaction_content

    scoped = replace(read, projected_joins=tuple(allowed.items()))
    joined = {join: member for member, join in allowed.items()}
    earliest = next((joined[row.entry_id] for row in read.entries if row.entry_id in joined), None)
    if earliest is None:
        return []
    rows = []
    for item in read.entries:
        if not item.system:
            item = scoped.entry_for(earliest, item)
            if item is None:
                continue
            if item.sender == read.state.created_by:
                item = replace(item, from_address=item.sender)
            if item.entry_id in read.overlays.edits:
                effective = interaction_content(item, read.overlays)
                if 'editedAtMs' in effective:
                    body = effective['message'].encode()
                    item = replace(item, body=body, tags=tuple(effective.get('tags', ())),
                                   payload_sha256=hashlib.sha256(body).hexdigest(), summary='')
        if item.recap_admission is not None or item.operation_key_sha256 is not None:
            item = replace(item, recap_admission=None, operation_key_sha256=None)
        rows.append(item)
    return rows


def request(read, route, reader, join):
    return {
        'version': 2, 'rootId': read.entries[0].entry_id, 'scope': seats.scope(route),
        'seat': seats.binding(route), 'reader': reader, 'joinId': join, 'routePin': route.pin,
    }


def _digest(values):
    return hashlib.sha256(_body_bytes(values)).hexdigest()


def epoch(read, route):
    return _digest([route.view['spaceId'], read.entries[0].entry_id, read.state.created_by, read.root_writer])


def _content(row, edited):
    return _digest([row.conversation_id, row.entry_id, row.sender, edited, row.body.decode(), list(row.tags)])


def _block(row, edit, pub):
    edited = edit.edited_at_ms if edit and edit.author == row.sender else None
    return {
        'conversationId': row.conversation_id, 'blockId': row.entry_id, 'author': row.sender,
        'editedAtMs': edited, 'contentRevision': _content(row, edited), 'publicationRevision': pub.updated_at_ms,
        'published': pub.published, 'publishedBy': pub.published_by, 'publishedAtMs': pub.published_at_ms,
    }


def result(app, read, route, allowed, data):
    if (not isinstance(data, dict) or type(data.get('version')) is not int
            or not isinstance(data.get('reader'), str) or read.group_id or read.pending):
        return None
    reader = data['reader']
    join = allowed.get(reader)
    if not join or data != request(read, route, reader, join):
        return None
    cid = read.entries[0].conversation_id
    _, documents = conversation_orgs(app._conversation_placement)
    source = seats.publication_source(app, read, documents.get(cid))
    if not source or source[0] != route.org:
        return None
    rows = project(read, {reader: join})
    eligible = {row.entry_id for row in read.entries if row.kind == 'recap' and row.recap_admission == source[1]}
    records = []
    for row in rows:
        pub = read.overlays.publishes.get(row.entry_id)
        if row.entry_id in eligible and pub and not row.body_omitted:
            records.append(_block(row, read.overlays.edits.get(row.entry_id), pub))
    return {**data, 'authorityEpoch': epoch(read, route), 'lines': [row.to_line() for row in rows],
            'publishedBlocks': records}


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


def verify(read, route, data, reply):
    """The receiver already holds authenticated history. The two projections must agree exactly."""
    if not isinstance(reply, dict) or type(reply.get('version')) is not int:
        return None
    records = reply.get('publishedBlocks')
    if not isinstance(records, list) or read.left_out or read.pending:
        return None
    expected = project(read, {data['reader']: data['joinId']})
    if not expected or reply != {**data, 'authorityEpoch': epoch(read, route), 'lines': [row.to_line() for row in expected],
                 'publishedBlocks': records}:
        return None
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
