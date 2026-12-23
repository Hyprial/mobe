"""Requester identity, private resume state and internal join behavior."""

from datetime import datetime, timezone
import base64
import json
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.org.network.request import requester
from mobe.kernel import DaemonRequestError


PIN = 'nodekey:' + 'ab' * 32
KEY = 'nodekey:' + '22' * 32
ORG_ID = '12345678-1234-4234-8234-123456789abc'
ADDRESS = encode_address_v2(OrgAddressV2(ORG_ID, 'https://issuer.example.invalid', 'mailbox-example', PIN))


class Mailbox:
    def __init__(self):
        self.posts = []
        self.reads = []
        self.view = dict(status='pending', decision=None, retry_after_ms=101, expires_at_ms=None)

    def post_request(self, mailbox_id, **fields):
        self.posts.append(fields)
        return SimpleNamespace(mailbox_id=mailbox_id, request_id='request-test', status='pending')

    def read_request(self, mailbox_id, request_id, **options):
        self.reads.append(request_id)
        return SimpleNamespace(mailbox_id=mailbox_id, request_id=request_id, **self.view)


def rig(home, mailbox, **changes):
    options = dict(home=home, mailbox=mailbox, principal=lambda: ('https://issuer.example.invalid', 'test-sub', 'alice', 1),
                   derive_key=lambda pin, **allowance: KEY, open_reply=lambda **params: {}, join=lambda link: {})
    return requester.MailboxRequester(**(options | changes))


@pytest.mark.parametrize('space_id', [ORG_ID, '12345678-1234-4234-8234-123456789abd'])
def test_renamed_invite_checks_directory_uuid_before_join(tmp_path, monkeypatch, space_id):
    mailbox = Mailbox()
    mailbox.view.update(status='replied', decision='approved', reply_ciphertext='sealed-example')
    expiry = 4102444800000
    link = SimpleNamespace(org='group-renamed', space_id=space_id,
                           tailnet={'authority': {'serverPublic': PIN}, 'expiresAtMs': expiry},
                           expires_at='2100-01-01T00:00:00Z')
    monkeypatch.setattr(requester, 'decode_invite', lambda text: link)
    joins, bindings = [], []

    def open_reply(**params):
        bindings.append(params['binding'])
        return {'payload': 'authenticated-invite', 'expiresAtMs': expiry}

    joined = {'org': link.org, 'spaceId': space_id}
    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.domain.cells.kinds.org.network.request.operations import join_approved_request
    from mobe.core.edge.api.request_catalog.org import ORG_REQUEST_SPEC

    app = SimpleNamespace()
    monkeypatch.setattr(ipc, "_join_and_settle", lambda _app, text: joins.append(text) or joined)
    port = rig(tmp_path, mailbox, open_reply=open_reply,
               join=lambda text: join_approved_request(app, text, declared_errors=ORG_REQUEST_SPEC.errors))
    if space_id == ORG_ID:
        assert port.request(ADDRESS) == joined
        assert rig(tmp_path, mailbox).request(ADDRESS) == joined
        assert joins == ['authenticated-invite']
    else:
        with pytest.raises(DaemonRequestError) as caught:
            port.request(ADDRESS)
        assert caught.value.code == 'ORG_REQUEST_AUTHORITY_CHANGED'
        assert joins == []
    assert bindings == [{'org': ORG_ID, 'uid': 'test-sub', 'requestId': 'request-test',
                         'mailboxId': 'mailbox-example'}]

def test_offline_request_resumes_after_process_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(requester.time, 'time', lambda: 2000000000.0)
    mailbox = Mailbox()
    for _ in range(2):
        with pytest.raises(DaemonRequestError) as caught:
            rig(tmp_path, mailbox).request(ADDRESS)
        assert caught.value.code == 'REQUEST_PENDING'
        assert caught.value.data == {'requestId': 'request-test', 'retryAfterMs': 5000}
    assert len(mailbox.posts) == 1
    assert mailbox.posts[0]['device_public_key'] == KEY
    assert mailbox.posts[0]['nonce']
    assert mailbox.reads == ['request-test']
    assert len(mailbox.posts[0]['nonce']) == 22


@pytest.mark.parametrize(('status', 'reason', 'expected'), [
    ('completed', None, 'REQUEST_EXPIRED'),
    ('expired', None, 'REQUEST_EXPIRED'),
    ('refused', 'member_conflict', 'MEMBER_CONFLICT'),
    ('refused', 'org_request_owner_unsupported', 'ORG_REQUEST_OWNER_UNSUPPORTED'),
    ('refused', 'rate_limited', 'RATE_LIMITED'),
])
def test_terminal_read_allows_new_submission(tmp_path, status, reason, expected):
    mailbox = Mailbox()
    mailbox.view.update(status=status, error_code=reason, decision='rejected' if reason else None)
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert caught.value.code == expected
    mailbox.view.update(status='pending', decision=None)
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert caught.value.code == 'REQUEST_PENDING'
    assert len({post['nonce'] for post in mailbox.posts}) == 2


def test_ended_session_prompts_login_and_preserves_pending_request(tmp_path, monkeypatch):
    from mobe.core.domain.cells.kinds.user.interface import MailboxNotLoggedIn

    mailbox = Mailbox()
    clock = [2_000_000_000.0]
    monkeypatch.setattr(requester.time, 'time', lambda: clock[0])
    with monkeypatch.context() as patch:
        def ended(*args, **kwargs):
            raise MailboxNotLoggedIn('relogin-required')
        patch.setattr(mailbox, 'read_request', ended)
        with pytest.raises(DaemonRequestError, match='sign in again') as caught:
            rig(tmp_path, mailbox).request(ADDRESS)
        assert caught.value.code == 'IDENTITY_UNBOUND'
    clock[0] += 5
    with pytest.raises(DaemonRequestError) as pending:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert pending.value.data['requestId'] == 'request-test'
    assert len(mailbox.posts) == 1


def test_lost_request_id_can_be_resubmitted(tmp_path, monkeypatch):
    from mobe.core.domain.cells.kinds.user.interface import MailboxNotFound

    mailbox = Mailbox()
    with monkeypatch.context() as patch:
        def missing(*args, **kwargs):
            raise MailboxNotFound('request-not-found')
        patch.setattr(mailbox, 'read_request', missing)
        with pytest.raises(DaemonRequestError) as caught:
            rig(tmp_path, mailbox).request(ADDRESS)
        assert caught.value.code == 'REQUEST_EXPIRED'
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert caught.value.code == 'REQUEST_PENDING'
    assert len(mailbox.posts) == 2


@pytest.mark.parametrize(('wire_error', 'expected'), [
    ('request_expired', 'REQUEST_EXPIRED'),
    ('mailbox_closed', 'ORG_REQUESTS_CLOSED'),
])
def test_gone_read_maps_through_the_http_mapping_and_clears_resume_state(tmp_path, wire_error, expected):
    from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox.errors import map_http_status_error

    mailbox = Mailbox()
    original = mailbox.read_request

    def gone(*args, **kwargs):
        raise map_http_status_error(410, {'error': wire_error}, auth_plane='user')

    mailbox.read_request = gone
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert caught.value.code == expected
    assert not list(tmp_path.rglob('outgoing/*.json'))
    mailbox.read_request = original
    with pytest.raises(DaemonRequestError) as again:
        rig(tmp_path, mailbox).request(ADDRESS)
    assert again.value.code == 'REQUEST_PENDING'
    assert len(mailbox.posts) == 2


def test_inner_invite_expiry_stops_before_join(tmp_path, monkeypatch):
    mailbox = Mailbox()
    mailbox.view.update(status='replied', decision='approved', reply_ciphertext='sealed-example')
    link = SimpleNamespace(org='group-test', space_id=ORG_ID, tailnet={'authority': {'serverPublic': PIN}, 'expiresAtMs': 1000},
                           expires_at='1970-01-01T00:00:01Z')
    monkeypatch.setattr(requester, 'decode_invite', lambda text: link)
    port = rig(tmp_path, mailbox, open_reply=lambda **kwargs: {'payload': 'synthetic', 'expiresAtMs': 4102444800000},
               join=lambda payload: pytest.fail('redeemed an expired invitation'))
    with pytest.raises(DaemonRequestError) as caught:
        port.request(ADDRESS)
    assert caught.value.code == 'REQUEST_EXPIRED'


def test_wrong_issuer_stops_before_transport(tmp_path):
    mailbox = Mailbox()
    def principal():
        return ('https://other.example.invalid', 'test-sub', 'alice', 1)
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox, principal=principal).request(ADDRESS)
    assert caught.value.code == 'IDENTITY_CONFLICT'
    assert mailbox.posts == mailbox.reads == []


def test_legacy_address_is_refused_at_the_version_boundary(tmp_path):
    mailbox = Mailbox()
    legacy = json.dumps({'org': 'group-test', 'issuer': 'https://issuer.example.invalid',
                         'mailboxId': 'mailbox-example', 'authorityServerPublic': PIN},
                        sort_keys=True, separators=(',', ':')).encode()
    address = 'mobe-org:v1:' + base64.urlsafe_b64encode(legacy).rstrip(b'=').decode()
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox, principal=lambda: pytest.fail('looked up login for a v1 address')).request(address)
    assert caught.value.code == 'INVALID_ARGUMENT'
    assert mailbox.posts == mailbox.reads == []


def test_generation_change_cancels_before_read(tmp_path):
    mailbox = Mailbox()
    def principal():
        return ('https://issuer.example.invalid', 'test-sub', 'alice', 2 if mailbox.posts else 1)
    with pytest.raises(DaemonRequestError) as caught:
        rig(tmp_path, mailbox, principal=principal).request(ADDRESS)
    assert caught.value.code == 'IDENTITY_CONFLICT'
    assert mailbox.reads == []


def test_approved_reply_checks_inner_authority_before_join(tmp_path, monkeypatch):
    mailbox = Mailbox()
    mailbox.view.update(status='replied', decision='approved', reply_ciphertext='sealed-example')
    joins = []
    def open_reply(**params):
        assert params['binding']['uid'] == 'test-sub'
        assert params['authority_server_public'] == PIN
        return {'payload': 'private-example', 'expiresAtMs': 4102444800000}
    link = SimpleNamespace(org='group-test', space_id=ORG_ID, tailnet={'authority': {'serverPublic': KEY}, 'expiresAtMs': 4102444800000},
                           expires_at='2100-01-01T00:00:00Z')
    monkeypatch.setattr(requester, 'decode_invite', lambda text: link)
    port = rig(tmp_path, mailbox, open_reply=open_reply, join=lambda text: joins.append(text) or {'org': 'group-test'})
    with pytest.raises(DaemonRequestError) as caught:
        port.request(ADDRESS)
    assert caught.value.code == 'ORG_REQUEST_AUTHORITY_CHANGED'
    assert not joins
    link.tailnet['authority']['serverPublic'] = PIN
    assert port.request(ADDRESS) == {'org': 'group-test'}
    assert joins == ['private-example']
    assert all(b'private-example' not in path.read_bytes() for path in tmp_path.rglob('*.json'))


def test_actor_timeout_during_join_surfaces_unchanged_and_keeps_resume_state(tmp_path, monkeypatch):
    mailbox = Mailbox()
    mailbox.view.update(status='replied', decision='approved', reply_ciphertext='sealed-example')
    link = SimpleNamespace(org='group-test', space_id=ORG_ID, tailnet={'authority': {'serverPublic': PIN}, 'expiresAtMs': 4102444800000},
                           expires_at='2100-01-01T00:00:00Z')
    monkeypatch.setattr(requester, 'decode_invite', lambda text: link)
    outcomes = [DaemonRequestError('ORG_ACTOR_TIMEOUT', 'outcome is unknown', {'timeoutSeconds': 0.001}),
                {'org': 'group-test'}]

    def join(payload):
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    port = rig(tmp_path, mailbox, open_reply=lambda **params: {'payload': 'private-example', 'expiresAtMs': 4102444800000},
               join=join)
    with pytest.raises(DaemonRequestError) as caught:
        port.request(ADDRESS)
    assert caught.value.code == 'ORG_ACTOR_TIMEOUT'
    assert caught.value.data == {'timeoutSeconds': 0.001}
    assert list(tmp_path.rglob('outgoing/*.json'))
    assert port.request(ADDRESS) == {'org': 'group-test'}
    assert len(mailbox.posts) == 1


def _approved(monkeypatch, mailbox, reply_expiry_ms=4102444800000):
    mailbox.view.update(status='replied', decision='approved', reply_ciphertext='sealed-example')
    expires_at = datetime.fromtimestamp(reply_expiry_ms / 1000, timezone.utc).isoformat()
    link = SimpleNamespace(org='group-test', space_id=ORG_ID, tailnet={'authority': {'serverPublic': PIN}, 'expiresAtMs': reply_expiry_ms},
                           expires_at=expires_at)
    monkeypatch.setattr(requester, 'decode_invite', lambda text: link)
    return lambda **params: {'payload': 'private-example', 'expiresAtMs': reply_expiry_ms}


def test_query_after_a_join_that_outlived_the_caller_returns_the_same_joined_result(tmp_path, monkeypatch):
    mailbox = Mailbox()
    open_reply = _approved(monkeypatch, mailbox)
    joined = {'org': 'group-test', 'spaceId': ORG_ID, 'steps': [{'kind': 'join-org', 'ok': True}]}
    joins = []

    def join(payload):
        joins.append(payload)
        if len(joins) > 1:
            raise DaemonRequestError('MEMBER_CONFLICT', 'already a member')
        return joined

    port = rig(tmp_path, mailbox, open_reply=open_reply, join=join)
    port.request(ADDRESS)
    mailbox.view.update(status='refused', decision='rejected', error_code='member_conflict', reply_ciphertext=None)
    assert port.request(ADDRESS) == joined
    assert len(mailbox.posts) == 1
    assert len(joins) == 1
    records = list(tmp_path.rglob('outgoing/*.json'))
    assert records
    assert all(b'sealed-example' not in path.read_bytes() and b'private-example' not in path.read_bytes() for path in records)


def test_joined_record_ends_with_the_reply_validity_and_a_later_query_starts_a_new_request(tmp_path, monkeypatch):
    clock = [2_000_000_000.0]
    monkeypatch.setattr(requester.time, 'time', lambda: clock[0])
    mailbox = Mailbox()
    open_reply = _approved(monkeypatch, mailbox, reply_expiry_ms=2_000_000_060_000)
    port = rig(tmp_path, mailbox, open_reply=open_reply, join=lambda payload: {'org': 'group-test'})
    assert port.request(ADDRESS) == {'org': 'group-test'}
    clock[0] += 61
    mailbox.view.update(status='pending', decision=None)
    with pytest.raises(DaemonRequestError) as caught:
        port.request(ADDRESS)
    assert caught.value.code == 'REQUEST_PENDING'
    assert len(mailbox.posts) == 2
