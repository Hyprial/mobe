"""Tailcat v6: Python must not reconstruct admission from OrgFS."""
import threading

import pytest

from mobe.core.edge.services.forwarding.controller import ForwardingSidecarController
from mobe.core.edge.services.forwarding.policy import FORWARD_PROTOCOL_VERSION
from mobe.core.edge.services.forwarding.replies import ReplyDispatcher


def test_protocol_is_v8():
    assert FORWARD_PROTOCOL_VERSION == 8


def test_membership_rpc_is_correlated_and_preserves_error_code():
    controller = object.__new__(ForwardingSidecarController)
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    sent = []
    controller._send = sent.append
    def reply(match, *, deadline):
        request = sent[-1]
        assert request['v'] == 8
        assert set(request) == {'v', 'op', 'requestId', 'params'}
        assert not match({'requestId': 'other'})
        response = {'v': 8, 'event': 'error', 'requestId': request['requestId'],
                    'op': request['op'], 'code': 'AUTHORITY_UNREACHABLE',
                    'message': 'Authority is unreachable.'}
        assert match(response)
        return response
    controller._next = lambda _waiter, *, deadline: reply(
        lambda candidate: candidate.get("requestId") == sent[-1]["requestId"],
        deadline=deadline,
    )
    with pytest.raises(Exception) as raised:
        controller.membership_request('roster-fetch', {'tailnetId': 'space'})
    assert raised.value.code == 'AUTHORITY_UNREACHABLE'


@pytest.mark.parametrize('valid', [True, False])
def test_membership_transport_diagnostics_are_allowlisted(valid):
    from mobe.core.domain.cells.kinds.org.network.ipc import _translate
    controller = object.__new__(ForwardingSidecarController)
    controller._write_lock = threading.Lock()
    controller._replies = ReplyDispatcher()
    sent = []
    controller._send = sent.append
    detail = {'stage': 'derp', 'cause': 'proxy-rejected', 'proxy': 'configured'}
    if not valid:
        detail['cause'] = 'http://fake-user:fake-proxy-secret@proxy.invalid'
    controller._next = lambda _waiter, *, deadline: {
        'v': 8, 'event': 'error', 'requestId': sent[-1]['requestId'],
        'op': sent[-1]['op'], 'code': 'AUTHORITY_UNREACHABLE',
        'message': 'fake-proxy-secret', 'data': detail,
    }
    with pytest.raises(Exception) as raised:
        controller.membership_request('invite-redeem', {})
    error = raised.value
    assert 'fake-proxy-secret' not in str(error)
    if valid:
        assert error.details == detail
        assert 'proxy-rejected' in str(error)
        assert _translate(error).data == detail
    else:
        assert error.details == {}


@pytest.mark.parametrize('attempts', [
    [{'node': 'relay.invalid:443', 'cause': 'proxy-rejected'}],
    [{'node': '[::1]:443', 'cause': 'deadline-exceeded'}],
    [{'node': 'hung.invalid:443', 'cause': 'deadline-exceeded',
      'source': 'diagnostic-probe'}],
])
def test_per_node_diagnostics_are_preserved(attempts):
    from mobe.core.edge.services.forwarding.membership.wire import (
        diagnostic_message, transport_diagnostic,
    )
    detail = {'stage': 'derp', 'cause': 'proxy-rejected', 'proxy': 'configured',
              'attempts': attempts}
    assert transport_diagnostic(detail) == detail
    assert attempts[0]['node'] in diagnostic_message(detail)
    assert attempts[0]['cause'] in diagnostic_message(detail)


@pytest.mark.parametrize('attempt', [
    {'node': 'http://user:fake-secret@relay.invalid:443', 'cause': 'proxy-rejected'},
    {'node': 'relay.invalid:443', 'cause': 'fake-secret'},
    {'node': 'relay.invalid:443', 'cause': 'proxy-rejected', 'source': 'fake-secret'},
    {'node': 'relay.invalid:443', 'cause': 'proxy-rejected', 'secret': 'fake-secret'},
    {'node': 'relay.invalid:99999', 'cause': 'proxy-rejected'},
    {'node': 'relay.invalid:443\nsecret', 'cause': 'proxy-rejected'},
    {'node': None, 'cause': 'proxy-rejected'},
    'fake-secret',
])
def test_unsafe_per_node_diagnostics_are_rejected(attempt):
    from mobe.core.edge.services.forwarding.membership.wire import transport_diagnostic
    detail = {'stage': 'derp', 'cause': 'proxy-rejected', 'proxy': 'configured',
              'attempts': [attempt]}
    assert transport_diagnostic(detail) is None


def test_candidates_use_only_leased_active_roster_and_key_order():
    from mobe.core.edge.services.tailnet import candidates
    rows = [
        {'owner': 'a', 'deviceId': 'a', 'masterPublic': 'a', 'address': 'addr-a', 'state': 'active'},
        {'owner': 'z', 'deviceId': 'z', 'masterPublic': 'z', 'address': 'addr-z', 'state': 'active'},
        {'owner': 'x', 'deviceId': 'x', 'masterPublic': '0', 'address': 'addr-x', 'state': 'tombstone'},
    ]
    status = {'tailnets': [{'memberReady': True, 'members': rows}]}
    assert candidates(status, master_public='m', device_id='me') == {'a': 'addr-a'}
    status['tailnets'][0]['memberReady'] = False
    assert candidates(status, master_public='m', device_id='me') == {}


def test_candidate_failure_does_not_build_orgfs():
    from types import SimpleNamespace
    from mobe.core.domain.cells.kinds.org.network.ipc import directory_peers_for_app
    def forbidden():
        pytest.fail('must not construct OrgFS to obtain tailnet candidates')
    app = SimpleNamespace(_forwarding_supervisor=None, _require_orgfs_runtime=forbidden)
    assert directory_peers_for_app(app) == {}


@pytest.mark.parametrize('key', ['master', 'server'])
def test_peer_owner_refuses_master_or_server_key_alias(key):
    from mobe.core.edge.services.tailnet import owner_for_key
    status = {'tailnets': [{'memberReady': True, 'members': [{
        'owner': 'alice', 'deviceId': 'a', 'state': 'active', 'masterPublic': 'master',
        'serverPublic': 'server', 'clientPublicByServer': {'local-server': key}}]}]}
    assert owner_for_key(status, key, 'local-server') is None


def test_readiness_diagnostics_are_separate_expiring_and_secret_free(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    from mobe.core.edge.services.tailnet import TailnetService, public_observation
    from mobe.core.edge.services.tailnet.lifecycle import projection
    status = {'readiness': {'sidecar': True, 'control': True, 'member': True},
        'tailnets': [{'tailnetId': 's', 'role': 'member', 'memberReady': True,
                     'leaseRemainingSeconds': 10, 'members': [{'address': 'secret', 'masterPublic': 'key'}]}]}
    observation = public_observation(status) | {'observedAtMs': 1000000, 'observedMonotonic': 100, 'sidecarPid': 42}
    assert 'secret' not in str(observation) and 'masterPublic' not in str(observation)
    supervisor = SimpleNamespace(state='running', current_pid=42, last_membership_observation=observation)
    service = TailnetService(home=Path('.'), get_supervisor=lambda: supervisor)
    monkeypatch.setattr(projection.time, 'time', lambda: 1005)
    monkeypatch.setattr(projection.time, 'monotonic', lambda: 105)
    value = service.readiness(zenoh_active=False, orgfs_active=False)
    assert value['member'] and value['control'] and not value['zenoh'] and not value['orgfs']
    monkeypatch.setattr(projection.time, 'time', lambda: 1)
    monkeypatch.setattr(projection.time, 'monotonic', lambda: 111)
    assert service.readiness(zenoh_active=False, orgfs_active=False)['member'] is False
    supervisor.current_pid = 43
    assert service.readiness(zenoh_active=False, orgfs_active=False)['sidecar'] is False


def _listed_status(**changes):
    row = {
        "tailnetId": "net", "role": "member", "memberReady": False, "leaseRemainingSeconds": 0, "closed": False,
        "code": "MEMBERSHIP_LEASE_EXPIRED", "listedDeviceIds": ["b"], "members": [
            {"deviceId": name, "owner": "o-" + name, "state": "active", "masterPublic": name + "/m",
             "serverPublic": name + "/s", "address": name + "@", "clientPublicByServer": {"mine": name + "/c"}}
            for name in ("a", "b", "c")
        ],
    }
    return {"readiness": {"sidecar": True, "control": True, "member": True}, "tailnets": [row | changes]}


def test_devices_admitted_by_the_list_count_without_a_lease():
    from mobe.core.domain.cells.service_grants.enforcement.roster import tailnet_rows
    from mobe.core.edge.services.tailnet import active_members, candidates, owner_for_key
    from mobe.core.edge.services.tailnet.lifecycle.projection import snapshot_from_raw
    from mobe.core.runtime.ports import AllLocal

    for changes, wanted in (
        ({}, ["b"]),
        ({"listedDeviceIds": []}, []),
        ({"memberReady": True, "removedDeviceIds": ["b"], "listedDeviceIds": []}, ["a", "c"]),
        ({"memberReady": True}, ["a", "b", "c"]),
    ):
        raw = _listed_status(**changes)
        snapshot = snapshot_from_raw(raw, selection=AllLocal())
        for status in (raw, snapshot, snapshot.to_dict()):
            assert [row["deviceId"] for row in active_members(status)] == wanted
            assert sorted(candidates(status, master_public="z", device_id="me")) == wanted
            assert owner_for_key(status, "b/c", "mine") == ("o-b" if "b" in wanted else None)
        rows = tailnet_rows(snapshot.to_dict(), "net")
        assert (None if rows is None else [row["deviceId"] for row in rows]) == (wanted or None)


def test_damaged_list_is_explained_once():
    from mobe.core.edge.services.tailnet import DAMAGED_TEXT, newly_damaged, public_observation

    before = public_observation(_listed_status())
    after = public_observation(_listed_status(code="ROSTER_DAMAGED", listedDeviceIds=[]))
    assert "message" not in before["tailnets"][0] and after["tailnets"][0]["message"] == DAMAGED_TEXT
    assert (newly_damaged({}, after), newly_damaged(before, after), newly_damaged(after, after)) == (["net"], ["net"], [])


def test_a_managing_device_with_a_damaged_list_names_the_ones_that_it_waits_for():
    from mobe.core.edge.services.tailnet import DAMAGED_TEXT, list_events, public_observation

    def seen(ids):
        row = _listed_status(code="ROSTER_DAMAGED", role="authority", authorityDeviceId="b", authorityDeviceIds=ids)
        return public_observation(row)

    def message(ids):
        return seen(ids)["tailnets"][0]["message"]

    text = message(["a", "b", "c"])
    assert list(list_events({}, seen(["a", "b", "c"]))) == [
        ("membership.roster-damaged", {"tailnetIds": ["net"], "message": text}),
    ]
    assert "（a、c）" in text and "mobe org authority <组织> --remove <设备编号>" in text and "自动恢复" in text
    assert message(["b"]) == DAMAGED_TEXT


def test_list_file_that_cannot_be_read_has_its_own_explanation():
    from mobe.core.edge.services.forwarding.policy import SIDECAR_CODES
    from mobe.core.edge.services.tailnet import DAMAGED_TEXT, newly_damaged, public_observation

    code = "ROSTER_UNREADABLE"
    good, bad = public_observation(_listed_status()), public_observation(_listed_status(code=code, listedDeviceIds=[]))
    text = bad["tailnets"][0].get("message", "")
    assert all(part in text for part in ("名单文件暂时读不出", "磁盘", "权限", "membership.json.signed-roster", "不用重启"))
    assert text != DAMAGED_TEXT and "message" not in good["tailnets"][0]
    assert (newly_damaged(good, bad, code), newly_damaged(bad, bad, code)) == (["net"], [])
    assert newly_damaged(good, bad) == [] and code in SIDECAR_CODES


def test_readiness_holds_while_the_list_admits_somebody():
    from mobe.core.edge.services.tailnet import public_observation
    from mobe.core.edge.services.tailnet.lifecycle.projection import readiness_from_observation

    for listed in (["b"], []):
        observation = public_observation(_listed_status(listedDeviceIds=listed)) | {"observedMonotonic": 0.0}
        value = readiness_from_observation(
            current=True, observation=observation, zenoh_active=True, orgfs_active=True, monotonic=900.0,
        )
        assert value["member"] is bool(listed)
        assert "deviceId" not in str(observation) and "listedDeviceIds" not in str(observation)
