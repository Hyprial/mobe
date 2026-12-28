# Decision (#2837, coordinator ruling t1rd, 2026-12-24):
# - A sub-organization uses the network of its parent.  Its directory names that
#   network in a document that arrives after the join began, so the org join
#   passes the network from the invitation (``TailnetDeviceOwners.place``).
# - A join by id alone is checked against every roster this device holds.  An
#   ACL space needs its directory here.  A directory that is no network of its
#   own needs suppliers that no roster marks removed.  Otherwise the user joins
#   the organization.  Other spaces are not affected.
# Decision record (#1808, O1):
# - The two limits are those of the transport authority.  It offers no public
#   face for them, so they are named here and
#   ``tests/daemon/orgfs/binding/test_capacity.py`` keeps them equal.
# - Roster device check (coordinator ruling t1rd, 2026-12-24): a space of an
#   organization checks devices against the roster of that organization.  Only
#   a row that says ``tombstone`` removes a device; a missing row, a failed
#   read or an expired lease does not, and the last removal seen is kept
#   while the roster cannot be read.  Finding the organization can read a file
#   whose content is missing here; the search for a holder then asks this check
#   again, so a nested call answers from what is known.  Removals are read
#   through their own cache: a read for them must not decide how old the roster
#   is that the member check sees, or a device that just joined is refused.
#   Once a read for them failed, the pause of the member check holds for them.
#   The organization found for a space is kept with the roster it was found
#   under, so an answer that arrives late never counts for a newer roster.  It
#   is looked up again after the lifetime of a roster, also while no roster can
#   be read; a failed search is repeated after a short wait.
# - Removals after a restart (coordinator ruling t1rd, 2026-12-25): until the
#   sidecar answers, removals come from the roster it stored on this disk.  That
#   file is read before the first answer and after each failed read, and it only
#   refuses devices: whether a device is a member still needs an answer.  An
#   answer always replaces what the file said, also with a lower revision, as
#   after leaving an organization and joining it again.  After an answer, the
#   file counts for that organization only with a higher revision.
"""What the daemon tells OrgFS before it binds its spaces (#1808, O1)."""

from __future__ import annotations

from collections.abc import Callable
from threading import Event, Lock, local
import time
from typing import Any

from mobe.core.app.application.netendpoints.org_admission import _admission_scope
from mobe.core.app.composition.cells import CellSpaces
from mobe.core.edge.adapters.storage.replicated_spaces.interface import ORG_JOIN_REQUIRED, OrgFsError
from mobe.core.runtime.ports import MembershipSnapshot
from mobe.identity import is_org_acl_space, is_org_directory_space
from mobe.kernel import canonical_user_uri, capped_exponential

TRANSPORT_DECLARATIONS = 1024
TRANSPORT_CALLBACK_REGISTRATIONS = 512


def registration_room(
    transport: Any, *, declarations: int = TRANSPORT_DECLARATIONS,
) -> Callable[[], tuple[int, int]] | None:
    """Free declarations and callback registrations; None for a transport without limits.

    The projection does not count rebuild hooks, declarations in progress or
    hooks of other owners.  OrgFS adds its own hooks and keeps a reserve.
    """

    projection = getattr(transport, "projection", None)
    callbacks = getattr(transport, "callback_pool_snapshot", None)
    if projection is None or callbacks is None:
        return None

    def room() -> tuple[int, int]:
        pool = callbacks()
        return (
            declarations - projection().registrations - pool.retired,
            TRANSPORT_CALLBACK_REGISTRATIONS - pool.registrations,
        )

    return room


class OrganizationUnread(Exception):
    """The organization cannot be read now; ``directory`` is the directory known for the space, or the space."""

    def __init__(self, directory: str, error: Exception) -> None:
        super().__init__(str(error))
        self.directory = directory


def _directory_of(fs: Any, spaces: Any, space_id: str) -> str:
    directories = [space.space_id for space in spaces if fs.space_meta(space.space_id).get("aclSpaceId") == space_id]
    return directories[0] if len(directories) == 1 else space_id


def space_tailnet(fs: Any, space_id: str) -> str | None:
    """The tailnet of the organization a directory or ACL space belongs to; None for any other space."""

    spaces, known = fs.spaces(), space_id
    if space_id not in {space.space_id for space in spaces}:
        known = _directory_of(fs, spaces, space_id)
        if known == space_id:
            return space_id
    try:
        return _admission_scope(fs, known)[1]
    except OrgFsError as error:
        if error.code == "unknown-space":
            return None
        raise OrganizationUnread(_directory_of(fs, spaces, space_id), error) from error


def unplaced_space_refusal(
    tailnet_of: Callable[[str], str | None], space_id: str, name: object, asked: frozenset[str],
    rosters: dict[str, frozenset[str]],
) -> str | None:
    """Refuse a space of an organization that was joined by id while its network is not known."""

    if not isinstance(name, str):
        return None
    if is_org_acl_space(name):
        try:
            known = tailnet_of(space_id) != space_id
        except OrganizationUnread as unread:
            known = unread.directory != space_id
        return None if known else ORG_JOIN_REQUIRED
    if is_org_directory_space(name) and space_id not in rosters and any(asked & gone for gone in rosters.values()):
        return ORG_JOIN_REQUIRED
    return None


def spaces_bound_first(fs: Any) -> tuple[str, ...]:
    """Personal spaces, then org directories and their ACL spaces.

    Conversations live in these two kinds of space, so they come before the
    others when the transport cannot hold every space.
    """

    homes = tuple(ref.space_id for ref in CellSpaces(fs).home_spaces())
    orgs = tuple(
        info.space_id for info in fs.spaces()
        if is_org_directory_space(info.name) or is_org_acl_space(info.name)
    )
    return homes + orgs


_TAILNET_OWNERS_TTL_S = 5.0
_TAILNET_STATUS_TIMEOUT_S = 2.0
_SPACE_TAILNET_RETRY_S = 1.0


class TailnetDeviceOwners:
    """``node -> user principal`` from the active tailnet roster (node gate bootstrap)."""

    def __init__(
        self,
        status: Callable[[], MembershipSnapshot | dict[str, Any]],
        *,
        ttl: float = _TAILNET_OWNERS_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[..., None] | None = None,
        tailnet_of: Callable[[str], str | None] | None = None,
        stored: Callable[[], dict[str, tuple[int, frozenset[str]]] | None] | None = None,
    ) -> None:
        self._status = status
        self._stored = stored
        self._recalled = stored is None
        self._answers = 0
        self._revisions: dict[str, int] = {}
        self._tailnet_of = tailnet_of
        self._tailnets: dict[str, tuple[object, str | None, float]] = {}
        self._unresolved: set[str] = set()
        self._resolving = local()
        self._removals = None if tailnet_of is None else TailnetDeviceOwners(
            status, ttl=ttl, clock=clock, log=log, stored=stored,
        )
        self._removed: dict[str, frozenset[str]] = {}
        self._placed: dict[str, str] = {}
        self._ttl = ttl
        self._clock = clock
        self._log = log
        self._lock = Lock()
        self._owners: dict[str, str | None] = {}
        self._expires = float("-inf")
        self._failures = 0
        self._retry_at = float("-inf")
        self._refreshing: Event | None = None

    def __call__(self, node: str) -> str | None:
        return self.lookup_with_status(node)[0]

    def lookup_with_status(self, node: str) -> tuple[str | None, bool]:
        """Return the owner and whether this lookup lacked a readable roster."""

        owners = self._current()
        return (None, True) if owners is None else (owners.get(node), False)

    def removed_devices(self, space_id: str, *, fresh: bool = False) -> frozenset[str]:
        """The devices marked removed in the roster of the organization ``space_id`` belongs to."""

        if self._tailnet_of is None or self._removals is None:
            return frozenset()
        if not self._removals._recalled:
            self._removals._recall()
        if self._clock() >= self._retry_at or not self._removals._failures:
            self._removals._current()
        with self._removals._lock:
            removed = self._removals._removed
        if not any(removed.values()):
            return frozenset()
        roster, tailnet, until = self._tailnets.get(space_id, (None, space_id, 0.0))
        due = fresh or roster is not removed or self._clock() >= until
        if due and not getattr(self._resolving, "active", False):
            self._resolving.active = True
            until, found, directory = self._clock() + self._ttl, False, space_id
            try:
                tailnet, found = self._tailnet_of(space_id), True
                self._unresolved.discard(space_id)
            except Exception as exc:  # noqa: BLE001 - the last known organization of the space stands
                until, directory = self._clock() + _SPACE_TAILNET_RETRY_S, getattr(exc, "directory", space_id)
                if space_id not in self._unresolved:
                    self._unresolved.add(space_id)
                    self._emit("orgfs.gate.space-tailnet-unresolved", spaceId=space_id, detail=str(exc))
            finally:
                self._resolving.active = False
            with self._lock:
                if not found:
                    tailnet = self._tailnets.get(space_id, (None, space_id))[1]
                    tailnet = directory if tailnet == space_id else tailnet
                self._tailnets[space_id] = (removed, tailnet, until)
        return removed.get(self._placed.get(tailnet or "", tailnet or ""), frozenset())

    def place(self, space_id: str, tailnet_id: str) -> None:
        """Name the network of an organization whose directory cannot tell it yet."""

        self._placed[space_id] = tailnet_id

    def join_refusal(self, space_id: str, name: object, asked: frozenset[str]) -> str | None:
        """Why a space that ``asked`` filled must not be listed; None to list it."""

        if asked & self.removed_devices(space_id, fresh=True):
            return "supplier-not-member"
        if self._tailnet_of is None or self._removals is None or space_id in self._placed:
            return None
        return unplaced_space_refusal(self._tailnet_of, space_id, name, asked, self._removals._removed)

    def _current(self) -> dict[str, str | None] | None:
        with self._lock:
            now = self._clock()
            if now < self._expires:
                return self._owners
            if now < self._retry_at:
                return None
            leader = self._refreshing is None
            if self._refreshing is None:
                self._refreshing = Event()
            pending = self._refreshing
        if not leader:
            if not pending.wait(_TAILNET_STATUS_TIMEOUT_S):
                return None
            with self._lock:
                if self._clock() < self._expires:
                    return self._owners
                return None if self._failures else {}
        try:
            return self._refresh()
        finally:
            with self._lock:
                pending.set()
                self._refreshing = None

    def _refresh(self) -> dict[str, str | None] | None:
        try:
            status = self._status()
            unavailable = isinstance(status, MembershipSnapshot) and status.source == "unavailable"
            owners = None if unavailable else self._parse(status)
        except Exception as exc:  # noqa: BLE001 - an unreadable roster gives no hint
            self._record_failure(
                code=getattr(exc, "code", type(exc).__name__),
                cause=getattr(exc, "cause", None),
            )
            return None
        if owners is None:
            self._record_failure(code="unavailable")
            return None
        rows = status.to_dict() if isinstance(status, MembershipSnapshot) else status
        removed = {
            str(row.get("tailnetId")): frozenset(
                member["deviceId"] for member in row.get("members") or ()
                if member.get("state") == "tombstone" and member.get("deviceId")
            ) | frozenset(row.get("removedDeviceIds") or ()) for row in rows.get("tailnets") or ()
        }
        with self._lock:
            self._owners = owners
            self._removed = removed
            self._revisions = {str(row.get("tailnetId")): row.get("revision") or 0 for row in rows.get("tailnets") or ()}
            self._answers += 1
            self._expires = self._clock() + self._ttl
            self._failures = 0
            self._retry_at = float("-inf")
            return owners

    def _record_failure(self, *, code: str, cause: str | None = None) -> None:
        with self._lock:
            self._failures += 1
            delay = capped_exponential(1.0, 5.0, self._failures - 1)
            self._retry_at = self._clock() + delay
        fields: dict[str, object] = {"code": code}
        if cause is not None:
            fields["cause"] = cause
        self._emit("orgfs.gate.roster-unavailable", **fields)
        if self._tailnet_of is None:
            self._recall()

    def _recall(self) -> None:
        """Take the removals of the stored roster; keep what is known where the file is not newer or unreadable."""

        if self._stored is None:
            return
        with self._lock:
            answers = self._answers
        try:
            stored = self._stored()
        except Exception as exc:  # noqa: BLE001 - an unreadable file removes nobody and restores nobody
            self._emit("orgfs.gate.stored-roster-unreadable", code=getattr(exc, "code", type(exc).__name__))
            stored = None
        with self._lock:
            self._recalled = True
            if stored is None or self._answers != answers:
                return
            known = {tailnet for tailnet, (revision, _) in stored.items() if revision <= self._revisions.get(tailnet, -1)}
            removed = {
                tailnet: self._removed.get(tailnet, frozenset()) if tailnet in known else devices
                for tailnet, (_, devices) in stored.items()
            }
            self._revisions = {
                tailnet: self._revisions[tailnet] if tailnet in known else revision
                for tailnet, (revision, _) in stored.items()
            }
            if removed != self._removed:
                self._removed = removed

    def _parse(self, status: MembershipSnapshot | dict[str, Any]) -> dict[str, str | None]:
        from mobe.core.edge.services.tailnet import active_members

        owners: dict[str, str | None] = {}
        members = list(active_members(status))
        if isinstance(status, MembershipSnapshot):
            members.extend(row.replica_peer.to_dict() for row in status.tailnets if row.replica_peer)
        for member in members:
            device = member.get("deviceId")
            owner = member.get("owner")
            if not isinstance(device, str) or not device or not isinstance(owner, str) or not owner:
                continue
            principal = owner if owner.startswith("user:") else canonical_user_uri(owner)
            if device in owners and owners[device] != principal:
                self._emit("orgfs.gate.roster-conflict", deviceId=device)
                owners[device] = None
            elif device not in owners:
                owners[device] = principal
        return owners

    def _emit(self, event: str, **fields: object) -> None:
        if self._log is not None:
            self._log("warn", event, **fields)


__all__ = [
    "OrganizationUnread", "TRANSPORT_CALLBACK_REGISTRATIONS", "TRANSPORT_DECLARATIONS",
    "TailnetDeviceOwners",
    "registration_room", "space_tailnet", "spaces_bound_first", "unplaced_space_refusal",
]
