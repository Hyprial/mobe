"""Serve only live group grants. Peers keep short-lived projections, never a second authority.

An agent's entry is taken only from the route that serves that agent now. Both routes then
have the same pin, or the same two seats when only one of them is in the pair form.
"""

from __future__ import annotations

from dataclasses import replace
from urllib.parse import quote
import hashlib
import json
import re
import threading
import time

from mobe.core.domain.messaging.interface import (
    ENTRY_MAX_BYTES, EVENT_CREATED, GroupEntry, GroupLog, GroupRead, MEMBER_USER,
    RecordOutcomeUnknown, RecordUnavailable, fold_group, ordered,
)
from mobe.core.runtime.ports import StorageError
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, message_limits, parse_agent_uri

from ....subscription import notify_history, notify_publication
from ..requests import EVENT_MEMBER_ADDED, EVENT_MEMBER_REMOVED
from . import seats
from .channel import FAILURES, GroupChannel, PostTooLarge
from .publication import projection
from .publication.sync import PublicationSync


def _owner(app):
    return canonical_user_uri(app.owner)


def _admitted(read, route, *, receiving=False):
    destination = route.local if receiving else route.peer
    if not seats.authority_matches(read, route, receiving=receiving):
        return {}
    joins = dict(read.state.join_ids)
    result = {}
    for item in read.entries:
        grant = item.system
        if not grant or not grant.member or not grant.seat or item.entry_id != joins.get(grant.member_id):
            continue
        if grant.scope != seats.scope(route) or grant.seat != seats.binding(route):
            continue
        member = grant.member
        if member.kind == MEMBER_USER:
            if member.member_id != canonical_user_uri(destination["owner"]):
                continue
        elif parse_agent_uri(member.address or "") != (
            destination["owner"], destination["deviceId"], member.member_id
        ):
            continue
        result[member.member_id] = item.entry_id
    return result


def _project(read, route):
    allowed = _admitted(read, route)
    if not allowed:
        return None
    return [row.to_line() for row in projection.project(read, allowed)]


def _removal(read, route):
    if read.pending or not seats.authority_matches(read, route):
        return None
    member = canonical_user_uri(route.peer["owner"])
    entry_id = dict(read.state.departures).get(member)
    entry = next((row for row in read.entries if row.entry_id == entry_id), None)
    if entry is None or entry.system.event != EVENT_MEMBER_REMOVED:
        return None
    joins = [row for row in read.entries if row.system and row.system.event == EVENT_MEMBER_ADDED
             and row.system.member_id == member]
    if not joins or max(joins, key=lambda row: row.order).system.scope != seats.scope(route):
        return None
    return entry


def _snapshot_entry(line):
    """Read one snapshot line; text that cannot be written as UTF-8 is shown as its escape."""
    entry = GroupEntry.from_line(line) if isinstance(line, str) else None
    if entry is None or "\\ud" not in line.lower():
        return entry
    text = json.dumps(json.loads(entry.to_line()), ensure_ascii=False)
    return GroupEntry.from_line(re.sub("[\ud800-\udfff]", lambda found: f"\\\\u{ord(found[0]):04x}", text))


def _log_overlong(app, event, found):
    app._log("warn", "conversations", event, field=found.field, size=found.size, limit=found.limit)


def _snapshot(app, route, cid, lines, logged=None):
    from ..messages import overlong_entry

    logged = set() if logged is None else logged
    if not isinstance(lines, list) or not lines or not seats.owns(app, route, route.peer["owner"]):
        return None
    received = []
    for line in lines:
        entry = _snapshot_entry(line)
        if entry is None or entry.conversation_id != cid or len(line.encode()) > ENTRY_MAX_BYTES:
            return None
        received.append((line, entry))
    everything = ordered(entry for _, entry in received)
    if (len(everything) != len(received) or not everything[0].system
            or everything[0].system.event != EVENT_CREATED):
        return None
    joins = frozenset(
        entry.entry_id for entry in everything
        if entry.system and entry.system.event in (EVENT_CREATED, EVENT_MEMBER_ADDED)
    )
    entries, left_out = [], []
    for line, entry in received:
        found = overlong_entry(entry, joins)
        if found is not None:
            if (cid, line) not in logged:
                if len(logged) >= 1024:
                    logged.clear()
                logged.add((cid, line))
                _log_overlong(
                    app, "group.system_entry_over_limit" if entry.system else "group.snapshot_entry_skipped", found
                )
            if not entry.system:
                left_out.append(entry.order)
                continue
        entries.append(entry)
    rows = ordered(entries)
    read = GroupRead(
        rows, False, state=fold_group(rows), received_order=everything[-1].order, left_out=tuple(left_out),
    )
    allowed = _admitted(read, route, receiving=True)
    if not allowed:
        return None
    for member in read.state.members:
        if member.manager and member.member_id != read.state.created_by:
            return None
        if member.kind == MEMBER_USER:
            if member.member_id == _owner(app) and member.member_id not in allowed:
                return None
        else:
            parsed = parse_agent_uri(member.address or "")
            if not parsed or parsed[2] != member.member_id:
                return None
            on_this_device = parsed[:2] == (app.owner, app.node_id)
            if on_this_device and member.member_id not in allowed:
                return None
            if not on_this_device and app.agents.get(member.member_id) is not None:
                return None
    for row in read.entries:
        if row.system:
            continue
        sender = read.state.member(row.sender)
        if sender and row.from_address != (sender.address or sender.member_id):
            return None
        if (sender and sender.member_id in allowed and row.created_at_ms >= sender.joined_at_ms
                and row.sender_join != allowed[sender.member_id]):
            return None
    return replace(read, projected_joins=tuple(allowed.items()))


class GroupExchange:
    def __init__(self, direct, local):
        from .leave.sync import DepartureRounds
        from .removal import Notices

        self.app = direct.app
        self.local = local
        self.channel = GroupChannel(direct, self.receive)
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.lock = threading.RLock()
        self.views = {}
        self.publications = PublicationSync(self)
        self.sent = {}
        self.facts = threading.Lock()
        self.departures = DepartureRounds(self.changed.set, self.current)
        self.notices = Notices()
        self.logged = set()
        self.worker = threading.Thread(target=self._run, name="mobe-group-share", daemon=True)
        self.reconnects = {}
        self.stop_online = None
        observe = getattr(getattr(self.app, "_directory", None), "observe_actor_online", None)
        if callable(observe):
            try:
                self.stop_online = observe(self._peer_online)
            except RuntimeError as error:
                self._delayed(type(error).__name__)

    def _peer_online(self, transition):
        """Invalidate the old connection before scheduling a new authenticated read."""
        version = (transition.generation, transition.sequence)
        with self.lock:
            previous = self.reconnects.get(transition.actor)
            if previous is None or previous >= version or self.stop.is_set():
                return
            self.reconnects[transition.actor] = version
            affected = [cid for cid, (_, route, _) in self.views.items() if route.peer["deviceId"] == transition.actor]
            for cid in affected:
                self.publications.invalidate(cid)
        for cid in affected:
            notify_publication(self.app, cid)
        self.changed.set()

    def close(self):
        self.stop.set()
        self.changed.set()
        if self.stop_online is not None:
            self.stop_online()
        with self.lock:
            removed = tuple(self.views)
            self.views.clear()
            self.publications.by_group.clear()
            self.publications.inactive.clear()
        for cid in removed:
            notify_history(self.app, cid, reset=True, membership=True)
        self.channel.close()
        if self.worker.is_alive():
            self.worker.join(timeout=5)

    def _run(self):
        while not self.stop.is_set():
            try:
                self.sync()
            except FAILURES as error:
                self._delayed(type(error).__name__)
            self.changed.wait(5)
            self.changed.clear()

    def _delayed(self, reason):
        self.app._log("warn", "conversations", "group.sync_delayed", errorType=reason)

    def _prune_views(self):
        for cid, view in self.current().items():
            try:
                if self.channel.direct._current(view[1]):
                    continue
            except FAILURES as error:
                self._delayed(type(error).__name__)
            with self.lock:
                if self.views.get(cid) is not view:
                    continue
                del self.views[cid]
                self.publications.suspend(cid)
            notify_history(self.app, cid, reset=True, membership=True)

    def sync(self):
        self._prune_views()
        if not self.stop.is_set():
            try:
                self.departures.one(self)
            except FAILURES as error:
                self._delayed(type(error).__name__)
        self._sync_owned()
        if not self.stop.is_set():
            self.publications.sync()

    def _sync_owned(self):
        log = self.local()
        groups = []
        for cid in log.groups():
            if self.stop.is_set():
                return
            try:
                read = log.read_status(cid)
                if any(row.system and row.system.seat for row in read.entries):
                    groups.append((cid, read))
            except FAILURES as error:
                self._delayed(type(error).__name__)
        if not groups:
            return
        active = {}
        self.notices.start_round()
        for route in seats.routes_for(self.app):
            if self.stop.is_set():
                return
            try:
                pin = route.pin
                active[pin] = route.peer["deviceId"]
                if not seats.owns(self.app, route, self.app.owner):
                    continue
            except FAILURES as error:
                self._delayed(type(error).__name__)
                continue
            for cid, read in groups:
                if self.stop.is_set():
                    return
                try:
                    self._sync_group(route, pin, cid, read)
                except FAILURES as error:
                    self._delayed(type(error).__name__)
        self.sent = {key: data for key, data in self.sent.items() if key[1] in active}
        self.notices.keep(active)
        shared = {active[pin] for _, pin in self.sent}
        with self.lock:
            shared.update(route.peer["deviceId"] for _, route, _ in self.views.values())
            self.reconnects = {device: version for device, version in self.reconnects.items() if device in shared}

    def _sync_group(self, route, pin, cid, read):
        key = (cid, pin)
        data = _project(read, route)
        if not data:
            from .removal import departure_notice

            entry = _removal(read, route)
            payload = ({"entryId": entry.entry_id, "createdAtMs": entry.created_at_ms}
                       if entry else departure_notice(read, route))
            if payload is None:
                self.notices.forget(key)
            elif self.notices.wanted(key, payload["entryId"], shared=key in self.sent):
                if self.channel.send(route, cid, "removed" if entry else "left", payload):
                    self.notices.confirm(key)
                    self.sent.pop(key, None)
                    return
            elif self.notices.confirmed(key):
                return
            if key in self.sent and not read.pending:
                if self.channel.send(route, cid, "withdraw", []):
                    del self.sent[key]
                else:
                    self._delayed("WithdrawUnconfirmed")
            return
        self.notices.forget(key)
        with self.lock:
            connection = self.reconnects.setdefault(route.peer["deviceId"], (-1, -1))
        revisions = tuple(sorted(
            (key, state.updated_at_ms, read.overlays.edits[key].edited_at_ms if key in read.overlays.edits else None)
            for key, state in read.overlays.publishes.items()
        ))
        signature = hashlib.sha256("".join(data).encode()).digest(), connection, revisions
        previous, stamp = self.sent.get(key, (None, 0))
        if previous == signature and time.monotonic() - stamp < 20:
            return
        if self.channel.send(route, cid, "snapshot", data):
            self.sent[key] = signature, time.monotonic()
        else:
            self._delayed("SnapshotUnconfirmed")

    def current(self):
        with self.lock:
            now = time.monotonic()
            expired = [cid for cid, view in self.views.items() if now - view[0] >= 60]
            for cid in expired:
                del self.views[cid]
                self.publications.suspend(cid)
            hidden = self.publications.expire(now)
            views = dict(self.views)
        for cid in hidden:
            notify_publication(self.app, cid)
        for cid in expired:
            notify_history(self.app, cid, reset=True, membership=True)
        return views

    def receive(self, route, cid, action, data):
        from ..delivery import deliver_written
        from . import removal

        if self.stop.is_set():
            return False
        if action in ("leave-check", "leave"):
            from . import leave

            return leave.receive(self, route, cid, action, data)
        if action == "snapshot-v2":
            if not seats.owns(self.app, route, self.app.owner):
                return False
            read = self.local().read_status(cid)
            return projection.result(self.app, read, route, _admitted(read, route), data)
        if action == "application":
            if not seats.owns(self.app, route, self.app.owner):
                return False
            from . import authority

            return authority.receive(self, route, cid, data)
        if action == "post":
            return self._accept(route, cid, data)
        if action in ("removed", "left"):
            if cid in self.local().groups():
                return False
            entry_id = data.get("entryId") if isinstance(data, dict) else None
            found = message_limits.overlong_field(ids={"entryId": entry_id})
            if found is not None:
                _log_overlong(self.app, "group.removal_refused", found)
                return False
            with self.facts:
                accept = removal.accept_removed if action == "removed" else removal.accept_departure
                accepted = accept(self.app, route, cid, data)
                with self.lock:
                    old = self.views.get(cid)
                    gone = accepted is not False and old is not None and old[1].pin == route.pin
                    if gone and action == "left":
                        readers = dict(old[2].projected_joins or ())
                        gone = readers == {_owner(self.app): data.get("joinId")}
                    if gone:
                        del self.views[cid]
                        self.publications.forget(cid)
                    elif accepted and old is None:
                        self.publications.forget(cid)
            if accepted or gone:
                notify_history(self.app, cid, reset=True, membership=True)
                if (hub := getattr(self.app, "_subscriptions", None)) is not None:
                    hub.groups_changed()
            return accepted is not False
        if action == "withdraw":
            with self.lock:
                old = self.views.get(cid)
                if not old or old[1].pin != route.pin:
                    return False
                del self.views[cid]
                self.publications.suspend(cid)
            notify_history(self.app, cid, reset=True, membership=True)
            return True
        if action != "snapshot" or cid in self.local().groups():
            return False
        read = _snapshot(self.app, route, cid, data, self.logged)
        if read is None:
            return False
        replaces = removal.other_device(self.app, route, cid)
        if replaces is not None and not self.channel.direct._current(route):
            return False
        with self.facts:
            with self.lock:
                old = self.views.get(cid)
            if old and (seats.binding(old[1]) != seats.binding(route)
                        or old[2].newest_order > read.newest_order):
                return False
            accepted = removal.accept_snapshot(self.app, route, cid, read, replaces)
            if not accepted:
                return False
            with self.lock:
                if self.stop.is_set():
                    return False
                self.views[cid] = time.monotonic(), route, read
                self.reconnects.setdefault(route.peer["deviceId"], (-1, -1))
                hidden = self.publications.received(cid, route, read)
        if hidden:
            notify_publication(self.app, cid)
        if accepted is removal.ACCESS_RESTORED:
            from .leave.progress import notify

            notify(self.app, cid)
        elif old is None or old[2] != read:
            notify_history(self.app, cid, reset=True, membership=True)
        known = set() if old is None else {row.entry_id for row in old[2].entries}
        for row in read.entries:
            if not row.system and row.entry_id not in known:
                deliver_written(self.app, row, read.state, projection=read)
        return True

    def _accept(self, route, cid, data):
        from ..messages import _mentions, _message, append_message

        if (not seats.owns(self.app, route, self.app.owner) or not isinstance(data, dict)
                or not isinstance(data.get("entry"), str) or not isinstance(data.get("mentions"), list)):
            return False
        if set(data) != {"entry", "join", "mentions"}:
            return False
        entry = GroupEntry.from_line(data["entry"], require_summary=True)
        if (entry is None or entry.system or entry.conversation_id != cid or entry.kind != "message"
                or entry.body_omitted or not entry.body.strip() or len(data["entry"].encode()) > ENTRY_MAX_BYTES):
            return False
        from ..messages import overlong_entry

        log = self.local()
        read = log.read_status(cid)
        joins = {join for _, join in read.state.join_ids}
        mentioned = data["mentions"] if isinstance(data["mentions"], list) else []
        found = overlong_entry(entry, joins) or message_limits.overlong_field(ids={
            "join": None if data["join"] in tuple(joins) else data["join"],
            "mentionJoins": [join for join in mentioned if join not in tuple(joins)],
        })
        if found is not None:
            _log_overlong(self.app, "group.post_refused", found)
            return False
        allowed = _admitted(read, route)
        if (entry.sender not in allowed or data["join"] != allowed[entry.sender]
                or entry.sender_join or entry.mention_joins or entry.operation_key_sha256):
            return False
        author = read.state.member(entry.sender)
        if author.kind == MEMBER_USER:
            if entry.from_address not in (author.member_id, canonical_user_uri(route.peer["uid"])):
                return False
        else:
            if entry.from_address != author.address:
                return False
            _, live = seats.resolve(self.app, "org/" + quote(route.org, safe="") + "/" + author.address, read)
            if not (live.pin == route.pin or bool(live.view.get("pair")) != bool(route.view.get("pair"))
                    and live.seat_pin == route.seat_pin):
                return False
        stored = next((row for row in read.entries if row.entry_id == entry.entry_id), None)
        if stored:
            return (stored.sender == entry.sender and stored.sender_join == data["join"]
                    and stored.body == entry.body and stored.mentions == entry.mentions
                    and stored.mention_joins == tuple(data["mentions"]) and stored.reply_to == entry.reply_to)
        mentions = _mentions(list(entry.mentions), read.state)
        if data["mentions"] != [dict(read.state.join_ids)[mid] for mid in mentions]:
            return False
        reply = None
        if entry.reply_to:
            reply = next((r for r in read.entries if r.entry_id == entry.reply_to.message_id and not r.system), None)
            if not reply or reply.created_at_ms < author.joined_at_ms:
                return False
        confirmed = _message(
            self.app, read, group_id=cid, entry_id=entry.entry_id,
            author=entry.sender, sender=author.address or author.member_id,
            text=entry.body.decode(), summary=entry.summary, reply_to=reply, mentions=mentions,
        )
        written = append_message(self.app, log, confirmed)
        self.changed.set()
        return (written.sender == entry.sender and written.body == entry.body
                and written.sender_join == confirmed.sender_join and written.mention_joins == confirmed.mention_joins
                and written.mentions == confirmed.mentions and written.reply_to == confirmed.reply_to)


class SharedLog(GroupLog):
    def __init__(self, placement, exchange, *, on_commit=None):
        super().__init__(placement=placement, on_commit=on_commit)
        self.exchange = exchange
        self.departures = getattr(exchange, "departures", None)

    def groups(self):
        return tuple(sorted(set(super().groups()) | set(self.exchange.current())))

    def read_status(self, group_id):
        from .leave import store

        read = super().read_status(group_id)
        if read.pending or read.state.created_by is not None:
            return read
        for _ in range(2):
            remote = self.exchange.current().get(group_id)
            if remote is None:
                return read
            stamp, _, view = remote
            try:
                allowed = self.exchange.publications.allowed(group_id, remote)
            except store.Unavailable as error:
                raise RecordUnavailable("group-membership-store") from error
            except (StorageError, *FAILURES) as error:
                raise RecordUnavailable("group-route") from error
            with self.exchange.lock:
                if self.exchange.views.get(group_id) is not remote or time.monotonic() - stamp >= 60:
                    continue
            if allowed is None:
                raise RecordUnavailable("group-route")
            if not allowed:
                return read
            return view if allowed == view.projected_joins else replace(view, projected_joins=allowed)
        raise RecordUnavailable("group-snapshot-replaced")

    def append(self, group_id, entries, *, feed_block_id=None, member_snapshot=None):
        remote = self.exchange.current().get(group_id)
        if remote is None:
            if not super().read_status(group_id).state.created_by and not any(
                item.system and item.system.event == EVENT_CREATED for item in entries
            ):
                raise RecordUnavailable("missing-group-root")
            result = super().append(group_id, entries, feed_block_id=feed_block_id, member_snapshot=member_snapshot)
            if member_snapshot is None or result:
                self.exchange.changed.set()
            return result
        _, route, read = remote
        if len(entries) != 1 or entries[0].system or feed_block_id or member_snapshot is not None:
            raise RecordUnavailable("unsupported-remote-group-operation")
        item = entries[0]
        allowed = _admitted(read, route, receiving=True)
        if item.sender not in allowed:
            raise self.MembershipChanged
        self.require_post_membership(item, read.state)
        wire_entry = replace(item, sender_join=None, mention_joins=())
        data = {"entry": wire_entry.to_line(), "join": item.sender_join, "mentions": list(item.mention_joins)}
        from .leave import store

        try:
            current = self.exchange.channel.direct._current(route)
            if (item.sender == _owner(self.exchange.app)
                    and store.blocked(self.exchange.app, group_id, item.sender_join)):
                raise self.MembershipChanged
            if current and self.exchange.channel.send(
                route, group_id, "post", data, unknown_on_missing=True
            ):
                return {item.entry_id: item}
        except PostTooLarge:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "the message is too long for the remote group; shorten it"
            ) from None
        except RecordOutcomeUnknown:
            raise
        except FAILURES:
            pass
        raise RecordUnavailable("remote-group-not-confirmed")
