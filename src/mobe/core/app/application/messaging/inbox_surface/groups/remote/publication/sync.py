"""Reader-specific publication state. Its lifetime is independent of group heartbeat renewals."""

from bisect import bisect_right
from dataclasses import dataclass, field, replace
import time
from typing import Any
from uuid import uuid4

from mobe.core.runtime.ports import StorageError
from mobe.kernel import canonical_user_uri, parse_agent_uri

from .....subscription import notify_publication
from .. import seats
from ..channel import FAILURES
from ..leave import store
from . import projection


@dataclass
class Confirmation:
    scope: dict
    records: dict[str, Any] = field(default_factory=dict)
    epoch: str = ""
    confirmed: float | None = None
    due: float = 0
    querying: bool = False
    version: str = ""
    retrying: bool = False

    def hide(self):
        changed = self.confirmed is not None
        self.confirmed = None
        return changed

    def install(self, records, now):
        if records is None or any(key not in records or not records[key].succeeds(old)
                                  for key, old in self.records.items()):
            return self.hide()
        changed = self.confirmed is None or records != self.records
        if changed:
            self.version = uuid4().hex
        self.records = records
        self.confirmed = now
        self.due = now + 20
        self.retrying = False
        return changed


class PublicationSync:
    """Use the exchange lock for state only. Roster reads and network queries run outside it."""

    def __init__(self, exchange):
        self.exchange = exchange
        self.by_group = {}
        self.inactive = {}
        self.last_probe = None

    def forget(self, cid):
        self.by_group.pop(cid, None)
        self.inactive.pop(cid, None)

    def suspend(self, cid):
        """Keep each admission's revision floor until replacement, departure or shutdown."""
        readers = self.by_group.pop(cid, {})
        retained = {key: Confirmation(item.scope, item.records, item.epoch)
                    for key, item in readers.items() if item.records}
        if retained:
            self.inactive[cid] = retained

    def invalidate(self, cid, reader=None):
        """Fence responses in flight without losing this admission's revision history."""
        changed = False
        with self.exchange.lock:
            current = self.by_group.get(cid, {})
            for key, item in current.items():
                if reader is None or key == reader:
                    changed |= item.confirmed is not None
                    current[key] = Confirmation(item.scope, item.records, item.epoch)
        return changed

    def revoke(self, cid, view, reader=None):
        exchange = self.exchange
        with exchange.lock:
            if exchange.views.get(cid) is not view or not self.invalidate(cid, reader):
                return
        exchange.changed.set()
        notify_publication(exchange.app, cid)

    def received(self, cid, route, read):
        previous = self.by_group.get(cid) or self.inactive.pop(cid, {})
        epoch = projection.epoch(read, route)
        current = {}
        changed = False
        for reader, join in read.projected_joins or ():
            scope = projection.request(read, route, reader, join)
            item = previous.get(reader)
            if item is None or item.epoch != epoch:
                item = Confirmation(scope, epoch=epoch)
            elif item.scope != scope:
                same_admission = {**item.scope, 'routePin': route.pin} == scope
                item = Confirmation(scope, item.records if same_admission else {}, epoch)
            else:
                item.due = 0
                matches = read.publication_overlays(item.records).publishes
                if len(matches) != len(item.records):
                    changed |= item.hide()
            current[reader] = item
        self.by_group[cid] = current
        self.exchange.changed.set()
        return changed or any(item.confirmed is not None and current.get(key) is not item
                              for key, item in previous.items())

    def expire(self, now):
        expired = set()
        for cid, readers in self.by_group.items():
            for item in readers.values():
                if item.confirmed is not None and now - item.confirmed >= 60:
                    item.hide()
                    expired.add(cid)
        return expired

    def current_route(self, route, read):
        app = self.exchange.app
        return (route.local.get("owner") == app.owner and route.local.get("deviceId") == app.node_id
                and read.member_scope == seats.scope(route) and seats.authority_matches(read, route, receiving=True)
                and self.exchange.channel.direct._current(route) and seats.owns(app, route, route.peer["owner"]))

    def current_member(self, cid, read, reader, join):
        app = self.exchange.app
        if not join or dict(read.state.join_ids).get(reader) != join:
            return False
        if reader == canonical_user_uri(app.owner):
            return not store.blocked(app, cid, join)
        member = read.state.member(reader)
        agent = app.agents.get(reader)
        return bool(member and agent and str(agent.uri) == member.address
                    and parse_agent_uri(member.address or "") == (app.owner, app.node_id, reader))

    def _directory(self, route):
        app = self.exchange.app
        placement = getattr(app, "_conversation_placement", None)
        if placement is None or route.local["uid"] != app.trusted_owner_uid():
            return False
        directory = placement.org_spaces().get(route.org)
        return directory is not None and directory.space_id == route.view["spaceId"]

    def allowed(self, cid, view):
        _, route, read = view
        try:
            if not self.current_route(route, read):
                self.revoke(cid, view)
                return None
            allowed = []
            for reader, join in read.projected_joins or ():
                if self.current_member(cid, read, reader, join):
                    allowed.append((reader, join))
                else:
                    self.revoke(cid, view, reader)
            return tuple(allowed)
        except (StorageError, *FAILURES):
            self.revoke(cid, view)
            raise

    def _placed(self, cid, view):
        try:
            if self._directory(view[1]):
                return True
        except (StorageError, *FAILURES):
            pass
        self.revoke(cid, view)
        return False

    def _current(self, cid, view, reader):
        return reader in dict(self.allowed(cid, view) or ()) and self._placed(cid, view)

    def sync(self):
        """Reserve up to one history round and leave time to renew after a view change."""
        exchange = self.exchange
        views = exchange.current()
        keys = sorted((cid, reader) for cid, view in views.items() for reader, _ in view[2].projected_joins or ())
        start = bisect_right(keys, self.last_probe) if self.last_probe else 0
        now = time.monotonic()
        deadline = now + 5
        with exchange.lock:
            renewals = {}
            for cid, readers in self.by_group.items():
                for reader, item in readers.items():
                    if item.confirmed is not None and not item.retrying and now - item.confirmed >= 20:
                        renewals[cid, reader] = item.confirmed
        ordered = keys[start:] + keys[:start]
        ordered.sort(key=lambda key: renewals.get(key, now))
        renewal_timeout = 5.0
        if renewals:
            remaining = min(renewals.values()) + 60 - now
            reserve = min(5.0, remaining / 2)
            renewal_timeout = min(5.0, max(0.1, (remaining - reserve) / len(renewals)))
        replaced = False
        for cid, reader in ordered:
            if exchange.stop.is_set() or time.monotonic() >= deadline:
                if (cid, reader) in renewals:
                    exchange.changed.set()
                break
            renewing = (cid, reader) in renewals
            if not renewing:
                if replaced:
                    break
                self.last_probe = cid, reader
            try:
                if self._probe(cid, views[cid], reader, renewal_timeout if renewing else 5.0) and renewing:
                    replaced = True
            except (StorageError, *FAILURES) as error:
                exchange._delayed(type(error).__name__)
        if time.monotonic() >= deadline:
            exchange.current()

    def _probe(self, cid, view, reader, timeout):
        """Report a superseded response so its renewal precedes ordinary retries."""
        exchange = self.exchange
        _, route, read = view
        with exchange.lock:
            item = self.by_group.get(cid, {}).get(reader)
            if (exchange.views.get(cid) is not view or item is None or item.querying
                    or time.monotonic() < item.due):
                return
            item.querying = True
            item.retrying = True
            item.due = time.monotonic() + 5
        try:
            if not self._current(cid, view, reader):
                return
            reply = exchange.channel.send(route, cid, 'snapshot-v2', item.scope, timeout=timeout)
            if not self._current(cid, view, reader) or not reply:
                return
            records = projection.verify(read, route, item.scope, reply)
            with exchange.lock:
                if self.by_group.get(cid, {}).get(reader) is not item or exchange.stop.is_set():
                    return
                if exchange.views.get(cid) is not view:
                    if records is None:
                        return
                    item.retrying = False
                    item.due = 0
                    exchange.changed.set()
                    return True
                if time.monotonic() - view[0] >= 60:
                    return
                changed = item.install(records, time.monotonic())
            if changed:
                notify_publication(exchange.app, cid)
        finally:
            with exchange.lock:
                item.querying = False

    def for_reader(self, cid, read, reader):
        """The shared log has checked membership. Refuse a view replaced during that read."""
        exchange = self.exchange
        with exchange.lock:
            view = exchange.views.get(cid)
            if not view or view[2].entries is not read.entries or time.monotonic() - view[0] >= 60:
                return None
            item = self.by_group.get(cid, {}).get(reader)
            if item is None or (item.confirmed is None and not item.querying):
                return read
        current = self._placed(cid, view)
        with exchange.lock:
            now = time.monotonic()
            if exchange.views.get(cid) is not view or now - view[0] >= 60:
                return None
            if (not current or item.confirmed is None or now - item.confirmed >= 60
                    or self.by_group.get(cid, {}).get(reader) is not item):
                return read
            records = item.records
            origin = view[1].org, item.version
        return replace(read, overlays=read.publication_overlays(records), publication_origin=origin)
