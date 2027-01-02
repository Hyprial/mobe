"""Authenticated group history and public recap metadata for one current reader."""

from dataclasses import replace
import hashlib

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


def result(app, read, route, allowed, data):
    if (not isinstance(data, dict) or type(data.get('version')) is not int
            or not isinstance(data.get('reader'), str) or read.group_id or read.pending):
        return None
    reader = data['reader']
    join = allowed.get(reader)
    if not join or data != request(read, route, reader, join):
        return None
    source = seats.publication_source(app, read, read.document_org(app._conversation_placement))
    if not source or source[0] != route.org:
        return None
    rows = project(read, {reader: join})
    if not rows:
        return None
    return {**data, 'authorityEpoch': epoch(read, route), 'lines': [row.to_line() for row in rows],
            'publishedBlocks': read.published(rows, source[1])}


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
    return read.verify_publications(expected, records)
