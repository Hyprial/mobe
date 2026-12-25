# Decision record (phase D, package D4b, 2026-11-25):
# - Design §1.1: ``remove`` takes keyword ``permanent`` (default a soft
#   removal into the trash); ``restore`` has no ``version`` (restoring by
#   version left with the history, design §6 / Q5).
# - Design §1.1 / §4.6: ``SpaceStatus`` is the state host's status and the
#   only status type; the journal fields left with the journal store.
# - The journal-only codes ``log-key-conflict``, ``purged``,
#   ``snapshot-barrier`` and ``stale-plan`` have no producer and are not
#   registered; the frozen kernel vocabulary is left to the integrator.
# - Package F7 (ruling 7): an error without an explanation shows only its
#   code (``unknown-doc``, not ``unknown-doc: unknown-doc``); an explanation
#   equal to the code counts as none, so a re-raise that forwards
#   ``message`` keeps the short form.
"""Public API for the org shared-folder document store.

The protocol in this module is deliberately dependency free.  The concrete
implementation lives in :mod:`mobe.orgfs.docs`; this keeps the daemon and
future store implementations from having to import the tree engine.
"""

from __future__ import annotations


from dataclasses import dataclass, field
from typing import Callable, Literal, Mapping, Protocol

from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot, StorageError
from mobe.kernel import ipc_errors

NodeRef = str
NodeKind = Literal["dir", "doc", "blob"]
MemberMode = Literal["ro", "rw"]
ChangeKind = Literal["created", "modified", "moved", "removed", "restored"]


OWNER_HOME_KIND = "mobe-owner-home"
OWNER_HOME_NAME = "mobe-home"


class OrgFsError(StorageError):
    """A storage error in the OrgFS vocabulary."""


def require_space_owner(author: str, space: SpaceInfo) -> None:
    """Apply the single OrgFS owner rule to a space-scoped operation."""

    if author != space.owner:
        raise OrgFsError("not-owner", {"spaceId": space.space_id})


ORG_JOIN_REQUIRED = "org-join-required"

#: Every OrgFsError code a producer may raise.  orgfs codes were inline
#: string literals with no enumeration; this registry (design
#: docs/notes/orgfs-uri/design.md §5) retro-covers them and adds the URI codes.
#: A gate test parses src/mobe/orgfs for every OrgFsError(<code>, ...) call
#: (literal or ipc_errors constant) and asserts membership, so a new code must
#: be registered here or CI is red.  Proto-facing codes come from ipc_errors.
ORGFS_ERROR_CODES = frozenset(
    {
        "already-exists",
        "ambiguous-path",
        "ambiguous-space",
        "blob-unavailable",
        "checkout-io",
        "closed",
        ipc_errors.ORGFS_CONTENT_PENDING,
        ipc_errors.ORGFS_CROSS_SPACE_URI,
        "invalid-argument",
        ipc_errors.ORGFS_INVALID_URI,
        ipc_errors.ORGFS_SPACES_FULL,
        "no-holder-online",
        "not-a-member",
        "not-owner",
        "out-of-range",
        "protected-path",
        "resource-exhausted",
        "space-purge-incomplete",
        "space-purge-refused",
        "stale-write",
        "too-large",
        "unknown-blob",
        "unknown-doc",
        "unknown-space",
        "unavailable",
        "unsafe-space-path",
    }
)


@dataclass(frozen=True, slots=True)
class SpaceInfo:
    space_id: str
    name: str
    owner: str
    created_at: str


@dataclass(frozen=True, slots=True)
class MemberInfo:
    space_id: str
    user: str
    mode: MemberMode
    added_by: str
    added_at: str


@dataclass(frozen=True, slots=True)
class NodeInfo:
    space_id: str
    node_id: str
    kind: NodeKind
    name: str
    path: str
    size: int | None
    blob_hash: str | None
    doc_id: str | None
    version: str
    modified_by: str
    modified_via: str | None
    name_conflict: bool
    deleted: bool
    content_state: Literal["arrived", "pending", "unverifiable"] | None = None
    # Canonical ``orgfs:<owner>:<spaceId>:<nodeId>`` — always populated by
    # the two NodeInfo constructors (docs.py ``_node_info``/``_snapshot_info``)
    # through the single ``_node_uri`` producer.  Keyword-only so it appends
    # after the defaulted D4 ``content_state`` without a default of its own
    # (no-fallback rule: an optional field is a compat shim in disguise).
    uri: str = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class TextReadSnapshot:
    """One immutable observation. Recorded authors are unsigned storage metadata.

    ``atomic_json`` says that the document is stored as one whole JSON value.
    """

    content: str
    version: str
    node: NodeInfo
    content_revision: str | None = None
    recorded_authors: tuple[str, ...] = ()
    atomic_json: bool = False


@dataclass(frozen=True, slots=True)
class ChangeEvent:
    """One committed change of a node.

    ``entries`` names the changed keys of a block document, taken from the map
    itself.  ``None`` means the keys are not known and the document must be
    compared again.
    """

    space_id: str
    kind: ChangeKind
    node: NodeInfo
    old_path: str | None
    entries: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class SpaceStatus:
    """Design §1.1 space status: sync state, online holders and held content.

    ``synced`` is decided by observations of current members' online nodes.
    ``rejected_updates`` counts updates this node refused (admission
    rejections and broadcasts from a node whose owner is not a current
    member), not updates it is missing.  ``sync_blocked`` names why this node
    does not sync the space at all; None when it does or is offline.
    """

    space_id: str
    synced: bool | None
    holders_online: tuple[str, ...]
    content_pending: int
    rejected_updates: int
    sync_blocked: str | None = None


class Registration(Protocol):
    def close(self) -> None: ...


class OrgFs(Protocol):
    def create_space(self, name: str, *, space_id: str | None = None) -> SpaceInfo: ...

    def spaces(self) -> tuple[SpaceInfo, ...]: ...

    def has_refused_space(self, space_id: str | None = None) -> bool:
        """Check an exact startup refusal, or any refusal that could hold current data."""
        ...

    def space_meta(self, space_id: str) -> Mapping[str, object]: ...

    def update_space_meta(
        self, space_id: str, values: Mapping[str, object]
    ) -> Mapping[str, object]: ...

    def invite(
        self, space_id: str, user: str, mode: MemberMode = "rw"
    ) -> MemberInfo: ...

    def invite_if_member_row(
        self, space_id: str, user: str, mode: MemberMode, *, expected: SpaceMember | None, added_at: str,
    ) -> SpaceMember:
        """Create an exact new generation if the committed row is absent or matches a tombstone."""
        ...

    def remove_member(self, space_id: str, user: str, *, expected: SpaceMember | None = None) -> None: ...

    def members(self, space_id: str) -> tuple[MemberInfo, ...]: ...

    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot: ...

    def join(self, space_id: str, *, timeout: float | None = None, tailnet_id: str | None = None) -> SpaceInfo:
        """Join a space; ``tailnet_id`` names the network of an organization that does not own one."""
        ...

    def resolve(self, space_id: str, path: str) -> tuple[NodeInfo, ...]: ...

    def document_replica(self, space_id: str, node_id: str, version: str, content: str) -> str | None: ...

    def stat(self, space_id: str, node: NodeRef) -> NodeInfo: ...

    def listdir(
        self, space_id: str, node: NodeRef, *, recursive: bool = False
    ) -> tuple[NodeInfo, ...]: ...

    def read_text(self, space_id: str, node: NodeRef) -> tuple[str, str]: ...

    def read_text_snapshot(
        self, space_id: str, node: NodeRef, *, include_recorded_authors: bool = False
    ) -> TextReadSnapshot: ...

    def document_authors(self, space_id: str, node: NodeRef) -> tuple[str, ...]: ...

    def write_text(
        self,
        space_id: str,
        node: NodeRef,
        content: str,
        *,
        base_version: str | None = None,
        expect_version: str | None = None,
        create_only: bool = False,
        blocks: bool = False,
        atomic_json: bool = False,
    ) -> NodeInfo: ...

    def read_bytes(self, space_id: str, node: NodeRef) -> bytes: ...

    def write_bytes(
        self,
        space_id: str,
        node: NodeRef,
        content: bytes,
        *,
        expect_version: str | None = None,
    ) -> NodeInfo: ...

    def mkdir(self, space_id: str, path: str) -> NodeInfo: ...

    def move(
        self, space_id: str, source: NodeRef, destination: NodeRef
    ) -> NodeInfo: ...

    def remove(
        self,
        space_id: str,
        node: NodeRef,
        *,
        permanent: bool = False,
        expect_version: str | None = None,
    ) -> None: ...

    def watch(
        self, space_id: str, glob: str, callback: Callable[[ChangeEvent], None]
    ) -> Registration: ...

    def trash(self, space_id: str, limit: int = 100) -> tuple[NodeInfo, ...]: ...

    def restore(
        self, space_id: str, node: NodeRef, *, recursive: bool = True
    ) -> NodeInfo: ...

    def status(self, space_id: str) -> SpaceStatus: ...

    def checkout(self, space_id: str, enabled: bool) -> Mapping[str, object]: ...
