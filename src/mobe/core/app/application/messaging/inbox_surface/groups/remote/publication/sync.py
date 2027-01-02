"""Reader-specific publication state. Its lifetime is independent of group heartbeat renewals."""

from dataclasses import dataclass, field, replace
import time
from uuid import uuid4

from mobe.core.runtime.ports import StorageError
from mobe.kernel import canonical_user_uri, parse_agent_uri

from .....subscription import notify_history
from .. import seats
from ..channel import FAILURES
from ..leave import store
from . import projection


@dataclass
class Confirmation:
    scope: dict
    records: dict[str, projection.Publication] = field(default_factory=dict)
    confirmed: float | None = None
    due: float = 0
    querying: bool = False
    version: str = ""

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
        return changed


class PublicationSync:
    """Use the exchange lock for state only. Roster reads and network queries run outside it."""

    def __init__(self, exchange):
        self.exchange = exchange
        self.by_group = {}

    def forget(self, cid):
        self.by_group.pop(cid, None)

    def invalidate(self, cid, reader=None):
        """Fence responses in flight without losing this admission's revision history."""
        with self.exchange.lock:
            current = self.by_group.get(cid, {})
            for key, item in current.items():
                if reader is None or key == reader:
                    current[key] = Confirmation(item.scope, item.records)

    def received(self, cid, route, read):
        previous = self.by_group.get(cid, {})
        current = {}
        for reader, join in read.projected_joins or ():
            scope = projection.request(read, route, reader, join)
            item = previous.get(reader)
            if item is None:
                item = Confirmation(scope)
            elif item.scope != scope:
                same_admission = {**item.scope, 'routePin': route.pin} == scope
                item = Confirmation(scope, item.records if same_admission else {})
            else:
                item.due = 0
                matches = projection.overlays(read, item.records).publishes
                if len(matches) != len(item.records):
                    item.hide()
            current[reader] = item
        self.by_group[cid] = current
        self.exchange.changed.set()

    def expire(self, now):
        expired = set()
        for cid, readers in self.by_group.items():
            for item in readers.values():
                if item.confirmed is not None and now - item.confirmed >= 60:
                    item.hide()
                    expired.add(cid)
        return expired

    def _current(self, cid, route, read, reader):
        app = self.exchange.app
        if (route.local.get('owner') != app.owner or route.local.get('deviceId') != app.node_id
                or read.member_scope != seats.scope(route) or not seats.authority_matches(read, route, receiving=True)
                or not self.exchange.channel.direct._current(route) or not seats.owns(app, route, route.peer['owner'])):
            return False
        placement = getattr(app, '_conversation_placement', None)
        if placement is None:
            return False
        directory = placement.org_spaces().get(route.org)
        if directory is None or directory.space_id != route.view['spaceId']:
            return False
        join = dict(read.projected_joins or ()).get(reader)
        if not join or dict(read.state.join_ids).get(reader) != join:
            return False
        if reader == canonical_user_uri(app.owner):
            return route.local['uid'] == app.trusted_owner_uid() and not store.blocked(app, cid, join)
        member = read.state.member(reader)
        agent = app.agents.get(reader)
        return bool(member and agent and str(agent.uri) == member.address
                    and parse_agent_uri(member.address or '') == (app.owner, app.node_id, reader))

    def sync(self):
        exchange = self.exchange
        for cid, view in exchange.current().items():
            for reader, _ in view[2].projected_joins or ():
                if exchange.stop.is_set():
                    return
                try:
                    self._probe(cid, view, reader)
                except (StorageError, *FAILURES) as error:
                    exchange._delayed(type(error).__name__)

    def _probe(self, cid, view, reader):
        exchange = self.exchange
        _, route, read = view
        with exchange.lock:
            item = self.by_group.get(cid, {}).get(reader)
            if (exchange.views.get(cid) is not view or item is None or item.querying
                    or time.monotonic() < item.due):
                return
            item.querying = True
            item.due = time.monotonic() + 5
        try:
            if not self._current(cid, route, read, reader):
                with exchange.lock:
                    changed = item.hide()
                if changed:
                    notify_history(exchange.app, cid, reset=True)
                return
            reply = exchange.channel.send(route, cid, 'snapshot-v2', item.scope)
            if not reply or not self._current(cid, route, read, reader):
                return
            records = projection.verify(read, route, item.scope, reply)
            with exchange.lock:
                if (exchange.views.get(cid) is not view or self.by_group.get(cid, {}).get(reader) is not item
                        or time.monotonic() - view[0] >= 60 or exchange.stop.is_set()):
                    return
                changed = item.install(records, time.monotonic())
            if changed:
                notify_history(exchange.app, cid, reset=True)
        finally:
            with exchange.lock:
                item.querying = False

    def for_reader(self, cid, read, reader):
        exchange = self.exchange
        with exchange.lock:
            view = exchange.views.get(cid)
            item = self.by_group.get(cid, {}).get(reader)
            if not view or not item or item.confirmed is None or read.entries is not view[2].entries:
                return read
        try:
            current = self._current(cid, view[1], read, reader)
        except (StorageError, *FAILURES):
            current = False
        with exchange.lock:
            now = time.monotonic()
            if (not current or exchange.views.get(cid) is not view or item.confirmed is None
                    or now - item.confirmed >= 60 or now - view[0] >= 60
                    or self.by_group.get(cid, {}).get(reader) is not item):
                if not current:
                    item.hide()
                return read
            records = item.records
            origin = view[1].org, item.version
        return replace(read, overlays=projection.overlays(read, records), publication_origin=origin)
