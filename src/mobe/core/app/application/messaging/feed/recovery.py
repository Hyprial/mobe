"""Read-only projections of published blocks. A short-lived result belongs to one serving owner."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import secrets
import threading
import time

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.core.runtime.ports import StorageError
from mobe.core.runtime.ports.interface import HandoffError
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, is_group_id_segment

from .index import decode_cursor, encode_cursor, parse_feed_ref

_FIELDS = (
    "conversationId", "blockId", "ref", "conversationKind", "conversationTitle", "org",
    "author", "message", "tags", "createdAtMs", "editedAtMs", "publishedBy", "publishedAtMs",
)
_UNAVAILABLE = (OSError, StorageError, RecordUnavailable, DaemonRequestError, HandoffError, RuntimeError)
_MAX_ITEMS = 1280


def _key(row):
    return row["conversationId"], row["blockId"]


def _content(row):
    return {k: row[k] for k in _FIELDS}


def _local(service, identity, origin):
    params = {**identity, "limit": 100}
    items = {}
    cursors = set()
    partial = False
    while True:
        result, admissions = service.list_with_admissions(params, trusted_origin=origin, method="feed.blocks.list")
        partial |= result.get("partial", False)
        for row in result["items"]:
            items[_key(row)] = row
        cursor = result["nextCursor"]
        if cursor is None:
            if len(items) != result["total"]:
                raise RecordUnavailable("feed-source-changed")
            return items, partial, admissions
        if cursor in cursors:
            raise RecordUnavailable("feed-pagination-loop")
        cursors.add(cursor)
        params["cursor"] = cursor


def export_pages(app, peer, *, allowed):
    from .handlers import feed_service_for

    owner = app._bound_inbox_uid()
    if not owner:
        raise HandoffError("missing owner")
    service = feed_service_for(app)
    identity = {"from": canonical_user_uri(owner)}
    items, _, _ = _local(service, identity, None)
    checks = {}
    versions = {}
    rows = []
    for key, item in items.items():
        if item.get("remoteOnly"):
            continue
        cid, bid = key
        version = service._blocks.doc_version(cid)
        if not version or versions.setdefault(cid, version) != version:
            raise HandoffError("missing or changing owner document")
        org = item["org"]
        if org is not None:
            if org not in checks:
                checks[org] = allowed(org, peer)
            if not checks[org]:
                continue
        view = service.get_item({**identity, "conversationId": cid, "blockId": bid},
                                trusted_origin=None, method="feed.blocks.get")["item"]
        if view.get("remoteOnly") or _content(view) != _content(item):
            raise HandoffError("feed changed during read")
        rows.append(_content(view))
        if len(rows) > _MAX_ITEMS:
            raise HandoffError("owner feed exceeds bounded read")
    if owner != app._bound_inbox_uid() or any(service._blocks.doc_version(cid) != v for cid, v in versions.items()):
        raise HandoffError("stale owner feed")
    pages = []
    for offset in range(0, len(rows), 20):
        items = rows[offset:offset + 20]
        sourced = sorted({row["conversationId"] for row in items if row["conversationKind"] == "group"})
        pages.append({"items": items, "localGroups": sourced})
    return pages or [{"items": []}]


def _verified_rows(pages, peer, allowed):
    checks = {}
    for page in pages:
        items = page["items"]
        if not isinstance(items, list) or len(items) > 20:
            raise HandoffError("invalid page")
        sourced = page.get("localGroups", [])
        if (not isinstance(sourced, list) or len(sourced) > len(items)
                or any(not isinstance(cid, str) or not is_group_id_segment(cid) for cid in sourced)):
            raise HandoffError("invalid group sources")
        for raw in items:
            row = _content(raw)
            if set(raw) != set(_FIELDS) or parse_feed_ref(row["ref"]) != _key(row):
                raise HandoffError("invalid reference")
            if type(row["publishedAtMs"]) is not int or not isinstance(row["tags"], list):
                raise HandoffError("invalid feed row")
            org = row["org"]
            if org is not None:
                if org not in checks:
                    checks[org] = allowed(org, peer)
                if not checks[org]:
                    continue
            if is_group_id_segment(row["conversationId"]):
                if row["conversationKind"] != "group":
                    raise HandoffError("invalid group item")
                row["localGroup"] = row["conversationId"] in sourced
            yield row


@dataclass
class _Read:
    ticket: str
    state: str = "syncing"
    rows: tuple = ()
    expires: float = 0
    stamp: str | None = None


def _submit(work):
    threading.Thread(target=work, name="feed-device-read", daemon=True).start()


class FeedReads:
    def __init__(self, app, channel, *, allowed, submit=_submit):
        self.app = app
        self.channel = channel
        self.allowed = allowed
        self.schedule_feed_read = submit
        self.lock = threading.Lock()
        self.current = None
        self.closed = False
        self.timer = None

    def close(self):
        with self.lock:
            self.closed = True
            self.current = None
            if self.timer:
                self.timer.cancel()
                self.timer = None

    def _expire(self, job):
        with self.lock:
            if self.current is job:
                self.current = None
                self.timer = None

    def _worker(self, job):
        rows = []
        state = "complete"
        stamp = None
        try:
            peers = self.channel.peers()
            stamp = self.channel.stamp()
        except _UNAVAILABLE:
            state = "unpaired"
            peers = ()
        for peer in peers:
            if self.current is not job or time.monotonic() >= job.expires:
                state = "partial"
                break
            try:
                received = list(_verified_rows(self.channel.pull(peer), peer, self.allowed))
                if len(rows) + len(received) > _MAX_ITEMS:
                    raise HandoffError("combined feed too large")
                rows.extend(received)
            except (*_UNAVAILABLE, ValueError, TypeError, KeyError):
                state = "partial"
        with self.lock:
            if self.current is job and not self.closed:
                job.rows, job.stamp, job.state = tuple(rows), stamp, state

    def request(self, ticket):
        with self.lock:
            if self.closed:
                return _Read("closed", "partial")
            job = self.current
            if job and job.expires > time.monotonic() and (ticket == job.ticket or job.state == "syncing"):
                start = False
            else:
                job = _Read(secrets.token_hex(16), expires=time.monotonic() + 25)
                self.current = job
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(25, self._expire, (job,))
                self.timer.daemon = True
                self.timer.start()
                start = True
        if start:
            self.schedule_feed_read(lambda: self._worker(job))
        with self.lock:
            snapshot = _Read(job.ticket, job.state, job.rows, job.expires, job.stamp)
        if snapshot.stamp is not None:
            try:
                if self.channel.stamp() == snapshot.stamp and self.current is job:
                    return snapshot
            except _UNAVAILABLE:
                pass
            self._expire(job)
            return _Read(job.ticket, "partial")
        return snapshot


def _merge(service, local, read, reader):
    result = {k: {"remoteOnly": False, **item} for k, item in local.items()}
    conflicts = set()
    local_views = {}
    for source in read.rows:
        row = _content(source)
        key = _key(row)
        if key in conflicts:
            continue
        existing = result.get(key)
        if existing is not None:
            if existing.get("remoteSource") == "group":
                if _content(existing) != row:
                    conflicts.add(key)
                continue
            if _content(existing) != row:
                conflicts.add(key)
                del result[key]
            continue
        cid, bid = key
        if is_group_id_segment(cid):
            from mobe.core.app.application.messaging.inbox_surface.groups import has_remote_membership

            if not source.get("localGroup") or has_remote_membership(service._app, cid):
                conflicts.add(key)
                continue
        if service._blocks.doc_version(cid) is not None:
            if cid not in local_views:
                try:
                    view, _ = service._load_conversation(cid, reader=reader)
                except DaemonRequestError as exc:
                    if exc.code not in (ipc_errors.CONVERSATION_NOT_FOUND, ipc_errors.CONVERSATION_NOT_MEMBER):
                        raise
                    view = None
                local_views[cid] = view
            view = local_views[cid]
            if view is None or view.remote_group or view.org != row["org"] or any(
                (item.get("blockId") or item.get("messageId")) == bid for item in view.entries
            ):
                continue
        result[key] = {**row, "canReply": False, "canUnpublish": False, "remoteOnly": True}
    return result, "partial" if conflicts else read.state


def recover(app, params, origin):
    from .handlers import feed_service_for

    caller = app._history_caller("feed.blocks.recover", params, origin)
    uid = app._bound_inbox_uid()
    if (not uid or caller.via != "operator" or caller.subject != canonical_user_uri(uid)
            or any(k in params for k in ("actor", "sessionRef"))):
        raise DaemonRequestError(ipc_errors.CALLER_NOT_AUTHORIZED, "owner feed reads require the bound user")
    service = feed_service_for(app)
    identity = {"from": caller.subject}
    filters = {k: params.get(k) for k in ("org", "tag", "conversationId", "blockId")}
    if filters["blockId"] and not filters["conversationId"]:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "blockId needs conversationId")
    reader = service._authenticate("feed.blocks.list", identity, origin)
    if filters["org"] and filters["org"] not in reader.joined:
        from .service import _org_not_joined

        raise _org_not_joined(filters["org"])
    reads = getattr(getattr(app, "_owner_device_endpoint", None), "feed_reads", None)
    read = reads.request(params.get("ticket")) if reads else _Read("local", "unpaired")
    local, partial, admissions = _local(service, identity, origin)
    result, state = _merge(service, local, read, reader)
    if partial and state != "syncing":
        state = "partial"
    rows = [
        row for row in result.values()
        if all(value is None or (value in row["tags"] if name == "tag" else row[name] == value)
               for name, value in filters.items())
    ]
    rows.sort(key=lambda row: (-row["publishedAtMs"], *_key(row)))
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    scope = {"viewer": caller.subject, "ticket": read.ticket, "filters": filters, "digest": digest,
             "admissions": admissions}
    pos = 0
    if params.get("cursor"):
        pos = decode_cursor(params["cursor"], scope=scope).get("offset")
        if type(pos) is not int or not 0 <= pos < len(rows):
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid recovery position")
    end = pos + min(max(int(params.get("limit", 20)), 1), 100)
    cursor = encode_cursor({**scope, "offset": end}) if end < len(rows) else None
    return {"items": rows[pos:end], "total": len(rows) if state == "complete" else None,
            "state": state, "ticket": read.ticket, "nextCursor": cursor}
