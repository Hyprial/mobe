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
# - AUTHORITY_REQUIRED of the only managing device means that this network does not use
#   the list. It is asked again only after its device table or its managing devices
#   change; the latter does not raise the revision of the table.
# - With several managing devices (#2971) one of them is the first: its key is the one
#   that every device starts from. The order in the policy document decides only who
#   begins a list; after that it is ``source`` of the list, until that device no longer
#   manages. The first one signs the row of every managing device, confirms their keys,
#   and signs again each row that another one signed. So nothing is left to sign again
#   when one of them is removed, and removals of signers go last in a request.
# - Another managing device signs only what changed in its own content, never because of
#   the signer. Otherwise two devices would sign the same rows in turns. It never signs the
#   row of a managing device, nor of one that stopped managing until the first did so. Nobody signs before the devices that can be reached were asked.
# - When both have different content for a device, that of the first one stays. The other
#   one signs its content once and remembers it, so that the numbers do not rise in every
#   cycle. It signs again when its own content changes, for another ``join`` or state, and
#   when the row did not count. The memory is lost at a restart: at most one more signing.
# - The tables of managing devices are not kept equal. A removal in the own table is
#   about the ``join`` that was recorded with it and does not end a later one that another
#   device admitted. An account or a key that the own table lacks stays as it is
#   in the row.
# - A removed device that the own table never held is recorded with no invitation, so
#   the first invitation made here afterwards admits it. When this device made it before
#   it saw the removal, it cannot tell the order and the person is invited once more:
#   reason ``invite-again``.
# - ``reasons`` gives what the owner should know; see there. ``notices`` says it in plain
#   words for ``mobe daemon status``, ``mobe org invite`` and ``mobe org network``. The
#   daemon makes the whole text and the commands only show it. Both read what the last
#   finished cycle left, so they do not go empty while a cycle runs.
# - The sidecar redeems no other invitation for a device ID that its table still holds,
#   so a device cannot come back with its data yet (#1905). The notices ask to remove it
#   here as well or to keep its data, and name a new data directory only as the last way.
# - A removal by a managing device that lost its place still counts where it had arrived.
#   The sidecar of the first one names such devices in ``held`` until the owner removes
#   them here too or a row with a higher ``join`` admits them: reason ``removed-elsewhere``.
#   When the device table here does not have the device, the signer of the removal has to
#   manage again: its record still says removed, so it signs that again and the first one
#   takes it over. A new invitation made here would not end it, because the first one that
#   is seen for a device without a record does not raise ``join``.
# - No login credential is read here (rule T11); the private key stays with ``sign``.
"""Keep the signed device list of each organization network up to date (#2699)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict
import json
from pathlib import Path
import time
from typing import Any

from mobe.core.domain.cells.kinds.org.interface import read_org_name, signed_roster
from mobe.core.runtime.ports import AllLocal, Scope, StorageError
from mobe.kernel import atomic_json_write

from ..roster_content import RosterContent, RosterDevice, org_roster_devices

_CYCLE_SECONDS = 30.0
_REQUEST_SECONDS = 5.0
_REQUEST_BYTES = (1 << 20) - 1024
_ROW_BYTES = 140
_ACTIVE, _DEVICE_REMOVED, _MEMBER_REMOVED = signed_roster.STATES
_RANK = signed_roster.STATES.index

_REMOVE_HERE_TOO = (
    "确实要移除，就在这台电脑上也移除一次，提示会消失：mobe org remove <组织> <用户名> --device <设备编号> --yes。"
    "如果是误移除：这台设备目前不能用原来的数据重新加入，请保留它上面的数据。"
    "急用可以换一个新的数据目录（MOBE_HOME）、用新邀请加入，但那里没有原来的 Agent 和历史。"
)
_NOTICES = {
    "invite-again": (
        "{org}：设备 {devices} 已被另一台管理设备移除，这台电脑的成员表里还有它。" + _REMOVE_HERE_TOO
    ),
    "removed-elsewhere": (
        "{org}：设备 {devices}。签这次移除的设备现在已经不是管理设备，这台电脑的名单里它仍在用；"
        "已经收到这次移除的设备会继续拒绝它。" + _REMOVE_HERE_TOO
        + "如果移除命令回答 DEVICE_NOT_FOUND，说明这台电脑的成员表里没有它：签这次移除的设备还在组织里时，"
        "先让它重新当管理设备（mobe org authority <组织> --add <签名的设备编号>），两台同时联网几分钟，提示会消失，"
        "之后可以再用 --remove 撤下。"
    ),
    "redo": (
        "{org}：这台电脑对设备 {devices} 做的加入、移除或空间改动没有生效，"
        "因为还没送到第一台，这台电脑就不再是管理设备了。"
        "请在现在的管理设备上重新做一次。"
    ),
    "signing-key-unavailable": (
        "{org}：取不到这台管理设备 {devices} 的签名公钥，组织名单暂时不能更新。"
        "请解锁电脑并保持登录；一分钟后还有这条提示，就运行 mobe user key status 查看原因。"
    ),
    "signing-key-changed": (
        "{org}：这台管理设备 {devices} 的签名公钥和组织名单里记的不一样，组织名单已停止更新。"
        "需要重新固定管理设备，步骤见 mobe org repin --help。"
    ),
    "first-device-needed": (
        "{org}：设备 {devices} 的改动要由第一台管理设备来签，现在还没有生效。请打开第一台管理设备上的 mobe 并保持联网。"
    ),
    "not-confirmed": (
        "{org}：管理设备 {devices} 还不能改组织名单，要等第一台管理设备确认。"
        "请让两台登录同一个账号、都更新 mobe，并同时联网几分钟。"
    ),
}

Row = dict[str, Any]
Invitations = dict[str, list[Any]]


def _content(device: RosterDevice, content: RosterContent, old: Row | None, state: str, *, several: bool) -> Row:
    row = asdict(device.row) | {"state": state, "spaces": []}
    if not (row["masterPublic"] and row["serverPublic"]):
        row["masterPublic"] = row["serverPublic"] = None
    if state == _ACTIVE:
        kept = set(old["spaces"]) - set(content.read) - set(content.deleted) if old else set()
        row["spaces"] = sorted(kept.union(device.row.spaces))
        if old and row["uid"] is None and (several or row["org"] not in content.read):
            row["uid"] = old["uid"]
        if old and several and row["deviceUid"] is None:
            row.update({name: old[name] for name in ("deviceUid", "signingPublic")})
    elif old:
        if old["uid"] is not None:
            row["uid"] = old["uid"]
        for pair in (("masterPublic", "serverPublic"), ("deviceUid", "signingPublic")):
            if old[pair[0]] is not None:
                row.update({name: old[name] for name in pair})
    return row


def plan(
    content: RosterContent, rows: Mapping[str, Row], invitations: Invitations, signer: str,
    *, managers: Collection[str] = (), first: bool = True,
) -> tuple[list[Row], Invitations, list[str]]:
    """Return the rows to sign, the new invitation record and the devices not admitted now.

    ``managers`` are the managing devices when there are several, and ``first`` says that
    this device is the first of them.
    """
    after = dict(rows)
    record = dict(invitations)
    if managers:
        held = {device.row.device for device in content.devices} | set(record)
        record |= {
            name: [None, row["join"], row["state"]]
            for name, row in rows.items() if name not in held and row["state"] != _ACTIVE
        }
    waiting: list[str] = []
    seats: dict[str, set[str | None]] = {"none": set(), "held": set(), "unknown": set()}
    for device in content.devices:
        name, old = device.row.device, rows.get(device.row.device)
        known = record.get(name)
        live = device.row.state == "active"
        seats[device.root_seat].add(device.row.uid or (old["uid"] if old else None))
        earlier = known is not None and known[2] != _ACTIVE and old is not None and old["join"] > known[1]
        if managers and earlier and not live and device.root_seat != "none":
            continue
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
        after[name] = _content(device, content, old, state, several=bool(managers)) | {"join": join}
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
        if old is not None and all(row[field] == old[field] for field in row if first or field != "signer"):
            continue
        _, n = signed_roster.next_numbers(old, row["state"], admit=old is not None and row["join"] > old["join"])
        changed.append(row | {"n": n})
    signers = {row["signer"] for row in rows.values()} - {signer}
    changed.sort(key=lambda row: row["state"] != _ACTIVE and row["signingPublic"] in signers)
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


def _repeats(row: Row, old: Row | None, said: Row | None) -> bool:
    """Say whether this device signed the same before and the first one then signed its own again."""
    return old is not None and said == row | {"n": 0} and all(row[name] == old[name] for name in ("join", "state"))


class SignedRosters:
    """The list work of one daemon; only the org-maintenance pass calls ``run``."""

    def __init__(
        self, app: Any, *, signer: Callable[[], str], sign: Callable[[Sequence[bytes]], list[bytes]],
        first: Callable[[str], str | None],
    ) -> None:
        self._app, self._signer, self._sign, self._first = app, signer, sign, first
        self._reasons: dict[str, dict[str, tuple[str, ...]]] = {}
        self._shown: dict[str, dict[str, tuple[str, ...]]] = {}
        self._said: dict[str, dict[str, Row]] = {}
        self._due = 0.0
        self._refused: dict[str, tuple] = {}
        self._reported: dict[tuple[str, str], Any] = {}

    def reasons(self, tailnet_id: str) -> dict[str, tuple[str, ...]]:
        """Return what the owner should know about this network, as of the last cycle.

        The keys are reason codes and the values the devices concerned, sorted:
        ``redo``: this device signed changes for them that did not count; do them again.
        ``invite-again``: the list says that they were removed, although the device table here still
        has them; only a new invitation brings them back.
        ``removed-elsewhere``: devices that others refuse because of a removal which this first
        device does not have. Each text also names the device that signed it.
        ``first-device-needed``: their change waits for the first managing device.
        ``not-confirmed``: these managing devices may not sign: this one, or, on the first
        one, those of another account or without a known signing key.
        ``signing-key-unavailable``: this device manages and could not get its signing key. It
        also stands for a key that is only locked for a moment, so look at two cycles.
        ``signing-key-changed``: the list trusts another key than this device has now; pin again.
        """
        return dict(self._shown.get(tailnet_id, {}))

    def notices(self, tailnet_id: str | None = None) -> list[str]:
        """Return the reasons of one network, or of all, as sentences for people."""
        shown, found = self._shown, []
        for root in sorted(shown) if tailnet_id is None else [tailnet_id]:
            reasons = shown.get(root)
            if not reasons:
                continue
            runtime = getattr(self._app, "_orgfs_runtime", None)
            try:
                name = read_org_name(runtime.facade, root) if runtime is not None else None
            except StorageError:
                name = None
            org = f"组织「{name}」" if name else f"组织 {root}"
            found += [
                text.format(org=org, devices="、".join(reasons[reason]))
                for reason, text in _NOTICES.items() if reason in reasons
            ]
        return found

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
                if getattr(error, "code", None) == "AUTHORITY_REQUIRED" and len(table.authority_device_ids) < 2:
                    self._refused[table.tailnet_id] = version
                    continue
                self._report("failed", table.tailnet_id, type(error).__name__, code=getattr(error, "code", None))
            else:
                self._refused.pop(table.tailnet_id, None)
                self._reported.pop(("failed", table.tailnet_id), None)
        kept = {table.tailnet_id for table in tables if not table.closed} - set(self._refused)
        self._shown = {root: found for root, found in self._reasons.items() if root in kept}

    def _report(self, event: str, tailnet_id: str, value: Any, **fields: Any) -> None:
        seen = (value, tuple(fields.values()))
        if self._reported.get((event, tailnet_id)) != seen:
            self._reported[event, tailnet_id] = seen
            self._app._log("warn", "org", f"org.signed_roster.{event}", tailnetId=tailnet_id, cause=value, **fields)

    def _note(self, root: str, reason: str, devices: Collection[str]) -> None:
        """Keep a reason for ``reasons`` and log it when it changes."""
        if devices:
            self._reasons[root][reason] = found = tuple(sorted(devices))
            self._report(reason.replace("-", "_"), root, found)
        else:
            self._reported.pop((reason.replace("-", "_"), root), None)

    def _keep(self, table: Any) -> None:
        service, root = self._app._tailnet_service, table.tailnet_id
        target = service.bind(Scope(local_scope_id=root, tailnet_id=root, owns_network=True))
        view = service.read_signed_roster(target, _REQUEST_SECONDS)
        self._reasons[root] = {}
        self._note(root, "redo", set(view.voided))
        self._note(root, "removed-elsewhere", {f"{device}（由 {signer} 移除）" for device, signer in view.held})
        trusted, raws = view.signer, view.rows
        managers = table.authority_device_ids if len(table.authority_device_ids) > 1 else ()
        own = table.authority_device_id if managers else ""
        signs = table.role == "authority"
        begins = signs and trusted is None and (not managers or self._first(root) == own)
        if not signs or view.waiting or trusted is None and not begins:
            if trusted is None and not raws:
                service.put_signed_roster(target, _REQUEST_SECONDS)
            return
        try:
            signer = self._signer()
        except Exception:
            self._reasons[root]["signing-key-unavailable"] = (table.authority_device_id,)
            raise
        first = begins or not managers or view.source == own or not view.source and trusted == signer
        _, confirmed = signed_roster.verify_changes(view.changes, root)
        if first and trusted not in (None, signer):
            self._reasons[root]["signing-key-changed"] = (table.authority_device_id,)
            self._report("signing_key_changed", root, "authority-repin is needed")
            return
        if not first and confirmed.get(own) != signer:
            self._note(root, "not-confirmed", {own})
            return
        path = Path(self._app.mobe_home) / "state" / "org" / "signed-roster.json"
        stored = _invitations(path)
        before = stored.get(root, {})
        rows = {row["device"]: row for row in map(signed_roster.read_row, raws)}
        changed, record, waiting = plan(
            org_roster_devices(self._app, root), rows, before, signer, managers=managers, first=first,
        )
        if waiting:
            self._report("not_admitted", root, tuple(waiting))
        removed = {name for name in waiting if name in rows and rows[name]["state"] != _ACTIVE}
        self._reasons[root] |= {"invite-again": tuple(sorted(removed))} if removed else {}
        declared: list[bytes] = []
        if not first:
            reserved = {*managers, *confirmed, view.source}
            left = {row["device"] for row in changed if row["device"] in reserved}
            self._note(root, "first-device-needed", left)
            wanted = {row["device"] for row in changed}
            said = self._said[root] = {
                name: row for name, row in self._said.get(root, {}).items()
                if name not in view.voided and (name in wanted or rows.get(name, {}).get("signer") == signer)
            }
            changed = [
                row for row in changed
                if row["device"] not in left and not _repeats(row, rows.get(row["device"]), said.get(row["device"]))
            ]
            record = {name: value for name, value in record.items() if name not in reserved} | {
                name: before[name] for name in reserved if name in before
            }
        elif managers:
            wanted, refused = self._others(managers, own, rows | {row["device"]: row for row in changed})
            self._note(root, "not-confirmed", refused)
            declared = [
                signed_roster.encode_change(root, signer, key, name)
                for name, key in wanted.items() if confirmed.get(name) != key
            ]
        encoded = self._encode(
            root, changed, whole=trusted is None and bool(rows), room=sum(len(raw) * 4 // 3 + _ROW_BYTES for raw in declared),
        )
        if record != before:
            atomic_json_write(path, stored | {root: record})
        if encoded or declared or trusted is None:
            signatures = self._sign([*encoded, *declared])
            count = len(encoded)
            service.put_signed_roster(
                target, _REQUEST_SECONDS, signer=signer, rows=list(zip(encoded, signatures[:count], strict=True)),
                changes=list(zip(declared, signatures[count:], strict=True)), first=bool(managers) and trusted is None,
            )
            if not first:
                self._said[root] |= {row["device"]: row | {"n": 0} for row in map(signed_roster.read_row, encoded)}

    @staticmethod
    def _others(managers: Collection[str], own: str, rows: Mapping[str, Row]) -> tuple[dict[str, str], set[str]]:
        """Return the keys of the other managing devices to confirm, and the devices that cannot be."""
        account = rows[own]["uid"] if own in rows else None
        wanted = {
            name: rows[name]["signingPublic"] for name in sorted(managers)
            if name != own and name in rows and rows[name]["state"] == _ACTIVE
            and rows[name]["signingPublic"] and account is not None and rows[name]["uid"] == account
        }
        return wanted, set(managers) - set(wanted) - {own}

    def _encode(self, root: str, changed: list[Row], *, whole: bool, room: int) -> list[bytes]:
        """Encode as many rows as one request takes beside ``room`` bytes; the next cycle continues unless ``whole``."""
        encoded: list[bytes] = []
        size = room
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
