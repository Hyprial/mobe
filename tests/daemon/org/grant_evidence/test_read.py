from dataclasses import replace

import pytest

from mobe.core.app.configuration.identity import bound_user_uid
from mobe.core.domain.cells.model import Cell, CellBinding, CellScope
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.identity import HomeBinding, protected_directory_doc_id, protected_directory_node_id, write_settings_identity
from mobe.kernel import canonical_user_uri, keyed_cell_id

ORG = 'group-sample'
ISSUER = 'https://id.example.test'
ALICE = 'u.ou_' + 'a' * 32
BOB = 'u.ou_' + 'b' * 32
OWNER = 'user:alice'
BOB_WRITER = canonical_user_uri(BOB)
GRANT = 'sg.' + 'a' * 26
ROOT = 'directory/service-grants'
PATH = f'{ROOT}/alice/{GRANT}.json'


def _cell(space_id):
    authority = canonical_user_uri(ALICE)
    return Cell(
        cell_id=keyed_cell_id('org', authority, space_id), kind='org', authority=authority,
        scope=CellScope.of_org(ORG), binding=CellBinding.keyed(space_id),
        params={'org.name': ORG, 'org.issuer': ISSUER, 'org.directorySpace': space_id,
                'org.members': {ALICE: {'username': 'alice'}, BOB: {'username': 'bob'}}},
    )


@pytest.fixture
def directory():
    fs = LocalOrgFs(author=OWNER)
    try:
        space = fs.create_space(ORG)
        fs.mkdir(space.space_id, 'directory')
        fs.mkdir(space.space_id, ROOT)
        fs.mkdir(space.space_id, f'{ROOT}/alice')
        yield fs, _cell(space.space_id)
    finally:
        fs.close_effects()


def _read(directory, *, uid=ALICE, writer=OWNER, issuer=ISSUER, grant_id=None):
    from mobe.core.domain.cells.kinds.org.network.grant_docs import read_org_grant_evidence

    fs, cell = directory
    return read_org_grant_evidence(fs, org=ORG, org_cell=cell, issuer=issuer, uid=uid,
                                   writer=writer, grant_id=grant_id)


def test_bound_owner_observes_the_exact_space_segment_and_grant_object(directory):
    fs, cell = directory
    space = cell.binding.value
    other = fs.create_space(ORG).space_id
    assert other != space
    absent = _read(directory, grant_id=GRANT)
    assert absent.status == 'member' and absent.writable
    assert absent.space_id == space
    assert absent.member_revision == fs.read_space_members(space).revision
    assert absent.owner_segment == 'alice' and absent.writer == OWNER
    assert absent.grant.path == PATH and absent.grant.state == 'absent'
    assert absent.grant.node_id == protected_directory_node_id(space, PATH, space_owner=OWNER)
    assert absent.grant.doc_id == protected_directory_doc_id(space, PATH, space_owner=OWNER)
    written = fs.write_text(space, PATH, '{}')

    observed = _read(directory, grant_id=GRANT)
    assert observed.status == 'member' and observed.writable
    assert observed.member_revision == absent.member_revision
    assert observed.grant.state == 'present'
    assert observed.grant.version == written.version
    assert observed.grant.content_revision
    assert observed.grant.recorded_authors == (OWNER,)


def test_serving_identity_uses_pinned_subject_without_using_display_name(directory, tmp_path):
    subject = ALICE.removeprefix('u.')
    write_settings_identity(
        'alice', mode='oidc', issuer=ISSUER, user_id=subject, username='Renamed',
        home_account=HomeBinding(issuer=ISSUER, user_id=subject, owner='alice'), mobe_home=tmp_path,
    )
    uid = bound_user_uid(tmp_path, 'alice', subject, ISSUER)
    assert uid == ALICE
    observed = _read(directory, uid=uid, issuer=ISSUER + '/')
    assert observed.writable
    assert (observed.uid, observed.issuer, observed.owner_segment) == (ALICE, ISSUER, 'alice')

    stale_uid = bound_user_uid(tmp_path, 'alice', BOB.removeprefix('u.'), ISSUER)
    assert stale_uid is None
    assert _read(directory, uid=stale_uid).status == 'unverified-writer'


def test_stable_local_member_modes_absence_revocation_and_rejoin(directory):
    fs, cell = directory
    space = cell.binding.value

    def read_as_bob():
        fs.author = BOB_WRITER
        try:
            return _read(directory, uid=BOB, writer=BOB_WRITER)
        finally:
            fs.author = OWNER

    absent = read_as_bob()
    assert absent.status == 'absent' and not absent.writable
    fs.invite(space, BOB_WRITER, 'ro')
    reader = read_as_bob()
    assert reader.status == 'member' and reader.mode == 'ro' and not reader.writable
    fs.invite(space, BOB_WRITER, 'rw')
    writer = read_as_bob()
    assert writer.status == 'member' and writer.mode == 'rw' and writer.writable
    fs.remove_member(space, BOB_WRITER)
    revoked = read_as_bob()
    assert revoked.status == 'revoked' and not revoked.writable
    fs.invite(space, BOB_WRITER, 'rw')
    joined = read_as_bob()
    assert joined.status == 'member' and joined.writable
    assert joined.added_at != writer.added_at
    assert len({r.member_revision for r in (absent, reader, writer, revoked, joined)}) == 5


@pytest.mark.parametrize('legacy_removed', [False, True], ids=['live-legacy-row', 'removed-legacy-row'])
def test_unmapped_legacy_rows_do_not_prove_uid_absence(directory, legacy_removed):
    fs, cell = directory
    space_id = cell.binding.value
    fs.invite(space_id, 'user:old-seat', 'rw')
    if legacy_removed:
        fs.remove_member(space_id, 'user:old-seat')
    fs.author = BOB_WRITER
    result = _read(directory, uid=BOB, writer=BOB_WRITER)
    assert result.status == 'unverified-writer' and not result.writable


def test_bound_owner_cannot_switch_to_an_unmapped_writer(directory):
    fs, _cell = directory
    fs.author = canonical_user_uri(ALICE)
    result = _read(directory, writer=fs.author)
    assert result.status == 'unverified-writer' and not result.writable


@pytest.mark.parametrize('case', ['legacy-only', 'wrong-issuer', 'same-name-other-uid', 'wrong-writer', 'no-uid'])
def test_missing_binding_does_not_become_absent_or_writable(directory, case):
    fs, cell = directory
    args = {}
    if case == 'legacy-only':
        fs.invite(cell.binding.value, 'user:bob', 'rw')
        fs.author = 'user:bob'
        args = {'uid': BOB, 'writer': 'user:bob'}
    if case == 'wrong-issuer':
        args = {'issuer': 'https://other.example.test'}
    if case == 'same-name-other-uid':
        args = {'uid': BOB}
    if case == 'wrong-writer':
        args = {'writer': 'user:bob'}
    if case == 'no-uid':
        args = {'uid': None}
    result = _read(directory, **args)
    assert result.status == 'unverified-writer' and not result.writable


@pytest.mark.parametrize('case', ['unbound', 'retired', 'wrong-parameter-space', 'read-error', 'ambiguous'])
def test_unavailable_or_ambiguous_roster_does_not_claim_departure(directory, monkeypatch, case):
    fs, cell = directory
    if case == 'unbound':
        cell = None
    if case == 'retired':
        cell = replace(cell, retired=True)
    if case == 'wrong-parameter-space':
        cell = replace(cell, params={**cell.params, 'org.directorySpace': 'other'})
    if case == 'read-error':
        def fail(space_id):
            raise OrgFsError('unavailable', {'spaceId': space_id})
        monkeypatch.setattr(fs, 'read_space_members', fail)
    if case == 'ambiguous':
        original = fs.read_space_members
        def duplicate(space_id):
            observed = original(space_id)
            owner, = observed.rows
            return replace(observed, rows=(owner, replace(owner, principal='alice')))
        monkeypatch.setattr(fs, 'read_space_members', duplicate)
    result = _read((fs, cell))
    assert result.status == ('ambiguous' if case == 'ambiguous' else 'unavailable')
    assert not result.writable


@pytest.mark.parametrize('case', ['missing-authors', 'other-author', 'mixed-authors', 'wrong-node', 'wrong-doc',
                                  'other-space', 'wrong-path', 'pending', 'ambiguous', 'member-revision-changed'])
def test_grant_object_evidence_requires_a_matching_snapshot_and_writer(directory, monkeypatch, case):
    fs, cell = directory
    fs.write_text(cell.binding.value, PATH, '{}')
    original = fs.read_text_snapshot

    def read(space_id, node, **kwargs):
        assert kwargs == {'include_recorded_authors': True}
        if case in {'pending', 'ambiguous'}:
            raise OrgFsError('content-pending' if case == 'pending' else 'ambiguous-path')
        snapshot = original(space_id, node, **kwargs)
        if case == 'member-revision-changed':
            fs.invite(space_id, BOB_WRITER, 'rw')
        if case == 'missing-authors':
            return replace(snapshot, recorded_authors=())
        if case == 'other-author':
            return replace(snapshot, recorded_authors=(BOB_WRITER,))
        if case == 'mixed-authors':
            return replace(snapshot, recorded_authors=(OWNER, BOB_WRITER))
        changes = {'wrong-node': {'node_id': 'other'}, 'wrong-doc': {'doc_id': 'other'},
                   'other-space': {'space_id': 'other'}, 'wrong-path': {'path': 'other'}}
        return replace(snapshot, node=replace(snapshot.node, **changes.get(case, {})))

    monkeypatch.setattr(fs, 'read_text_snapshot', read)
    result = _read(directory, grant_id=GRANT)
    expected = {'pending': 'unavailable', 'ambiguous': 'ambiguous',
                'member-revision-changed': 'unavailable', 'missing-authors': 'unverified-writer',
                'other-author': 'unverified-writer', 'mixed-authors': 'unverified-writer'}
    assert result.status == expected.get(case, 'invalid-object')
    assert not result.writable
