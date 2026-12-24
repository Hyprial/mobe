# Stored writes (#1550 G3): ``StoredWrites`` is the declared, optional
# capability of a document store whose write reply carries the durable text.
# It is a nominal base class, so a wrapper that only forwards unknown
# attributes does not have it.  An implementation whose ``write_text`` is
# replaced or overridden must answer False from ``stored_writes_available``;
# callers then use ``write_text`` and a real durable read.
# Document changes (#1667): ``DocumentChanges`` is optional in the same way.  A
# caller whose store lacks it reads whole documents, as before.
"""Local, per-space storage contracts; not a wire or freshness proof."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal, Protocol


LEFT_ORGS_RELPATH = "state/tailcat/left-orgs.json"


def left_orgs_path(home: Path) -> Path:
    return Path(home) / LEFT_ORGS_RELPATH


def read_left_orgs(home: Path) -> list[str]:
    """The orgs this node has left; an absent or corrupt file means none."""
    try:
        value = json.loads(left_orgs_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return sorted({org for org in value if isinstance(org, str)})


class PathRules(Protocol):
    """Per-space path write rules and shared directories supplied by a caller."""

    def writer(self, path: str, space_owner: str) -> str | None:
        """Principal allowed to write at *path*; None where no rule names a writer."""

    def shared(self, path: str | None) -> bool:
        """Whether *path* is a shared directory that every member depends on."""


class StorageError(Exception):
    """A stable, wire-compatible orgfs error."""

    code: str
    details: dict[str, object]

    def __init__(self, code: str, details: dict[str, object] | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        self.message = str(self.details.pop("message", None) or code)
        super().__init__(code if self.message == code else f"{code}: {self.message}")


AccessMode = Literal["ro", "rw"]


@dataclass(frozen=True, slots=True)
class StoredWrite:
    """A committed write's version and verified durable text, or None if unverified."""

    version: str
    text: str | None


class StoredWrites(ABC):
    """Optional capability: a text write that answers what is durably stored."""

    @abstractmethod
    def stored_writes_available(self) -> bool:
        """Whether ``write_text_stored`` is equivalent to this object's ``write_text``."""

    @abstractmethod
    def write_text_stored(
        self,
        space_id: str,
        node: str,
        content: str,
        *,
        base_version: str | None = None,
        expect_version: str | None = None,
        create_only: bool = False,
        blocks: bool = False,
        atomic_json: bool = False,
        guards: tuple[tuple[str, str | None], ...] | None = (),
    ) -> StoredWrite:
        """Write like ``write_text`` and answer the text rebuilt from the durable store."""


DocumentSink = Callable[[str, frozenset[str] | None], None]


class DocumentWatch(ABC):
    """One registered sink; ``close`` ends it and may be called again."""

    @abstractmethod
    def close(self) -> None:
        """Stop the notices; one already being delivered may still arrive."""


@dataclass(frozen=True, slots=True)
class BlockRead:
    """Blocks of one document since ``cursor``; all of them when ``full``.

    ``pending`` means the content has not all arrived: nothing was read and
    the cursor is the caller's own.
    """

    cursor: object | None
    full: bool
    blocks: Mapping[str, str]
    removed: frozenset[str]
    pending: bool


class DocumentChanges(ABC):
    """Optional capability: notices of committed changes, and reads of only those."""

    @abstractmethod
    def watch_documents(self, prefix: str, sink: DocumentSink) -> DocumentWatch:
        """Call ``sink(space_id, paths)`` after each commit that changed a path under ``prefix``.

        ``None`` instead of paths means any document may have changed.  The
        sink runs inside the commit's lock: it may count and set an event, and
        must not read, wait or take a lock that a reader holds.
        """

    @abstractmethod
    def read_blocks_since(self, space_id: str, path: str, cursor: object | None = None) -> BlockRead:
        """Read the blocks changed since ``cursor``, or all when it no longer applies."""


@dataclass(frozen=True, slots=True)
class SpaceMember:
    principal: str
    mode: AccessMode
    added_by: str
    added_at: str
    removed_at: str | None


@dataclass(frozen=True, slots=True)
class SpaceMembersSnapshot:
    """Rows and revision of one committed local view, including removed rows.

    Revision covers membership, modes, and join/removal evidence. It can also
    change on other space metadata commits. It is opaque, not ordered, and
    says nothing about freshness at another replica.
    """

    space_id: str
    owner: str
    revision: str
    rows: tuple[SpaceMember, ...]


@dataclass(frozen=True, slots=True)
class SpaceProtectedDocument:
    """Additional author restriction on one existing protected text document."""

    path: str
    node_id: str
    doc_id: str
    authors: tuple[str, ...]

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (self.path, self.node_id, self.doc_id)):
            raise ValueError("invalid protected document binding")
        object.__setattr__(self, "authors", _protected_authors(self.authors))


def _protected_authors(authors: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(authors, (tuple, list)) or any(
        not isinstance(author, str) or not author for author in authors
    ) or len(set(authors)) != len(authors):
        raise ValueError("invalid protected authors")
    return tuple(sorted(authors))


@dataclass(frozen=True, slots=True)
class SpaceProtectedSection:
    """Bind a protected directory root and restrict its descendants' writers."""

    root_path: str
    root_node_id: str
    root_author: str
    authors: tuple[str, ...]

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (
            self.root_path, self.root_node_id, self.root_author,
        )):
            raise ValueError("invalid protected section binding")
        object.__setattr__(self, "authors", _protected_authors(self.authors))


@dataclass(frozen=True, slots=True)
class SpaceAdmissionSnapshot:
    """One complete replacement of the local space's member access modes.

    Omitted principals are not admitted by this description. An installed
    description can narrow but not widen committed membership. Protection
    rules independent of these modes still apply.
    """

    space_id: str
    owner: str
    version: int
    member_revision: str
    members: tuple[tuple[str, AccessMode], ...]
    documents: tuple[SpaceProtectedDocument, ...] = ()
    sections: tuple[SpaceProtectedSection, ...] = ()

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (
            self.space_id, self.owner, self.member_revision,
        )) or type(self.version) is not int or self.version <= 0:
            raise ValueError("invalid admission snapshot identity or revision")
        modes: dict[str, AccessMode] = {}
        for principal, mode in self.members:
            if not isinstance(principal, str) or not principal or principal in modes:
                raise ValueError("invalid or duplicate admission principal")
            if mode not in ("ro", "rw"):
                raise ValueError("invalid admission mode")
            modes[principal] = mode
        object.__setattr__(self, "members", tuple(sorted(modes.items())))
        documents = tuple(self.documents)
        if any(type(rule) is not SpaceProtectedDocument for rule in documents) or any(
            len({getattr(rule, key) for rule in documents}) != len(documents)
            for key in ("path", "node_id", "doc_id")
        ):
            raise ValueError("invalid or duplicated protected document binding")
        object.__setattr__(self, "documents", tuple(sorted(documents, key=lambda rule: rule.path)))
        sections = tuple(self.sections)
        if any(type(rule) is not SpaceProtectedSection for rule in sections) or any(
            len({getattr(rule, key) for rule in sections}) != len(sections)
            for key in ("root_path", "root_node_id")
        ):
            raise ValueError("invalid or duplicated protected section binding")
        object.__setattr__(self, "sections", tuple(sorted(sections, key=lambda rule: rule.root_path)))

    @property
    def digest(self) -> str:
        """Identify the locally installed description after a lost reply."""
        fields = (self.space_id, self.owner, self.version, self.member_revision, self.members)
        if self.documents:
            fields += (tuple((rule.path, rule.node_id, rule.doc_id, rule.authors) for rule in self.documents),)
        if self.sections:
            fields += ({"sections": tuple(
                (rule.root_path, rule.root_node_id, rule.root_author, rule.authors) for rule in self.sections
            )},)
        encoded = json.dumps(fields, separators=(",", ":")).encode("ascii")
        return sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class OwnerFileSnapshot:
    path: str
    content: str
    modified_by: str
    recorded_authors: tuple[str, ...]
