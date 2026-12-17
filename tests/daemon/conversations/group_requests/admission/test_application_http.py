"""Send synthetic new-chat form data through the operator HTTP and IPC request binding."""

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.runtime.ports import TailnetError
from tests.daemon.conversations.group_requests.admission.test_application_route import application as application
from tests.daemon.conversations.group_requests.group_request_support import group_daemon
from tests.daemon.conversations.group_surfaces.surface_support import http_call, http_server
from tests.support.golden.app import golden_daemon as golden_daemon


@pytest.mark.parametrize(("fault", "status", "reasons", "stages"), [
    ("healthy", 200, [], ["send_attempt", "confirmed"]),
    ("no-seat", 403, ["no_matching_local_seat"], ["no_unique_route"]),
    ("lost-login", 403, ["no_bound_user"], ["no_unique_route"]),
    ("wrong-org", 403, ["no_matching_org"], ["no_unique_route"]),
    ("empty", 403, ["no_matching_local_seat"], ["no_unique_route"]),
    ("MEMBER_REVOKED", 403, ["MEMBER_REVOKED", "unverified_roster"], ["no_unique_route"]),
    ("private detail", 403, ["roster_error", "unverified_roster"], ["no_unique_route"]),
    ("MEMBERSHIP_LEASE_EXPIRED", 503, ["MEMBERSHIP_LEASE_EXPIRED"], []),
    ("AUTHORITY_UNREACHABLE", 503, ["AUTHORITY_UNREACHABLE"], []),
    ("unconfirmed", 503, [], ["send_attempt", "unconfirmed"]),
])
def test_apply_as_local_operator(golden_daemon, monkeypatch, application, fault, status, reasons, stages):
    a = application
    boot = group_daemon(golden_daemon, monkeypatch)
    app = boot.app
    a.local.update(owner=app.owner, deviceId=app.node_id)
    a.app._direct_messages.close = lambda: None
    for key in ("_require_orgfs_runtime", "_dm_roster", "_bound_inbox_uid", "trusted_owner_uid", "_direct_messages"):
        monkeypatch.setattr(app, key, getattr(a.app, key), raising=False)
    resolve = app._history_caller
    seen = []
    events = []

    def identity(*args):
        caller = resolve(*args)
        seen.append((caller.via, caller.on_behalf_of, authority.member_id_of(app, caller.subject)))
        return caller

    def capture(level, component, event, **fields):
        if event.startswith("group.application."):
            events.append((event, fields))

    monkeypatch.setattr(app, "_history_caller", identity)
    monkeypatch.setattr(app, "_log", capture)
    if fault == "no-seat":
        a.roster["members"].remove(a.local)
    elif fault == "empty":
        a.roster["members"].clear()
    elif fault == "lost-login":
        monkeypatch.setattr(app, "_bound_inbox_uid", lambda: None)
        monkeypatch.setattr(app, "trusted_owner_uid", lambda: None)
    elif fault == "wrong-org":
        a.fs.spaces = lambda: []
    elif fault == "unconfirmed":
        a.send.return_value = False
    elif fault != "healthy":
        app._dm_roster.side_effect = TailnetError("private failure", code=fault)
    actual, _ = http_call(http_server(boot), "conversations.admission", a.params)
    assert actual == status
    assert seen == [("operator", None, authority.owner_member_id(app))]
    assert a.send.call_count == int("send_attempt" in stages)
    assert events == [
        *(("group.application.route", {"reason": reason}) for reason in reasons),
        *(("group.application.dispatch", {"stage": stage}) for stage in stages),
    ]
