# Decision notes (service grant integration fix, 2026-11-27):
# - Service-grant documents live at directory/service-grants/<owner>/<grantId>.json
#   in the org's directory space, a protected section whose author must be the
#   path owner. Their storage methods are one group, moved here whole out of
#   the directory store module, which had no room left under the line limit;
#   the store inherits them, so every caller keeps calling the store.
# - The group relies on four things the store owns: the facade (_fs), the
#   space lookup (_space_id, _space_owner), owner-scoped directory creation
#   (_mkdir_if_absent) and the doc-id mismatch warning. It defines none of them.
# - remove_service_grant deletes one of the caller's own documents; OrgFS's
#   protected-section rule is what refuses anyone else. An absent document is
#   False, not an error, so a cleanup that races another cleanup is harmless.
# - service_grant_ids lists the names of one owner's documents from one
#   listing, without reading any of them: it is what a document count costs.
# - A path's owner and document name must pass identity's grant path segment
#   rule (SealedEnvelope.service_grant_path_segment), the rule the domain
#   models apply, so the store never writes a path the envelope would refuse.
#   SERVICE_GRANTS_DIR is defined here and nowhere else.
# - OrgFS protocol 3 (2026-11-27): ``unknown-doc`` is a harmless disappearance
#   race, but every other OrgFS read failure propagates. In particular,
#   ``content-pending`` means temporarily unreadable, never an absent grant;
#   recipients retain their prior answer and exposers tighten at upper layers.
"""Owner-scoped service-grant documents in an org directory space."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol

from mobe.core.domain.cells.model import Cell
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFs, OrgFsError
from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot
from mobe.identity import (
    SealedEnvelope,
    directory_owner_principal,
    normalize_issuer,
    org_space_name,
    protected_directory_doc_id,
    protected_directory_node_id,
)
from mobe.kernel import canonical_user_uri, is_user_id_segment, parse_user_uri

SERVICE_GRANTS_DIR = "directory/service-grants"
SERVICE_GRANT_MAX_BYTES = 64 * 1024


class ServiceGrantDocuments:
    """The service-grant document methods of the OrgFS directory store."""

    _fs: OrgFs

    def put_service_grant(
        self, org: str, owner: str, grant_id: str, record: Mapping[str, Any]
    ) -> None:
        """Write one owner-scoped service grant under ``directory/service-grants/<owner>/``."""

        bare, path = self._service_grant_path(owner, grant_id)
        space_id = self._space_id(org)
        self._mkdir_if_absent(space_id, f"{SERVICE_GRANTS_DIR}/{bare}")
        payload = json.dumps(dict(record), sort_keys=True, separators=(",", ":"))
        self._fs.write_text(space_id, path, payload)

    def remove_service_grant(self, org: str, owner: str, grant_id: str) -> bool:
        """Delete one owner-scoped service grant; ``False`` when it was already absent."""

        _bare, path = self._service_grant_path(owner, grant_id)
        try:
            self._fs.remove(self._space_id(org), path)
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return False
            raise
        return True

    def service_grant_ids(self, org: str, owner: str) -> list[str]:
        """The grant ids of every document in ``owner``'s grants directory, none of them read."""

        bare = self._bare_owner_segment(owner)
        try:
            entries = self._fs.listdir(self._space_id(org), f"{SERVICE_GRANTS_DIR}/{bare}")
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return []
            raise
        return sorted(
            entry.name.removesuffix(".json")
            for entry in entries
            if entry.kind == "doc" and entry.name.endswith(".json")
        )

    def read_service_grant(self, org: str, owner: str, grant_id: str) -> dict[str, Any] | None:
        """Read a grant whose document ID and recorded author match its protected path."""

        bare, path = self._service_grant_path(owner, grant_id)
        space_id = self._space_id(org)
        try:
            entry = self._fs.stat(space_id, path)
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return None
            raise
        if entry.kind != "doc":
            return None
        return self._read_verified_service_grant(
            space_id, path, entry, directory_owner_principal(bare)
        )

    def service_grant_exists(self, org: str, owner: str, grant_id: str) -> bool:
        """Return whether a document exists at the owner's grant path, readable or not."""

        try:
            return self._fs.stat(self._space_id(org), self._service_grant_path(owner, grant_id)[1]).kind == "doc"
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return False
            raise

    def list_service_grants(
        self, org: str, *, owner: str | None = None
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """List grants whose document IDs and recorded authors match their protected paths."""

        space_id = self._space_id(org)
        if owner is not None:
            bare = self._bare_owner_segment(owner)
            targets = [(bare, f"{SERVICE_GRANTS_DIR}/{bare}")]
        else:
            try:
                owner_entries = self._fs.listdir(space_id, SERVICE_GRANTS_DIR)
            except OrgFsError as error:
                if error.code == "unknown-doc":
                    return []
                raise
            targets = []
            for item in owner_entries:
                if item.kind == "dir":
                    try:
                        if self._bare_owner_segment(item.name) == item.name:
                            targets.append((item.name, f"id:{item.node_id}"))
                    except ValueError:
                        continue
        results: list[tuple[str, str, dict[str, Any]]] = []
        for bare, ref in targets:
            try:
                principal = directory_owner_principal(bare)
                docs = self._fs.listdir(space_id, ref)
            except OrgFsError as error:
                if error.code == "unknown-doc":
                    continue
                raise
            except ValueError:
                continue
            for entry in docs:
                if entry.kind != "doc" or not entry.name.endswith(".json"):
                    continue
                path = f"{SERVICE_GRANTS_DIR}/{bare}/{entry.name}"
                rec = self._read_verified_service_grant(space_id, path, entry, principal)
                if rec is not None:
                    results.append((bare, entry.name.removesuffix(".json"), rec))
        return sorted(results, key=lambda item: (item[0], item[1]))

    @staticmethod
    def _bare_owner_segment(owner: str) -> str:
        bare = parse_user_uri(directory_owner_principal(owner))
        if not SealedEnvelope.service_grant_path_segment(bare):
            raise ValueError("service grant owner is not a safe path segment")
        return bare

    @classmethod
    def _service_grant_path(cls, owner: str, grant_id: str) -> tuple[str, str]:
        bare = cls._bare_owner_segment(owner)
        if not SealedEnvelope.service_grant_path_segment(grant_id):
            raise ValueError("service grant id is not a safe path segment")
        return bare, f"{SERVICE_GRANTS_DIR}/{bare}/{grant_id}.json"

    def _read_verified_service_grant(
        self, space_id: str, path: str, entry: Any, path_principal: str
    ) -> dict[str, Any] | None:
        node_id, doc_id = entry.node_id, entry.doc_id
        if entry.size is None or entry.size > SERVICE_GRANT_MAX_BYTES:
            return None
        try:
            expected = protected_directory_doc_id(
                space_id, path, space_owner=self._space_owner(space_id)
            )
            if doc_id != expected:
                self._warn_doc_id_mismatch(path, expected=expected, actual=doc_id)
                return None
            snapshot = self._fs.read_text_snapshot(
                space_id, f"id:{node_id}", include_recorded_authors=True
            )
            if snapshot.node.doc_id != expected or snapshot.node.path != path:
                return None
            if len(snapshot.content.encode("utf-8", "surrogatepass")) > SERVICE_GRANT_MAX_BYTES:
                return None
            record = json.loads(snapshot.content)
            if not isinstance(record, dict):
                return None
            authors = {
                directory_owner_principal(author) for author in snapshot.recorded_authors
            }
        except OrgFsError as error:
            if error.code == "unknown-doc":
                return None
            raise
        except (TypeError, ValueError, RecursionError):
            return None
        return record if authors == {path_principal} else None


EvidenceStatus = Literal['member', 'absent', 'revoked', 'unavailable', 'ambiguous', 'unverified-writer', 'invalid-object']


class _GrantDirectory(OrgFs, Protocol):
    @property
    def author(self) -> str: ...

    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot: ...


@dataclass(frozen=True, slots=True)
class OrgGrantObjectEvidence:
    """The expected grant object and, when present, one local document observation."""

    path: str
    node_id: str
    doc_id: str
    state: Literal['absent', 'present'] = 'absent'
    version: str | None = None
    content_revision: str | None = None
    recorded_authors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OrgGrantEvidence:
    """An Org decision about evidence, not a write permit, CAS token or freshness proof."""

    status: EvidenceStatus
    space_id: str | None = None
    member_revision: str | None = None
    mode: Literal['ro', 'rw'] | None = None
    added_at: str | None = None
    writer: str | None = None
    owner_segment: str | None = None
    grant: OrgGrantObjectEvidence | None = None
    issuer: str | None = None
    uid: str | None = None

    @property
    def writable(self) -> bool:
        """Whether this observation supplies the membership and writer evidence for a write."""

        return self.status == 'member' and self.mode == 'rw'


def _bound_space(cell: Cell, org: str) -> str | None:
    if cell.retired or cell.kind != 'org':
        return None
    space_id = cell.binding.value
    if (
        cell.scope.kind != 'org' or cell.scope.org != org or cell.binding.type != 'keyed'
        or not space_id or cell.param('org.name') != org or cell.param('org.directorySpace') != space_id
    ):
        return None
    return space_id


def _unreadable(error: OrgFsError) -> EvidenceStatus:
    if error.code in {'ambiguous-path', 'ambiguous-space'}:
        return 'ambiguous'
    return 'unavailable'


def _matching_rows(snapshot: SpaceMembersSnapshot, writer: str) -> tuple[SpaceMember, ...]:
    return tuple(row for row in snapshot.rows if directory_owner_principal(row.principal) == writer)


def _has_unmapped_seat(snapshot: SpaceMembersSnapshot) -> bool:
    return any(
        row.principal != snapshot.owner and not is_user_id_segment(parse_user_uri(row.principal) or '')
        for row in snapshot.rows
    )


def _read_object(
    fs: _GrantDirectory, roster: SpaceMembersSnapshot, segment: str, writer: str, grant_id: str,
) -> tuple[EvidenceStatus, OrgGrantObjectEvidence | None]:
    if not SealedEnvelope.service_grant_path_segment(grant_id):
        return 'invalid-object', None
    path = f'{SERVICE_GRANTS_DIR}/{segment}/{grant_id}.json'
    try:
        node_id = protected_directory_node_id(roster.space_id, path, space_owner=roster.owner)
        doc_id = protected_directory_doc_id(roster.space_id, path, space_owner=roster.owner)
    except ValueError:
        return 'invalid-object', None
    if node_id is None or doc_id is None:
        return 'invalid-object', None
    expected = OrgGrantObjectEvidence(path, node_id, doc_id)
    try:
        doc = fs.read_text_snapshot(roster.space_id, path, include_recorded_authors=True)
    except OrgFsError as error:
        return ('member', expected) if error.code == 'unknown-doc' else (_unreadable(error), None)
    node = doc.node
    if node.name_conflict:
        return 'ambiguous', None
    if (
        node.space_id != roster.space_id or node.path != path or node.kind != 'doc' or node.deleted
        or node.node_id != node_id or node.doc_id != doc_id or not doc.version or doc.version != node.version
        or not doc.content_revision
    ):
        return 'invalid-object', None
    try:
        authors = {directory_owner_principal(author) for author in doc.recorded_authors}
    except ValueError:
        return 'unverified-writer', None
    if authors != {writer}:
        return 'unverified-writer', None
    return 'member', replace(
        expected, state='present', version=doc.version, content_revision=doc.content_revision,
        recorded_authors=doc.recorded_authors,
    )


def read_org_grant_evidence(
    fs: _GrantDirectory, *, org: str, org_cell: Cell | None, issuer: str, uid: str | None,
    writer: str | None, grant_id: str | None = None,
) -> OrgGrantEvidence:
    """Observe a trusted bound Org Cell and the current local writer's committed seat.

    Daemon composition supplies the loaded Org Cell, this serving generation's verified
    issuer and UID, and its authenticated writer. Request fields and display rosters do
    not supply these arguments. A writer with a stable UID principal must have that exact
    row. A differently spelled owner writer is bound by the verified Org Cell authority
    and the committed directory owner together. Other legacy mappings are not inferred.
    Without an exact row, an unresolved old seat outside that owner binding prevents
    concluding that this UID is absent.
    When a grant ID is given, the object is checked in the same bound space; a second
    roster read rejects changes across the object observation. This is not an atomic
    write fence, a remotely current snapshot, or a cryptographic author verification.
    """

    if org_cell is None or (space_id := _bound_space(org_cell, org)) is None:
        return OrgGrantEvidence('unavailable')
    denied = OrgGrantEvidence('unavailable', space_id)
    if uid is None or not is_user_id_segment(uid) or writer is None:
        return replace(denied, status='unverified-writer')
    try:
        bound_issuer = org_cell.param('org.issuer')
        if not isinstance(bound_issuer, str):
            return denied
        uid_principal = canonical_user_uri(uid)
        writer = directory_owner_principal(writer)
        issuer = normalize_issuer(issuer)
        if issuer != normalize_issuer(bound_issuer) or writer != fs.author:
            return replace(denied, status='unverified-writer')
    except ValueError:
        return replace(denied, status='unverified-writer')
    segment = parse_user_uri(writer)
    if segment is None or not SealedEnvelope.service_grant_path_segment(segment):
        return replace(denied, status='unverified-writer')
    try:
        spaces = [space for space in fs.spaces() if space.space_id == space_id]
        if len(spaces) > 1:
            return replace(denied, status='ambiguous')
        if not spaces or spaces[0].name != org_space_name(org):
            return denied
        roster = fs.read_space_members(space_id)
        if roster.space_id != space_id or roster.owner != spaces[0].owner or not roster.revision:
            return denied
        owner_segment = parse_user_uri(roster.owner)
        if owner_segment is not None and is_user_id_segment(owner_segment) and roster.owner != org_cell.authority:
            return denied
        is_owner = org_cell.authority == uid_principal
        if (is_owner and writer != roster.owner) or (not is_owner and writer != uid_principal):
            return replace(denied, status='unverified-writer')
        if is_owner and writer != uid_principal and _matching_rows(roster, uid_principal):
            return replace(denied, status='ambiguous')
        matches = _matching_rows(roster, writer)
        if len(matches) > 1:
            return replace(denied, status='ambiguous')
        if not matches:
            if is_owner or _has_unmapped_seat(roster):
                return replace(denied, status='unverified-writer')
            return OrgGrantEvidence('absent', space_id, roster.revision)
        row, = matches
        if row.principal != writer:
            return replace(denied, status='unverified-writer')
        if row.removed_at is not None:
            return OrgGrantEvidence('revoked', space_id, roster.revision, added_at=row.added_at)
        grant = None
        if grant_id is not None:
            status, grant = _read_object(fs, roster, segment, writer, grant_id)
            if status != 'member':
                return replace(denied, status=status)
            if fs.read_space_members(space_id) != roster:
                return denied
    except OrgFsError as error:
        return replace(denied, status=_unreadable(error))
    except (OSError, ValueError):
        return denied
    return OrgGrantEvidence(
        status='member', space_id=space_id, member_revision=roster.revision, mode=row.mode,
        added_at=row.added_at, writer=writer, owner_segment=segment, grant=grant, issuer=issuer, uid=uid,
    )


__all__ = [
    "OrgGrantEvidence",
    "OrgGrantObjectEvidence",
    "SERVICE_GRANTS_DIR",
    "SERVICE_GRANT_MAX_BYTES",
    "ServiceGrantDocuments",
    "read_org_grant_evidence",
]
