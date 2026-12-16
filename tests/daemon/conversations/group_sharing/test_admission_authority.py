"""Sealed application, review, session-only consumption and recovery."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.kernel import DaemonRequestError
from tests.daemon.conversations.group_sharing.test_group_peer import _pair
from tests.daemon.conversations.group_sharing.test_remote_members import ADD, _setup
from tests.support.golden.app import golden_daemon as golden_daemon

METHOD = "conversations.admission"
KEY = "a" * 32


@pytest.fixture
def service(golden_daemon, monkeypatch):
    boot, root = _setup(golden_daemon, monkeypatch)
    first, second, route, bus = _pair(boot, monkeypatch)
    for index, row in enumerate([route.local, route.peer]):
        row.update(uid="u.ou_" + str(index) * 32)
    monkeypatch.setattr(boot.app, "_direct_messages", first.channel.direct, raising=False)
    first.channel.direct.groups = first
    delivered = []

    def receive(message):
        delivered.append(message)
        return True

    monkeypatch.setattr(boot.app, "_local_delivery", SimpleNamespace(deliver=receive), raising=False)
    params = dict(conversationId=root, title="release", recipient=boot.address("alpha"),
                  request=KEY, confirm=True, org=route.org)

    def apply(**change):
        return authority._apply(second.app, second, {**params, **change})

    def review(action="list", **change):
        return boot.call(METHOD, **{**dict(conversationId=root, action=action, request=KEY), **change})["items"]

    def execute(agent="alpha"):
        return boot.call(ADD, agent, conversationId=root, member="application:" + KEY, idempotencyKey="try")

    return SimpleNamespace(**locals())


def test_confirmed_request_and_single_session_execution(service):
    s = service
    assert s.apply()["ok"]
    assert s.review()[0]["state"] == "pending"
    assert not s.delivered
    assert s.review("approve")[0]["state"] == "approved"
    msg, = s.delivered
    assert msg.recipient == s.params["recipient"] and KEY.encode() in msg.payload
    assert s.execute()["members"][-1]["memberId"] == "user:guest"
    assert s.review()[0]["state"] == "consumed"
    with pytest.raises(DaemonRequestError):
        s.execute()


@pytest.mark.parametrize("case", ["revoke", "elapsed", "seat", "wrong-agent", "operator", "pending"])
def test_no_effect_without_exact_live_grant(service, case, monkeypatch):
    s = service
    s.apply()
    actor = "alpha"
    if case != "pending":
        grant, = s.review("approve")
        if case == "revoke":
            s.review("revoke")
        if case == "elapsed":
            monkeypatch.setattr(authority, "_now", lambda: grant["expiresAt"])
        if case == "seat":
            s.route.local.update(addedAt="changed")
        if case == "wrong-agent":
            actor = "beta"
        if case == "operator":
            actor = s.first.local().read_status(s.root).state.created_by
    with pytest.raises(DaemonRequestError):
        s.execute(actor)
    assert not s.first.local().read_status(s.root).state.member("user:guest")


def test_requires_explicit_consent_and_correct_authority(service):
    s = service
    for field in [dict(confirm=False), dict(org="other"), dict(title="release-confusable")]:
        with pytest.raises((PermissionError, DaemonRequestError)):
            s.apply(**field)
    assert s.review() == []
    s.apply()
    with pytest.raises(DaemonRequestError):
        s.review("approve", who="alpha")
    assert not s.delivered


def test_parallel_consumers_append_once(service):
    service.apply()
    service.review("approve")

    def attempt(_):
        try:
            return service.execute()["entryId"]
        except DaemonRequestError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(list(filter(bool, pool.map(attempt, range(2))))) == 1
    assert service.review()[0]["state"] == "consumed"


def test_crash_between_group_commit_and_consumption_reconciles(service, monkeypatch):
    s = service
    s.apply()
    s.review("approve")
    write = authority.requests._write_read

    def interrupted(*args):
        write(*args)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(authority.requests, "_write_read", interrupted)
        with pytest.raises(InterruptedError):
            s.execute()
    entries = s.first.local().read_status(s.root).entries
    assert s.review()[0]["state"] == "consumed"
    with pytest.raises(DaemonRequestError):
        s.execute()
    assert s.first.local().read_status(s.root).entries == entries


def test_restart_after_approval_requires_original_actor(service, monkeypatch):
    s = service
    s.apply()
    s.review("approve")
    replacement, _, route, _ = _pair(s.boot, monkeypatch)
    route.local.update(s.route.local)
    route.peer.update(s.route.peer)
    s.first.channel.direct.groups = replacement
    with pytest.raises(DaemonRequestError):
        s.execute("beta")
    assert s.execute()["members"][-1]["memberId"] == "user:guest"
    assert s.review()[0]["state"] == "consumed"


@pytest.mark.parametrize("failure", ["channel", "application", "delivery"])
def test_unconfirmed_admission_uses_registered_transient_error(service, monkeypatch, failure):
    from mobe.kernel import ipc_errors

    if failure == "channel":
        monkeypatch.setattr(service.boot.app, "_direct_messages", None)
        invoke = service.review
    elif failure == "application":
        monkeypatch.setattr(service.second.channel, "send", lambda *args: False)
        invoke = service.apply
    else:
        service.apply()
        monkeypatch.setattr(service.boot.app._local_delivery, "deliver", lambda message: False)

        def invoke():
            return service.review("approve")

    with pytest.raises(ipc_errors.DaemonUnavailableError) as caught:
        invoke()
    assert caught.value.code == ipc_errors.DAEMON_UNAVAILABLE
    assert not service.first.local().read_status(service.root).state.member("user:guest")
