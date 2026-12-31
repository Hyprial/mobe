"""F06.08 evidence rejects stale or unrelated invitations and grants."""

from dataclasses import dataclass, replace
from types import SimpleNamespace as Row

import pytest

from contract.e2e.product.identity_evidence import checked_once
from scripts.ci.project_release import catalog


def test_only_retained_scope_registered():
    cases = [(case.code, case.scope, case.checks) for case in catalog.load("3176")
             if case.test == "contract/e2e/product/reissue/verify.py"]
    assert cases == [("F06.08", "partial", ("action", "outcome", "recovery"))]


@pytest.fixture
def check():
    from contract.e2e.product.reissue import verify
    return verify


def test_only_independent_replacement_from_same_authority(check):
    address = Row(org_id="s", issuer="issuer", authority_server_public="authority")
    old = Row(address=address, expires_at_ms=1, secret=b"first")
    fresh = Row(address=address, expires_at_ms=101, secret=b"next")
    assert check.replaced(old, fresh, "s", 100)
    for change in ({"org_id": "other"}, {"issuer": "other"}, {"authority_server_public": "other"}):
        other = Row(**{**vars(address), **change})
        assert not check.replaced(old, Row(**{**vars(fresh), "address": other}), "s", 100)
    for change in ({"secret": old.secret}, {"expires_at_ms": 100}):
        assert not check.replaced(old, Row(**{**vars(fresh), **change}), "s", 100)
    assert not check.replaced(old, fresh, "other", 100)
    assert not check.replaced(old, fresh, "s", 0)


def test_only_an_explicit_expiry_refusal_is_evidence(check):
    class Refusal(Exception):
        def __init__(self, code, missing=False):
            self.code = code
            self.response_missing = missing

    def request(code, missing=False):
        def submit(node, method, params):
            assert node == "member" and method == "org.join" and params == {"link": "expired"}
            if code:
                raise Refusal(code, missing)
            return {"ok": True}
        return submit

    def observed(code, missing=False):
        return check.expiry(request(code, missing), Refusal, "member", "expired")

    assert observed("INVITE_EXPIRED") is True
    assert observed("INVITE_EXPIRED", True) is None
    assert observed("REQUEST_PENDING") is None
    assert observed("INVITE_INVALID") is False
    assert observed("") is False


def test_only_the_matching_device_and_role_keep_the_seat(check):
    peer = check.Peer("member", "u.m", "desktop")
    login = {"authenticated": True, "deviceReady": True, "owner": "member"}
    device = {"owner": "member", "deviceId": "desktop"}
    seat = {"org": "group-s", "spaceId": "s", "state": "active", "role": "member", "authorityDevice": False}
    assert check.seated(peer, login, device, [seat], "s", "member")
    assert not check.seated(peer, login, device, [seat, seat], "s", "member")
    assert not check.seated(peer, login, device, [seat, {**seat, "org": "other"}], "s", "member")
    assert not check.seated(peer, login, device, [seat], "other", "member")
    for change in ({"role": "owner"}, {"state": "pending"}, {"authorityDevice": True}, {"authorityDevice": None}):
        assert not check.seated(peer, login, device, [{**seat, **change}], "s", "member")
    assert not check.seated(replace(peer, device="other"), login, device, [seat], "s", "member")
    assert not check.seated(peer, {**login, "loginExpired": True}, device, [seat], "s", "member")
    assert not check.seated(peer, login, {**device, "owner": "other"}, [seat], "s", "member")


def test_direct_join_cannot_prove_an_authoritative_preview(check):
    report = dict.fromkeys(("refused", "expired", "redacted", "noAdmission", "beforeClose",
                            "cancelled", "clean", "joined", "original", "preview", "checked", "rechecked", "identity"), True)
    report["receipts"] = 1
    assert check.verdict(report, True) == ("PASS", "PASS", "PASS")
    assert check.verdict({**report, "preview": False}, True) == ("PASS", "PASS", "BLOCKED")
    assert check.verdict({**report, "identity": False}, True)[2] == "FAIL"
    assert check.verdict({**report, "checked": False}, True)[2] == "FAIL"
    assert check.verdict({**report, "rechecked": False}, True)[2] == "FAIL"
    assert check.verdict({**report, "receipts": True}, True)[1] == "FAIL"
    assert check.verdict(report, False)[1] == "FAIL"
    for key in ("joined", "original", "receipts"):
        for value in (False, 2):
            assert check.verdict({**report, key: value}, True)[1] == "FAIL"
    for key in ("refused", "expired", "redacted", "noAdmission", "beforeClose", "cancelled", "clean"):
        assert "FAIL" in check.verdict({**report, key: False}, True)


def test_admission_at_any_checkpoint_or_missing_order_stops_the_replacement(check):
    ok = {"expired": True, "beforeClose": True, "cancelled": True, "beforeConfirmation": True}

    def simulate(changes, writes=0):
        observations = []
        for stage, unchanged in changes.items():
            passed = check.checkpoint(observations, {"step": stage, "writes": writes}, unchanged)
            if not passed:
                return False
        return check.complete(observations)

    assert simulate(ok)
    for stage in ok:
        assert not simulate({**ok, stage: False})
        assert not simulate({k: v for k, v in ok.items() if k != stage})
    assert not simulate(dict(reversed(list(ok.items()))))
    assert not simulate(ok, writes=1)
    assert not simulate(ok, writes=False)
    late = []
    assert not check.checkpoint(late, {"step": "cancelled", "writes": 0}, True)
    for stage in ok:
        assert not check.checkpoint(late, {"step": stage, "writes": 0}, True)
    assert not check.complete(late)


@dataclass(frozen=True)
class Ticket:
    address: object
    secret: bytes
    expires_at_ms: int

    @property
    def link(self):
        return "mobe://join#v4." + ("expired" if self.expires_at_ms == 1 else self.secret.decode())


@pytest.mark.parametrize("change", [
    "none", "new-seat", "inherited-group", "same-ticket", "owner-device",
    "initial-space", "initial-left", "expired-space", "expired-left",
    "owner-space", "member-space", "missing-space", "owner-left", "member-left",
])
def test_refusal_before_publication_and_exact_grants_afterward(check, monkeypatch, change):
    monkeypatch.setattr(check, "uuid4", lambda: "space")
    events = []
    owner = Row(root="home-a")
    member = Row(root="home-b")
    org = "group-space"
    lab = Row(a=owner, b=member, recipients_ready=True, protected=set(), devices={}, subjects={})
    for role in ("a", "b"):
        lab.devices[role] = Row(owner=role, device_id=role, device_uid=role)
        lab.subjects[role] = Row(user_id=role, device_uid=role)
    address = Row(org_id="space", issuer="issuer", authority_server_public="authority")
    old = Ticket(address, b"old", 10**15)
    fresh = old if change == "same-ticket" else replace(old, secret=b"new")

    def request(name, method, params):
        joined = "new joined" in events
        side = "owner" if name == "a" else "member"
        if method == "org.invite":
            return {"link": old.link, "org": org, "spaceId": "space"}
        if method == "org.list":
            rows = [{"org": "existing", "spaceId": "base"}]
            if name == "a" or joined or (events and change == "new-seat"):
                rows.append({"org": org, "spaceId": "space", "role": side,
                             "authorityDevice": name == "a" or change == "owner-device", "state": "active"})
            left = (change == "initial-left" and name == "a") or (change == "expired-left" and events and name == "b")
            return {"orgs": rows, "leftOrgs": [org] if left or (joined and change == side + "-left") else []}
        if method == "orgfs.members":
            assert params == {"spaceId": "space"}
            rows = [{"user": "user:a", "uidRef": "u.a", "space_id": "space"}]
            if joined:
                rows.append({"user": "user:b", "uidRef": "u.b", "space_id": "space"})
            if change == "initial-space" or (change == "expired-space" and events) or (joined and change == side + "-space"):
                rows[-1]["space_id"] = "another"
            if joined and change == "missing-space":
                del rows[-1]["space_id"]
            return {"members": rows}
        if method == "onboarding.status":
            return {"deviceReady": True, "authenticated": True, "owner": name}
        if method == "org.use":
            return {"current": org}
        assert method == "org.network" and params["org"] == org
        return {"self": {"owner": name, "deviceId": name}}

    owner.request = lambda *args: request("a", *args)
    member.request = lambda *args: request("b", *args)
    owner.command = lambda *args: {"org": org, "devicePublished": True}

    class Expired(Exception):
        response_missing = False
        code = "INVITE_EXPIRED"

    def refuse(node, method, params):
        assert node == member and method == "org.join" and params["link"] == replace(old, expires_at_ms=1).link
        events.append("old refused")
        raise Expired

    def browser(node, phase, **inputs):
        if phase == "publish":
            assert node == owner and events == ["old refused"]
            events.append("new published")
            return {"matches": True, "cancelled": True, "link": fresh.link}
        assert node == member and phase == "invite" and events[-1] == "new published"
        assert inputs["expired"] == replace(old, expires_at_ms=1).link and inputs["link"] == fresh.link
        for stage in ("expired", "beforeClose", "cancelled", "beforeConfirmation"):
            assert inputs["checkpoint"]({"step": stage, "writes": 0})
        events.append("new joined")
        return dict(refused=True, expired=True, redacted=True, noAdmission=True, beforeClose=True, cancelled=True,
                    clean=True, joined=True, original=True, receipts=1, preview=False)

    def members():
        return {"a", "b"} if change == "inherited-group" and "new joined" in events else {"a"}

    api = Row(ORGANIZATION="example", checked_once=checked_once, group_fixture=lambda *args: ("group", members),
              daemon_request=refuse, RequestPortError=Expired, browser=browser,
              open_invitation={old.link: old, fresh.link: fresh}.__getitem__)
    checks = dict.fromkeys(check.CHECKS, "BLOCKED")
    if change in ("initial-space", "initial-left"):
        with pytest.raises(RuntimeError, match="initial seats unverified"):
            check.exercise(api, lab, "existing", checks)
        assert events == []
        return
    check.exercise(api, lab, "existing", checks)
    if change in ("same-ticket", "new-seat", "expired-space", "expired-left"):
        assert checks["action"] == "FAIL" and "new joined" not in events
        assert ("new published" in events) is (change == "same-ticket")
    else:
        assert events == ["old refused", "new published", "new joined"]
        assert checks == {"action": "PASS", "outcome": "PASS" if change == "none" else "FAIL", "recovery": "BLOCKED"}
