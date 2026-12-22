"""Exercise applicant dispatch through the real route and roster filters, without contacting a peer."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mobe.core.app.application.messaging import direct_users
from mobe.core.app.application.messaging.direct_users import peer
from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.runtime.ports import TailnetError
from mobe.kernel import DaemonRequestError, mint_group_id


@pytest.fixture
def application(monkeypatch):
    space = "00000000-0000-4000-8000-000000000001"
    org = "group-" + space
    directory = SimpleNamespace(name=org, space_id=space)
    fs = SimpleNamespace(spaces=lambda: [directory])
    monkeypatch.setattr(direct_users, "_admission_scope", lambda fs, key: (key, "net", "user:host"))
    revision = "a" * 64
    local = dict(uid="u.ou_" + "1" * 32, deviceId="node-b", owner="guest",
                 revision=revision, state="active", addedAt="1")
    remote = dict(uid="u.ou_" + "2" * 32, deviceId="node-a", owner="host",
                  revision=revision, state="active", addedAt="2")
    roster = dict(spaceId=space, tailnetId="net", revision=revision, tailnetRevision=1,
                  members=[local, remote], authorityDeviceId="node-a")
    caller = SimpleNamespace(subject="user:" + local["uid"], via="operator", on_behalf_of=None)
    send = Mock(return_value=True)
    groups = SimpleNamespace(channel=SimpleNamespace(send=send))
    app = SimpleNamespace(
        owner="guest", node_id="node-b", agents=SimpleNamespace(get=lambda key: None),
        trusted_owner_uid=lambda: local["uid"],
        _history_caller=lambda *args: caller, _direct_messages=SimpleNamespace(groups=groups),
        _bound_inbox_uid=lambda: local["uid"], _dm_roster=Mock(return_value=roster),
        _require_orgfs_runtime=lambda: SimpleNamespace(facade=fs),
    )
    params = dict(action="apply", conversationId=mint_group_id(), title="Support", org=org,
                  recipient="agent:host:node-a:a." + "r" * 26, confirm=True, request="a" * 32)

    def submit(**overrides):
        return authority.handle(app, {**params, **overrides}, "ipc")

    return SimpleNamespace(**locals())


@pytest.mark.parametrize("code", [
    "AUTHORITY_UNREACHABLE", "MEMBERSHIP_SIDECAR_TIMEOUT", "FORWARD_PROTOCOL", "MEMBERSHIP_LEASE_EXPIRED",
])
def test_roster_outage_precedes_send_and_fresh_request_can_recover(application, code):
    a = application
    a.app._dm_roster.side_effect = TailnetError("private sidecar diagnostic", code=code)
    assert list(peer.routes_for(a.app)) == []
    with pytest.raises(DaemonRequestError) as caught:
        a.submit()
    a.send.assert_not_called()
    assert caught.value.code == "DAEMON_UNAVAILABLE"
    assert "private sidecar diagnostic" not in str(caught.value)
    a.app._dm_roster.side_effect = None
    assert a.submit(request="b" * 32) == {"ok": True, "items": []}
    a.send.assert_called_once()
    assert a.send.call_args.args[3]["request"] == "b" * 32


def test_required_route_trace_repeats_for_each_failed_request(application):
    a = application
    traces = []
    a.app._log_trace = lambda *args, **fields: traces.append((args, fields))
    a.app._dm_roster.side_effect = TailnetError("private sidecar diagnostic", code="AUTHORITY_UNREACHABLE")
    for _ in range(2):
        with pytest.raises(DaemonRequestError):
            a.submit()
    assert [fields["reason"] for _args, fields in traces] == [
        "AUTHORITY_UNREACHABLE", "AUTHORITY_UNREACHABLE",
    ]


def test_required_route_trace_keeps_unverified_roster_reason(application):
    a = application
    traces = []
    a.app._log_trace = lambda *args, **fields: traces.append((args, fields))
    a.app._dm_roster.return_value = None
    for _ in range(2):
        assert list(peer.routes_for(a.app, required_org=a.org)) == []
    assert [fields["reason"] for _args, fields in traces] == [
        "unverified_roster", "unverified_roster",
    ]



@pytest.mark.parametrize("case", ["session", "delegated", "wrong-user", "unconfirmed", "wrong-org", "wrong-target",
                                  "wrong-authority", "missing-seat", "revoked", "bad-pin", "conflict"])
def test_invalid_identity_or_scope_never_sends(application, case):
    a = application
    if case == "session":
        a.caller.via = "session"
    elif case == "delegated":
        a.caller.on_behalf_of = "user:guest"
    elif case == "wrong-user":
        a.caller.subject = "user:intruder"
    elif case == "unconfirmed":
        a.params.update(confirm=False)
    elif case == "wrong-org":
        a.params.update(org="group-other")
    elif case == "wrong-target":
        a.params["recipient"] = a.params["recipient"].replace("node-a", "node-c")
    elif case == "wrong-authority":
        a.roster.update(authorityDeviceId="node-c")
    elif case == "missing-seat":
        a.roster["members"].remove(a.local)
    else:
        code = {"revoked": "MEMBER_REVOKED", "bad-pin": "AUTHORITY_PIN_MISMATCH", "conflict": "MEMBER_CONFLICT"}[case]
        a.app._dm_roster.side_effect = TailnetError("denied", code=code)
    with pytest.raises(DaemonRequestError) as caught:
        a.submit()
    assert caught.value.code == "CALLER_NOT_AUTHORIZED"
    a.send.assert_not_called()


def test_other_organization_outage_does_not_mask_the_target(application):
    a = application
    other = SimpleNamespace(space_id="00000000-0000-4000-8000-000000000000", name="group-other")
    a.fs.spaces = lambda: [other, a.directory]

    def read(net, space):
        if space == other.space_id:
            raise TailnetError("unrelated timeout", code="MEMBERSHIP_SIDECAR_TIMEOUT")
        return a.roster

    a.app._dm_roster.side_effect = read
    assert a.submit()["ok"]
    a.send.assert_called_once()
