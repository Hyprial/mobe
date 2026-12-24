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
#   and keys once they are known, and rises to a further removal but never falls
#   back by itself.
# - A removed device becomes active again only with an invitation that was not used
#   before. The list has no invitation, so ``signed-roster.json`` keeps for each device
#   the invitation, the ``join`` and the state that were decided last. It is written
#   before the rows are handed over. The decision starts from the further of the row
#   and this record, as in a merge: a removal that was not handed over stays one, and
#   an invitation counts only when it is used, so one that replaces another before
#   anything was handed over does not raise ``join`` twice.
# - A lost list therefore starts again at the recorded ``join`` and state with ``n`` 1.
#   Both sides accept such a first row, and it wins over older rows that come back.
# - A lost record admits nothing: the first invitation found after it, noted as "" until
#   then, counts as used. A record that cannot be read stops the signing.
# - One device ID has one invitation as long as its device table exists: the sidecar
#   admits no device that the table holds, removed or not, and never puts back a backup.
#   So the record needs no list of earlier invitations.
# - A device without a row, or with a removed one, is not made active while the root
#   directory is unread, also when an earlier pass decided it: its spaces are unknown.
# - All rows of an account become member-removed only when the root directory shows in
#   this reading that the account has no seat, never because of an earlier row. This is
#   recorded for each of them. A recorded removal also counts for a row whose device is
#   no longer in the content; a recorded admission does not.
# - A row made with an earlier signing key is made again. All of them go in one
#   request, because the sidecar drops the ones that are missing. Known limit: a
#   list above one request (1 MiB, about 800 to 1200 rows) cannot change its key.
#   After a new pinning the sidecar trusts no key, so the key is handed over even
#   without a changed row.
# - While the list trusts another key, this device signs nothing: the earlier
#   private key is gone when a new one is made. R2 always needs a new pinning then.
# - AUTHORITY_REQUIRED means that this network does not use the list. It is asked
#   again only after its device table or its managing devices change; the latter does
#   not raise the revision of the table.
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
        if old["uid"] is not None:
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
    waiting: list[str] = []
    seats: dict[str, set[str | None]] = {"none": set(), "held": set(), "unknown": set()}
    for device in content.devices:
        name, old = device.row.device, rows.get(device.row.device)
        known = record.get(name)
        live = device.row.state == "active"
        seats[device.root_seat].add(device.row.uid or (old["uid"] if old else None))
        if device.root_seat == "none":
            wanted = _MEMBER_REMOVED
        else:
            wanted = _ACTIVE if live else _DEVICE_REMOVED
        places = [(old["join"], _RANK(old["state"]))] if old else []
        places += [(known[1], _RANK(known[2]))] if known else []
        join, rank = max(places, default=(1, 0))
        if known and known[0] != "":
            used = known[0]
        else:
            used = device.admission or ("" if known or old else None)
        admit = wanted == _ACTIVE and device.admission not in (None, used)
        state = wanted if admit else max(wanted, signed_roster.STATES[rank], key=_RANK)
        unsettled = admit or old is None or old["state"] != _ACTIVE
        if state == _ACTIVE and unsettled and device.row.org not in content.read:
            waiting.append(name)
            continue
        if admit:
            used = device.admission
            join += rank > 0 or (old is not None and old["join"] == join)
        elif state != wanted == _ACTIVE:
            waiting.append(name)
        after[name] = _content(device, content, old, state) | {"join": join}
        record[name] = [used, join, state]
    gone = seats["none"] - seats["held"] - {None}
    changed = []
    for name, row in sorted(after.items()):
        old = rows.get(name)
        used, join, state = record.get(name) or ["", row["join"], row["state"]]
        if row["uid"] in gone:
            join, state = max(join, row["join"]), _MEMBER_REMOVED
            record[name] = [used, join, state]
        if state != _ACTIVE and (join, _RANK(state)) > (row["join"], _RANK(row["state"])):
            row = row | {"join": join, "state": state, "spaces": []}
        row = row | {"signer": signer}
        if old is not None and all(row[field] == old[field] for field in row):
            continue
        _, n = signed_roster.next_numbers(old, row["state"], admit=old is not None and row["join"] > old["join"])
        changed.append(row | {"n": n})
    return changed, record, waiting


def _invitations(path: Path) -> dict[str, Invitations]:
    """Read the record; a missing file is empty and anything else that is not a record is refused."""
    if not path.exists():
        return {}
    stored = json.loads(path.read_text(encoding="utf-8"))
    for devices in stored.values():
        for invitation, join, state in devices.values():
            if not (
                (invitation is None or isinstance(invitation, str)) and type(join) is int and join >= 1
                and state in signed_roster.STATES
            ):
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
            version = (table.revision, table.role, table.authority_device_ids)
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
