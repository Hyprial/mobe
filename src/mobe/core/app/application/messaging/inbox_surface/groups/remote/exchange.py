# Decisions (slice #1667, design group-share-incremental §2.3, §2.5):
# - A wake reads the groups that the shared index reports as changed, and
#   projects a group for a route only when its record or the route changed, or
#   the resend is due.  ``settled`` holds that pair for each group and device;
#   a refused or failed send leaves it unset, so the next wake tries again.
# - The pin leaves out the authority device and the owners, so ``_identity``
#   adds everything else a projection takes from a route.
# - A group whose read failed stays in ``due`` and is not sent in that wake,
#   like before; its cursor did not move.
# - The check every ``CHECK_SECONDS`` reads whole documents.  A commit that
#   lands during it moves the counter, and the group waits for the next one.
#   It also sets which groups are shared: a listed group takes the record it
#   verified, an unlisted one stops without a withdraw, as the old share did.
#   A difference is a miss only when no notice since the last wake names it.
# - A repair never waits for the reason of a difference: a current record that
#   differs from the full read is rebuilt at once.  The homes, looked up at
#   that moment, decide only whether it counts: unchanged, a confirmed miss;
#   changed (a join confirmed during the check), repaired and not counted.  A
#   confirmed miss stays confirmed; only a notice naming the group clears it.
#   A failed lookup is a failure of that group's check.  At the end a notice
#   for everything or changed homes clear only the other differences, those of
#   the shared set; a failed lookup there is logged and clears them too.
# - A short read failure keeps the resend of the record in hand.  A group the
#   check cannot read is not sent from that wake on, so the peer's view lapses
#   as with the old share; only a whole read that succeeds lets it out again.
#   A failed listing sends nothing and is tried again at the next wake.
# - Each listing retires what the index holds of other groups, and ``settled``
#   follows ``shared`` also in a wake with nothing to send.
"""Serve only live group grants. Peers keep short-lived projections, never a second authority."""

from __future__ import annotations

from dataclasses import replace
from urllib.parse import quote
import hashlib
import json
import re
import threading
import time

from mobe.core.domain.messaging.interface import (
    ENTRY_MAX_BYTES, EVENT_CREATED, GroupEntry, GroupLog, GroupRead, MEMBER_USER, RecordOutcomeUnknown, RecordUnavailable,
    fold_group, has_seat, ordered,
)
from mobe.kernel import DaemonRequestError, canonical_user_uri, ipc_errors, parse_agent_uri

from ....subscription import notify_history
from . import seats
from .channel import FAILURES, GroupChannel, PostTooLarge

RESEND_SECONDS = 20
CHECK_SECONDS = 300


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
    from ..history import interaction_content

    since = min(read.state.member(mid).joined_at_ms for mid in allowed)
    visible = {item.entry_id for item in read.entries if item.created_at_ms >= since and not item.system}
    lines = []
    for item in read.entries:
        if item.system:
            lines.append(item.to_line())
            continue
        if item.entry_id not in visible:
            continue
        if item.sender == read.state.created_by:
            item = replace(item, from_address=item.sender)
        if item.reply_to and item.reply_to.message_id not in visible:
            item = replace(item, reply_to=replace(item.reply_to, excerpt=""))
        if item.entry_id in read.overlays.edits:
            body = interaction_content(item, read.overlays)["message"].encode()
            item = replace(item, body=body, payload_sha256=hashlib.sha256(body).hexdigest(), summary="")
        lines.append(item.to_line())
    return lines


def _identity(route):
    """Everything a projection takes from a route."""

    return (
        route.pin, seats.scope(route), seats.binding(route), route.view.get("authorityDeviceId"),
        *(row[key] for row in (route.local, route.peer) for key in ("owner", "deviceId")),
    )


def _snapshot_entry(line):
    """Read one snapshot line; text that cannot be written as UTF-8 is shown as its escape."""
    entry = GroupEntry.from_line(line) if isinstance(line, str) else None
    if entry is None or "\\ud" not in line.lower():
        return entry
    text = json.dumps(json.loads(entry.to_line()), ensure_ascii=False)
    return GroupEntry.from_line(re.sub("[\ud800-\udfff]", lambda found: f"\\\\u{ord(found[0]):04x}", text))


def _snapshot(app, route, cid, lines):
    if not isinstance(lines, list) or not lines or not seats.owns(app, route, route.peer["owner"]):
        return None
    entries = []
    for line in lines:
        entry = _snapshot_entry(line)
        if entry is None or entry.conversation_id != cid or len(line.encode()) > ENTRY_MAX_BYTES:
            return None
        entries.append(entry)
    rows = ordered(entries)
    if len(rows) != len(entries) or not rows[0].system or rows[0].system.event != EVENT_CREATED:
        return None
    read = GroupRead(rows, False, state=fold_group(rows))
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
        self.app = direct.app
        self.local = local
        self.channel = GroupChannel(direct, self.receive)
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.lock = threading.RLock()
        self.views = {}
        self.sent = {}
        self.settled = {}
        self.mark = None
        self.due = set()
        self.shared = {}
        self.good = {}
        self.unverified = set()
        self.started = self.checked = time.monotonic()
        self.worker = threading.Thread(target=self._run, name="mobe-group-share", daemon=True)

    def close(self):
        self.stop.set()
        self.changed.set()
        with self.lock:
            removed = tuple(self.views)
            self.views.clear()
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
            notify_history(self.app, cid, reset=True, membership=True)

    def sync(self):
        self._prune_views()
        view = self.local().indexed()
        failed = self._refresh(view)
        if view.incremental and time.monotonic() - self.checked >= CHECK_SECONDS and not self._check(view):
            return
        groups = [(cid, read) for cid, read in sorted(self.shared.items()) if cid not in failed]
        self.settled = {key: done for key, done in self.settled.items() if key[0] in self.shared}
        if self.stop.is_set() or not groups:
            return
        active = set()
        for route in seats.routes_for(self.app):
            if self.stop.is_set():
                return
            try:
                pin = route.pin
                active.add(pin)
                if not seats.owns(self.app, route, self.app.owner):
                    continue
                identity = _identity(route)
            except FAILURES as error:
                self._delayed(type(error).__name__)
                continue
            for cid, read in groups:
                if self.stop.is_set():
                    return
                try:
                    self._sync_group(route, pin, identity, cid, read)
                except FAILURES as error:
                    self._delayed(type(error).__name__)
        self.sent = {key: data for key, data in self.sent.items() if key[1] in active}
        self.settled = {key: done for key, done in self.settled.items() if key[1] in active}

    def _refresh(self, view):
        """Read the groups that changed since the last wake; the ids whose read failed."""

        mark, changed = view.changed(self.mark)
        if changed is None:
            changed = view.groups()
            self.shared = {cid: read for cid, read in self.shared.items() if cid in set(changed)}
            self.due.intersection_update(changed)
            self.unverified.intersection_update(changed)
            view.retire(changed)
        for cid in sorted(self.unverified):
            if self.stop.is_set():
                break
            try:
                record = view.rebuild(cid)
            except FAILURES as error:
                self._delayed(type(error).__name__)
                continue
            self.unverified.discard(cid)
            self._keep(cid, record)
        self.due.update(changed)
        self.mark = mark
        for cid in sorted(self.due):
            if self.stop.is_set():
                break
            try:
                self._keep(cid, view.read(cid))
                self.due.discard(cid)
            except FAILURES as error:
                self._delayed(type(error).__name__)
        return frozenset(self.due)

    def _keep(self, cid, record):
        if record.shared and cid not in self.unverified:
            self.shared[cid] = record.read
        else:
            self.shared.pop(cid, None)

    def _check(self, view):
        """Compare every record and the set of shared groups with a full read that uses no cursor and no key log."""

        try:
            groups = view.groups()
        except FAILURES as error:
            self.app._log("warn", "conversations", "group.share_check_failed", errorType=type(error).__name__)
            return False
        self.checked = time.monotonic()
        listed = set(groups)
        self.good = {cid: at for cid, at in self.good.items() if cid in listed}
        self.unverified.intersection_update(listed)
        view.retire(listed)
        missed, unsure = set(), set()
        for cid in sorted(set(self.shared) - listed):
            del self.shared[cid]
            unsure.add(cid)
        for cid in groups:
            if self.stop.is_set():
                return False
            try:
                record = view.read(cid)
                read = self.local().read_status(cid)
                if view.is_current(cid, record) and (read if has_seat(read) else None) != record.read:
                    record = view.rebuild(cid)
                    if not self._homes_changed(view):
                        missed.add(cid)
                current = self.shared.get(cid)
                if cid not in self.due and current is not record.read and current != record.read:
                    unsure.add(cid)
                self.unverified.discard(cid)
                self._keep(cid, record)
                self.good[cid] = time.monotonic()
            except FAILURES as error:
                self.unverified.add(cid)
                self.shared.pop(cid, None)
                self.app._log("warn", "conversations", "group.share_check_failed", groupId=cid,
                              errorType=type(error).__name__,
                              sinceGoodCheckSeconds=int(time.monotonic() - self.good.get(cid, self.started)))
        _mark, racing = view.changed(self.mark)
        try:
            moved = self._homes_changed(view)
        except FAILURES as error:
            self.app._log("warn", "conversations", "group.share_check_failed", errorType=type(error).__name__)
            moved = True
        if racing is not None:
            missed = (missed | (set() if moved else unsure)) - racing
        for cid in sorted(missed):
            self.app._log("warn", "conversations", "group.share_missed_change", groupId=cid)
        return True

    def _homes_changed(self, view):
        return self.local().indexed().spaces != view.spaces

    def _sync_group(self, route, pin, identity, cid, read):
        key = (cid, pin)
        previous, stamp = self.sent.get(key, (None, 0))
        settled = self.settled.get(key)
        if settled is not None and settled[0] is read and settled[1] == identity and (
            previous is None or time.monotonic() - stamp < RESEND_SECONDS
        ):
            return
        data = _project(read, route)
        if not data:
            if key in self.sent:
                if read.pending:
                    return
                if not self.channel.send(route, cid, "withdraw", []):
                    self._delayed("WithdrawUnconfirmed")
                    return
                del self.sent[key]
            self.settled[key] = read, identity
            return
        signature = hashlib.sha256("".join(data).encode()).digest()
        if previous != signature or time.monotonic() - stamp >= RESEND_SECONDS:
            if not self.channel.send(route, cid, "snapshot", data):
                self._delayed("SnapshotUnconfirmed")
                return
            self.sent[key] = signature, time.monotonic()
        self.settled[key] = read, identity

    def current(self):
        with self.lock:
            now = time.monotonic()
            expired = [cid for cid, view in self.views.items() if now - view[0] >= 60]
            for cid in expired:
                del self.views[cid]
            views = dict(self.views)
        for cid in expired:
            notify_history(self.app, cid, reset=True, membership=True)
        return views

    def receive(self, route, cid, action, data):
        from ..delivery import deliver_written

        if self.stop.is_set():
            return False
        if action == "application":
            if not seats.owns(self.app, route, self.app.owner):
                return False
            from . import authority

            return authority.receive(self, route, cid, data)
        if action == "post":
            return self._accept(route, cid, data)
        if action == "withdraw":
            with self.lock:
                old = self.views.get(cid)
                if not old or old[1].pin != route.pin:
                    return False
                del self.views[cid]
            notify_history(self.app, cid, reset=True, membership=True)
            return True
        if action != "snapshot" or self.local().holds(cid):
            return False
        read = _snapshot(self.app, route, cid, data)
        if read is None:
            return False
        with self.lock:
            old = self.views.get(cid)
            if self.stop.is_set() or (old and (seats.binding(old[1]) != seats.binding(route)
                                              or old[2].entries[-1].order > read.entries[-1].order)):
                return False
            self.views[cid] = time.monotonic(), route, read
        if old is None or old[2] != read:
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
        log = self.local()
        read = log.read_status(cid)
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
            if live.pin != route.pin:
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

    def groups(self):
        return tuple(sorted(set(super().groups()) | set(self.exchange.current())))

    def read_status(self, group_id):
        read = super().read_status(group_id)
        remote = self.exchange.current().get(group_id)
        if remote and not read.pending and read.state.created_by is None:
            return remote[2]
        return read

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
        try:
            if self.exchange.channel.direct._current(route) and self.exchange.channel.send(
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
