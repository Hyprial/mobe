"""Group message and membership blocks in the participant chat space."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
import json
from typing import Any, Protocol

from mobe.core.domain.messaging.conversations.groups import publication
from mobe.core.domain.messaging.conversations.groups.membership import (
    RESULT_PREFIX, LeaveCheck, MemberCheck, MemberConflict, MemberIdentityChanged, MemberResult, RetryMemberWrite,
    apply_member_change, apply_self_leave, member_result,
)
from mobe.core.domain.messaging.conversations.groups.model import CLASS_INTERACTION, EVENT_CREATED, GroupEntry, GroupState, fold_group, ordered
from mobe.core.domain.messaging.conversations.record.blocks import (
    ENTRY_MAX_BYTES, ROOT as GROUPS_ROOT, SUFFIX, append_blocks, bind_root, conversation_orgs, read_blocks, update_blocks,
)
from mobe.core.domain.messaging.conversations.record.contracts import RecordUnavailable, after_save, record_failure
from mobe.core.domain.messaging.conversations.record.kinds import (
    BlockOverlays,
    EMPTY_OVERLAYS,
    merge_overlays,
    parse_block_overlays,
)
from mobe.core.runtime.ports import StorageError
from mobe.kernel import ORGFS_CONTENT_PENDING, is_group_id_segment


class GroupPlacement(Protocol):
    """Where a group document is read from and written to."""

    def fs(self) -> Any: ...

    def write_space(self) -> str | None: ...

    def read_fs(self) -> Any: ...

    def read_spaces(self, fs: Any) -> Sequence[str]: ...


def _require_group(group_id: str) -> None:
    if not isinstance(group_id, str) or not is_group_id_segment(group_id):
        raise ValueError(f"not a group conversation id: {group_id!r}")


@dataclass(frozen=True)
class GroupRead:
    entries: tuple[GroupEntry, ...]
    pending: bool
    overlays: BlockOverlays = EMPTY_OVERLAYS
    group_id: str | None = None
    state: GroupState = GroupState()
    root_entries: tuple[GroupEntry, ...] = ()
    projected_joins: tuple[tuple[str, str], ...] | None = None
    member_results: tuple[tuple[str, str], ...] = ()
    received_order: tuple[int, str] | None = field(default=None, compare=False)
    left_out: tuple[tuple[int, str], ...] = ()
    publication_origin: tuple[str, str] | None = None

    @property
    def newest_order(self) -> tuple[int, str]:
        """The order of the newest entry received, also when that entry was left out of ``entries``."""
        return self.received_order or self.entries[-1].order

    @cached_property
    def _by_id(self) -> dict[str, GroupEntry]:
        return {entry.entry_id: entry for entry in self.entries}

    @cached_property
    def _boundaries(self) -> dict[str, tuple[int, str]]:
        current = dict(self.state.join_ids)
        starts = {}
        for reader, join_id in self.projected_joins or ():
            event = self._by_id.get(join_id)
            member = self.state.member(reader)
            if event and event.system and member and current.get(reader) == join_id:
                starts[reader] = max(event.order, (member.joined_at_ms, ""))
        return starts

    def permits_reader(self, reader: str | None) -> bool:
        """A projected group can remain available to an independent local Agent."""
        return self.projected_joins is None or reader in dict(self.projected_joins)

    def entry_for(self, reader: str, entry: GroupEntry) -> GroupEntry | None:
        """Limit a received entry and its quote to the reader's current admission."""
        if self.projected_joins is None:
            return entry
        start = self._boundaries.get(reader)
        if start is None or entry.order < start:
            return None
        if entry.reply_to:
            parent = self._by_id.get(entry.reply_to.message_id)
            if parent is None or parent.system or parent.order < start:
                return replace(entry, reply_to=replace(entry.reply_to, excerpt=""))
        return entry

    def for_member(self, reader: str) -> GroupRead:
        """Local documents retain their original history policy."""
        if self.projected_joins is None:
            return self
        rows = tuple(visible for row in self.entries if (visible := self.entry_for(reader, row)) is not None)
        start = self._boundaries.get(reader)
        left_out = tuple(order for order in self.left_out if start is not None and order >= start)
        return replace(self, entries=rows, left_out=left_out)

    @property
    def root_writer(self) -> str | None:
        """A copied home or an ambiguous creation record cannot establish a new writer."""
        created = [row for row in self.entries if row.system and row.system.event == EVENT_CREATED]
        if self.pending or self.group_id or len(created) != 1 or created[0].sender != self.state.created_by:
            return None
        return created[0].writer

    @cached_property
    def member_scope(self) -> str | None:
        """The first scoped admission pins the organization, including after departures."""
        scopes = {row.system.scope for row in self.entries if row.system and row.system.scope}
        if len(scopes) > 1:
            raise RecordUnavailable("conflicting-group-organizations")
        return next(iter(scopes), None)

    @cached_property
    def first_admission(self) -> GroupEntry | None:
        """The root admission observed by this write, independent of child clocks."""
        return next((row for row in self.root_entries or self.entries if row.system and row.system.scope), None)

    def document_org(self, placement) -> str | None:
        _, documents = conversation_orgs(placement)
        return documents.get(self.entries[0].conversation_id)

    def published(self, rows: Sequence[GroupEntry], admission: str) -> list[dict[str, Any]]:
        return publication.published(self, rows, admission)

    def verify_publications(self, rows: Sequence[GroupEntry], records: list) -> dict[str, publication.Publication] | None:
        return publication.verify(rows, records)

    def publication_overlays(self, records: dict[str, publication.Publication]) -> BlockOverlays:
        return publication.overlays(self, records)

    def ended_join(self, member: str, end: GroupEntry) -> str | None:
        """Return the effective admission immediately before an end in this root."""
        if not self.entries or not self.entries[0].system or self.entries[0].system.event != EVENT_CREATED:
            return None
        prior = fold_group(row for row in self.entries if row.system and row.order < end.order)
        return dict(prior.join_ids).get(member)

    def confirmed_change_id(self, entry: GroupEntry) -> str | None:
        """A null entry id requires positive evidence of an unchanged membership."""
        if self.pending or self.group_id or self.state.created_by != entry.sender:
            raise RecordUnavailable("unresolved-group-root")
        outcome = member_result(self, entry)
        if outcome is MemberResult.REPLAY:
            return entry.entry_id
        if outcome is MemberResult.UNCHANGED:
            return None
        raise RecordUnavailable("missing-member-result")

    @property
    def timeline(self) -> tuple[GroupEntry, ...]:
        return self.entries + self.root_entries


class FeedReplyUnavailable(Exception):
    """The local group no longer admits this continuation of a published recap."""


def _group_entries(group_id: str, values: dict[str, str], results: dict[str, str]) -> list[GroupEntry]:
    entries = []
    for key, value in values.items():
        entry = GroupEntry.from_line(value)
        if entry and entry.entry_id == key and entry.conversation_id == group_id:
            entries.append(entry)
        elif key.startswith(RESULT_PREFIX):
            operation = key.removeprefix(RESULT_PREFIX)
            if results.setdefault(operation, value) != value:
                raise RecordUnavailable("conflicting-member-results")
    return entries


def _check_continuation(entry: GroupEntry, root: str, live: GroupRead) -> None:
    if live.state.member(entry.sender) is None:
        raise FeedReplyUnavailable
    publication = live.overlays.publishes.get(root)
    if publication is None or not publication.published:
        raise FeedReplyUnavailable
    by_id = {row.entry_id: row for row in live.entries if row.message_class == CLASS_INTERACTION}
    parent = entry.reply_to
    seen = set()
    while parent is not None and parent.message_id not in seen:
        row = by_id.get(parent.message_id)
        if row is None:
            break
        if row.entry_id == root and row.kind == "recap":
            return
        if row.kind != "message":
            break
        seen.add(row.entry_id)
        parent = row.reply_to
    raise FeedReplyUnavailable


class GroupLog:
    """Appends to and reads group documents over a ``GroupPlacement``."""

    MemberConflict = MemberConflict
    MemberIdentityChanged = MemberIdentityChanged

    RetryMemberWrite = RetryMemberWrite

    class MembershipChanged(Exception):
        """The sender is no longer a member at the time of a group write."""

    @classmethod
    def require_post_membership(cls, entry: GroupEntry, state: GroupState) -> None:
        """A fresh membership must not authorize an earlier post or its mentions."""
        joins = dict(state.join_ids)
        if entry.sender not in joins:
            raise cls.MembershipChanged
        if (joins[entry.sender] != entry.sender_join
                or tuple(joins.get(mid) for mid in entry.mentions) != entry.mention_joins):
            raise MemberConflict("group membership changed; check the members before sending again")

    def __init__(
        self, *, placement: GroupPlacement, on_commit: Callable[[str, bool, bool], None] | None = None,
    ) -> None:
        self._placement = placement
        self._on_commit = on_commit

    def read(self, group_id: str) -> tuple[GroupEntry, ...]:
        """The group's entries by ``(createdAtMs, entryId)``; raises ``RecordUnavailable``."""

        return self.read_status(group_id).entries

    def read_status(self, group_id: str) -> GroupRead:
        """The group's confirmed entries and whether any document content is pending."""

        _require_group(group_id)
        try:
            fs = self._placement.read_fs()
            spaces = tuple(self._placement.read_spaces(fs))
            return self._read_files(fs, spaces, group_id)
        except (RecordUnavailable, AssertionError):
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise record_failure(error) from error

    def associate(self, conversation_id: str, group_id: str, title: str, creator: str, at: int) -> GroupRead:
        """Write only immutable conversation metadata. Membership lives in the root."""
        _require_group(conversation_id)
        _require_group(group_id)
        try:
            space = self._placement.write_space()
            if not space:
                raise RecordUnavailable("no-owner-home-space")
            metadata = json.dumps({"groupId": group_id, "title": title, "createdBy": creator,
                                   "createdAtMs": at}, sort_keys=True)
            fs = self._placement.fs()
            spaces = tuple(dict.fromkeys((*self._placement.read_spaces(fs), space)))

            def commit(values: dict[str, str]) -> None:
                root = self._read_files(fs, spaces, group_id, root_only=True)
                if root.pending or root.state.created_by != creator:
                    raise RecordUnavailable("unresolved-group-root")
                values.setdefault("group", metadata)

            bind_root(conversation_id, group_id)
            update_blocks(fs, space, conversation_id, commit)
            with after_save():
                if self._on_commit is not None:
                    self._on_commit(conversation_id, True, True)
                read = self.read_status(conversation_id)
                if read.pending:
                    raise RecordUnavailable(ORGFS_CONTENT_PENDING)
            return read
        except (RecordUnavailable, AssertionError):
            raise
        except Exception as error:
            raise record_failure(error) from error

    def groups(self) -> tuple[str, ...]:
        """Every group id a readable home has a file for; raises ``RecordUnavailable``."""

        try:
            fs = self._placement.read_fs()
            found = {
                str(node.name).removesuffix(SUFFIX)
                for space in self._placement.read_spaces(fs)
                for node in self._listing(fs, space, GROUPS_ROOT, recursive=False)
                if node.kind == "doc" and node.name.endswith(SUFFIX)
                and is_group_id_segment(node.name.removesuffix(SUFFIX))
            }
        except (RecordUnavailable, AssertionError):
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise record_failure(error) from error
        return tuple(sorted(found))

    def append(
        self, group_id: str, entries: Sequence[GroupEntry], *, feed_block_id: str | None = None,
        member_snapshot: MemberCheck | LeaveCheck | None = None,
    ) -> dict[str, GroupEntry]:
        """Return stored entries, or only the newly inserted event for a manual member change."""

        _require_group(group_id)
        if any(entry.conversation_id != group_id for entry in entries):
            raise ValueError(f"every entry must belong to {group_id}")
        if any(GroupEntry.from_line(entry.to_line()) != entry for entry in entries):
            raise ValueError("an entry would not read back from its own line")
        try:
            if member_snapshot is not None:
                if feed_block_id is not None or len(entries) != 1:
                    raise ValueError("expected one member change on a root group")
                return self._append_member(group_id, entries[0], member_snapshot)
            return self._append(group_id, entries, feed_block_id)
        except (RecordUnavailable, FeedReplyUnavailable, MemberConflict, self.MembershipChanged, AssertionError):
            raise
        except Exception as error:  # noqa: BLE001 - any OrgFS failure is an unavailable record
            raise record_failure(error) from error

    def self_leave(
        self, group_id: str, *, creator: str, writer: str, member: str, root_id: str, join_id: str,
        scope: str, seat: str, current: Callable[[GroupRead], bool],
        prepare: Callable[[GroupRead], GroupEntry] | None, changed: Callable[[], None],
    ) -> tuple[str, GroupEntry | None]:
        """Check or end one admission. Resolve a conflict against a freshly authorised snapshot."""
        check = LeaveCheck(creator, writer, root_id, member, join_id, scope, seat)

        def verified():
            read = self.read_status(group_id)
            if not current(read):
                raise RecordUnavailable("unverified-group-departure")
            return read, check.outcome(read)

        read, outcome = verified()
        if prepare is None:
            return outcome
        for attempt in range(2):
            if outcome[0] != "active":
                return outcome
            try:
                written = self.append(group_id, [prepare(read)], member_snapshot=check)
            except RetryMemberWrite:
                if attempt:
                    raise
                read, outcome = verified()
                continue
            except MemberConflict as error:
                raise RecordUnavailable("conflicting-group-departure") from error
            if written:
                changed()
            break
        _, outcome = verified()
        if outcome[0] == "active":
            raise RecordUnavailable("unconfirmed-group-departure")
        return outcome

    def _append_member(
        self, group_id: str, entry: GroupEntry, check: MemberCheck | LeaveCheck,
    ) -> dict[str, GroupEntry]:
        fs = self._placement.fs()
        space = self._placement.write_space()
        if not space:
            raise RecordUnavailable("no-owner-home-space")
        spaces = tuple(dict.fromkeys((*self._placement.read_spaces(fs), space)))
        result: MemberResult

        def commit(values: dict[str, str]) -> None:
            nonlocal result
            live = self._read_files(fs, spaces, group_id, root_only=True, snapshot=(space, values))
            if isinstance(check, LeaveCheck):
                result = apply_self_leave(values, check, live, entry)
            else:
                result = apply_member_change(values, check, live, entry)

        try:
            stored = update_blocks(fs, space, group_id, commit, retry=False)
        except StorageError as error:
            if error.code == "stale-write":
                raise self.RetryMemberWrite from error
            raise
        if result is MemberResult.SUPERSEDED:
            raise MemberConflict("membership changed during the request; read and confirm again")
        if result is not MemberResult.INSERTED:
            return {}
        with after_save():
            saved = GroupEntry.from_line(stored[entry.entry_id])
            if saved is None or saved.entry_id != entry.entry_id or saved.conversation_id != group_id:
                raise RecordUnavailable("invalid-group-block")
            if self._on_commit is not None:
                self._on_commit(group_id, len(spaces) > 1, True)
        return {entry.entry_id: saved}

    def _append(
        self, group_id: str, entries: Sequence[GroupEntry], feed_block_id: str | None,
    ) -> dict[str, GroupEntry]:
        fs = self._placement.fs()
        space = self._placement.write_space()
        if not space:
            raise RecordUnavailable("no-owner-home-space")
        spaces = tuple(dict.fromkeys((*self._placement.read_spaces(fs), space)))
        existing = self._read_files(fs, spaces, group_id)
        if existing.pending:
            raise RecordUnavailable(ORGFS_CONTENT_PENDING)
        present = {entry.entry_id: entry for entry in existing.entries}
        fresh: dict[str, str] = {}
        for entry in entries:
            if entry.entry_id not in present:
                fresh.setdefault(entry.entry_id, entry.to_line().rstrip())
        if fresh:
            scoped = any(row.sender_join or (row.system and row.system.seat) for row in entries)
            shared = not existing.group_id and any(row.system and row.system.seat for row in existing.entries)
            if feed_block_id is None and not existing.group_id and not scoped and not shared:
                stored = append_blocks(fs, space, group_id, fresh)
            else:
                def commit(values: dict[str, str]) -> None:
                    live = self._read_files(fs, spaces, group_id, snapshot=(space, values))
                    if live.pending or live.group_id != existing.group_id:
                        raise RecordUnavailable("unresolved-group-association")
                    if not live.group_id and (shared or any(row.system and row.system.seat for row in entries)):
                        writer = live.root_writer
                        if not writer or any(row.writer != writer for row in entries):
                            raise RecordUnavailable("group-writer-mismatch")
                    for entry in entries:
                        if entry.entry_id not in fresh or entry.entry_id in values:
                            continue
                        if entry.sender_join:
                            self.require_post_membership(entry, live.state)
                        if entry.kind == "recap":
                            admission = live.first_admission
                            entry = replace(entry, recap_admission=admission.entry_id if admission else None)
                        if entry.system and entry.system.seat:
                            manager = live.state.member(entry.sender)
                            if not manager or not manager.manager or any(
                                row.system and row.system.scope not in (None, entry.system.scope)
                                for row in live.entries
                            ):
                                raise RecordUnavailable("group-admission-changed")
                        if live.group_id:
                            if live.state.member(entry.sender) is None:
                                raise self.MembershipChanged
                            joins = dict(live.state.join_ids)
                            if any(mid not in joins for mid in entry.mentions):
                                raise RecordUnavailable("group-mentions-changed")
                            entry = replace(entry, mention_joins=tuple(joins[mid] for mid in entry.mentions))
                        if feed_block_id is not None:
                            _check_continuation(entry, feed_block_id, live)
                        line = entry.to_line().rstrip()
                        if len(line.encode("utf-8")) > ENTRY_MAX_BYTES:
                            raise RecordUnavailable("group-entry-too-large")
                        values[entry.entry_id] = line

                stored = update_blocks(fs, space, group_id, commit)
            with after_save():
                for key in fresh:
                    item = GroupEntry.from_line(stored[key])
                    if item is None or item.conversation_id != group_id or item.entry_id != key:
                        raise RecordUnavailable("invalid-group-block")
                    present[key] = item
                if self._on_commit is not None:
                    first_order = min(present[key].order for key in fresh)
                    backfill = len(spaces) > 1 or bool(existing.entries and existing.entries[-1].order >= first_order)
                    if not backfill:
                        backfill = any(
                            (row := GroupEntry.from_line(line)) is not None
                            and row.conversation_id == group_id and row.order >= first_order
                            for key, line in stored.items() if key not in present
                        )
                    membership = any(present[key].system is not None for key in fresh)
                    self._on_commit(group_id, backfill, membership)
        return {entry.entry_id: present[entry.entry_id] for entry in entries}

    def _read_files(
        self, fs: Any, spaces: Sequence[str], group_id: str, *, root_only: bool = False,
        snapshot: tuple[str, dict[str, str]] | None = None,
    ) -> GroupRead:
        links = set()
        found: list[GroupEntry] = []
        results: dict[str, str] = {}
        overlay_sets: list[BlockOverlays] = []
        pending = False
        for space in spaces:
            try:
                values = snapshot[1] if snapshot and snapshot[0] == space else read_blocks(fs, space, group_id)
            except StorageError as error:
                if error.code != ORGFS_CONTENT_PENDING:
                    raise
                pending = True
                continue
            if "group" in values:
                links.add(values["group"])
            overlay_sets.append(parse_block_overlays(values))
            found.extend(_group_entries(group_id, values, results))
        overlays = merge_overlays(overlay_sets) if overlay_sets else EMPTY_OVERLAYS
        entries = ordered(found)
        if not links:
            return GroupRead(entries, pending, overlays, state=fold_group(entries),
                             member_results=tuple(results.items()))
        if root_only or any(entry.system for entry in entries):
            raise RecordUnavailable("invalid-group-association")
        try:
            metadata = [json.loads(value) for value in links]
        except (ValueError, RecursionError) as error:
            raise RecordUnavailable("invalid-group-association") from error
        if any(type(row["createdAtMs"]) is not int or row["createdAtMs"] < 0
               or not isinstance(row["title"], str) or not row["title"].strip() for row in metadata):
            raise RecordUnavailable("invalid-group-association")
        link = min(metadata, key=lambda row: row["createdAtMs"])
        root_id = link["groupId"]
        _require_group(root_id)
        if any(row["groupId"] != root_id or row["title"] != link["title"]
               or row["createdBy"] != link["createdBy"] for row in metadata):
            raise RecordUnavailable("conflicting-group-association")
        bind_root(group_id, root_id)
        root = self._read_files(fs, spaces, root_id, root_only=True)
        if root.state.created_by != link["createdBy"] or root.state.created_by is None:
            raise RecordUnavailable("missing-group-root")
        state = replace(root.state, title=link["title"], created_at_ms=link["createdAtMs"])
        return GroupRead(entries, pending or root.pending, overlays, root_id, state,
                         tuple(entry for entry in root.entries if entry.system))

    @staticmethod
    def _listing(fs: Any, space: str, path: str, *, recursive: bool) -> tuple[Any, ...]:
        try:
            return tuple(fs.listdir(space, path, recursive=recursive))
        except StorageError as error:
            if error.code == "unknown-doc":
                return ()
            raise


__all__ = ["FeedReplyUnavailable", "GROUPS_ROOT", "GroupLog", "GroupPlacement"]
