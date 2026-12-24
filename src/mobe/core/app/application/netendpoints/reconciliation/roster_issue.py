# Decision record (signed device list, 2026-12-24, #2629 and #2699):
# - Off unless ``app._signed_roster`` is set, which only tests do.
# - The work runs in the org-maintenance pass, at most once per cycle. A failure
#   ends the work on that network only and is logged once until it changes.
# - The sidecar alone merges, stores and passes on rows and obtains the owner's
#   public key. A member only tells it to take part, again in each cycle in which the
#   sidecar has neither a key nor a row, so a list that vanished comes back without a
#   restart. Repeating that changes nothing. The managing device that the
#   network pins signs, and only rows whose content or signer changed.
# - ``plan`` decides without reading or writing anything. "unknown" and a space
#   that could not be read keep the old answer. A removed row keeps its account
#   and keys, and rises to a further removal but never falls back by itself.
# - A removed device becomes active again only with an invitation that no earlier
#   row used. The list has no invitation, so ``signed-roster.json`` keeps for each
#   device the last invitation and the ``join`` that belongs to it. The invitation
#   is unused while the row has a lower ``join``. The record is written before the
#   rows are handed over, so a failed hand-over does not use the invitation up.
# - A lost record admits nothing: the invitation found then counts as used, and the
#   next one admits. A record that cannot be read stops the signing.
# - A lost list starts again at 1, and higher rows come back from other devices. The
#   record keeps its ``join``, so a device whose old removed row comes back rises
#   to that ``join`` again, one step per cycle, without another invitation.
# - A row made with an earlier signing key is made again. All of them go in one
#   request, because the sidecar drops the ones that are missing. Known limit: a
#   list above one request (1 MiB, about 800 to 1200 rows) cannot change its key.
#   After a new pinning the sidecar trusts no key, so the key is handed over even
#   without a changed row.
# - While the list trusts another key, this device signs nothing: the earlier
#   private key is gone when a new one is made. R2 always needs a new pinning then.
# - AUTHORITY_REQUIRED means that this network does not use the list. It is asked
#   again only after its device table changes.
# - No login credential is read here (rule T11); the private key stays with ``sign``.
"""Keep the signed device list of each organization network up to date (#2699)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import signed_roster
from mobe.core.runtime.ports import AllLocal, Scope
from mobe.kernel import atomic_json_write

from .roster_content import RosterContent, RosterDevice, org_roster_devices

_CYCLE_SECONDS = 30.0
_REQUEST_SECONDS = 5.0
_REQUEST_BYTES = (1 << 20) - 1024
_ROW_BYTES = 140
_ACTIVE, _DEVICE_REMOVED, _MEMBER_REMOVED = signed_roster.STATES
_RANK = signed_roster.STATES.index

Row = dict[str, Any]
Invitations = dict[str, list[Any]]


def _content(device: RosterDevice, content: RosterContent, old: Row | None, state: str) -> Row:
    row = asdict(device.row) | {"state": state, "spaces": []}
    if not (row["masterPublic"] and row["serverPublic"]):
        row["masterPublic"] = row["serverPublic"] = None
    if state == _ACTIVE:
        kept = set(old["spaces"]) - set(content.read) - set(content.deleted) if old else set()
        row["spaces"] = sorted(kept.union(device.row.spaces))
        if old and row["uid"] is None and row["org"] not in content.read:
            row["uid"] = old["uid"]
    elif old:
        row["uid"] = old["uid"]
        for pair in (("masterPublic", "serverPublic"), ("deviceUid", "signingPublic")):
            if old[pair[0]] is not None:
                row.update({name: old[name] for name in pair})
    return row


def plan(
    content: RosterContent, rows: Mapping[str, Row], invitations: Invitations, signer: str,
) -> tuple[list[Row], Invitations, list[str]]:
    """Return the rows to sign, the new invitation record and the devices not admitted now."""
    after = dict(rows)
    record = dict(invitations)
    admitted: set[str] = set()
    waiting: list[str] = []
    for device in content.devices:
        name, old, live = device.row.device, rows.get(device.row.device), device.row.state == "active"
        if device.root_seat == "none":
            state = _MEMBER_REMOVED
        else:
            state = _ACTIVE if live else _DEVICE_REMOVED
        reached = old["join"] if old else 0
        known = record.get(name)
        if known is None:
            record[name] = [device.admission, max(1, reached)]
        elif device.admission not in (None, known[0]):
            record[name] = [device.admission, max(reached, known[1]) + 1]
        fresh = (
            old is not None and state == _ACTIVE and device.admission is not None
            and reached < record[name][1]
        )
        if fresh and device.row.org not in content.read:
            waiting.append(name)
            continue
        if fresh:
            admitted.add(name)
        elif old is not None and _RANK(old["state"]) > _RANK(state):
            if state == _ACTIVE:
                waiting.append(name)
            state = old["state"]
        after[name] = _content(device, content, old, state)
    here = {row["uid"] for row in after.values() if row["state"] == _ACTIVE}
    gone = {row["uid"] for row in after.values() if row["state"] == _MEMBER_REMOVED} - here - {None}
    changed = []
    for name, row in sorted(after.items()):
        old = rows.get(name)
        if row["state"] == _DEVICE_REMOVED and row["uid"] in gone:
            row = row | {"state": _MEMBER_REMOVED}
        row = row | {"signer": signer}
        if old is not None and name not in admitted and all(row[field] == old[field] for field in row):
            continue
        join, n = signed_roster.next_numbers(old, row["state"], admit=name in admitted)
        changed.append(row | {"join": join, "n": n})
    return changed, record, waiting


def _invitations(path: Path) -> dict[str, Invitations]:
    """Read the record; a missing file is empty and anything else that is not a record is refused."""
    if not path.exists():
        return {}
    stored = json.loads(path.read_text(encoding="utf-8"))
    for devices in stored.values():
        for invitation, join in devices.values():
            if not (invitation is None or isinstance(invitation, str)) or type(join) is not int or join < 1:
                raise ValueError("the invitation record is not valid")
    return stored


class SignedRosters:
    """The list work of one daemon; only the org-maintenance pass calls ``run``."""

    def __init__(
        self, app: Any, *, signer: Callable[[], str], sign: Callable[[Sequence[bytes]], list[bytes]],
    ) -> None:
        self._app, self._signer, self._sign = app, signer, sign
        self._due = 0.0
        self._refused: dict[str, tuple] = {}
        self._reported: dict[tuple[str, str], Any] = {}

    def run(self, *, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        stopping = getattr(self._app, "stop_event", None)
        if now < self._due or (stopping is not None and stopping.is_set()):
            return
        self._due = now + _CYCLE_SECONDS
        try:
            tables = self._app._tailnet_service.status(AllLocal(), deadline=1.0).tailnets
        except Exception as error:  # noqa: BLE001 - this pass must not disturb other maintenance
            self._report("failed", "", type(error).__name__, code=getattr(error, "code", None))
            return
        for table in tables:
            version = (table.revision, table.role)
            if table.closed or not table.member_ready or self._refused.get(table.tailnet_id) == version:
                continue
            try:
                self._keep(table)
            except Exception as error:  # noqa: BLE001 - one network must not stop the others
                if getattr(error, "code", None) == "AUTHORITY_REQUIRED":
                    self._refused[table.tailnet_id] = version
                    continue
                self._report("failed", table.tailnet_id, type(error).__name__, code=getattr(error, "code", None))
            else:
                self._reported.pop(("failed", table.tailnet_id), None)

    def _report(self, event: str, tailnet_id: str, value: Any, **fields: Any) -> None:
        seen = (value, tuple(fields.values()))
        if self._reported.get((event, tailnet_id)) != seen:
            self._reported[event, tailnet_id] = seen
            self._app._log("warn", "org", f"org.signed_roster.{event}", tailnetId=tailnet_id, cause=value, **fields)

    def _keep(self, table: Any) -> None:
        service, root = self._app._tailnet_service, table.tailnet_id
        target = service.bind(Scope(local_scope_id=root, tailnet_id=root, owns_network=table.role == "authority"))
        trusted, raws = service.read_signed_roster(target, _REQUEST_SECONDS)
        if table.role != "authority":
            if trusted is None and not raws:
                service.put_signed_roster(target, _REQUEST_SECONDS)
            return
        signer = self._signer()
        if trusted not in (None, signer):
            self._report("signing_key_changed", root, "authority-repin is needed")
            return
        path = Path(self._app.mobe_home) / "state" / "org" / "signed-roster.json"
        stored = _invitations(path)
        rows = {row["device"]: row for row in map(signed_roster.read_row, raws)}
        changed, record, waiting = plan(org_roster_devices(self._app, root), rows, stored.get(root, {}), signer)
        if waiting:
            self._report("not_admitted", root, tuple(waiting))
        encoded = self._encode(root, changed, whole=trusted is None and bool(rows))
        if record != stored.get(root, {}):
            atomic_json_write(path, stored | {root: record})
        if encoded or trusted is None:
            signed = list(zip(encoded, self._sign(encoded), strict=True))
            service.put_signed_roster(target, _REQUEST_SECONDS, signer=signer, rows=signed)

    def _encode(self, root: str, changed: list[Row], *, whole: bool) -> list[bytes]:
        """Encode as many rows as one request takes; the next cycle continues unless ``whole``."""
        encoded: list[bytes] = []
        size = 0
        for row in changed:
            try:
                raw = signed_roster.encode_row(row)
            except signed_roster.SignedRosterError:
                if whole:
                    raise
                self._report("row_invalid", root, row["device"])
                continue
            size += len(raw) * 4 // 3 + _ROW_BYTES
            if size > _REQUEST_BYTES:
                if whole:
                    raise signed_roster.SignedRosterError("the list does not fit in one request")
                break
            encoded.append(raw)
        return encoded


__all__ = ["SignedRosters", "plan"]
