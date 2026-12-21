"""``scripts/cleanup-test-orgs.py`` against an in-memory login service."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cleanup-test-orgs.py"
spec = importlib.util.spec_from_file_location("cleanup_test_orgs", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

ISSUER = "https://issuer.example.invalid"
PERSONAL = "11111111-1111-4111-8111-111111111111"
GROUP = "22222222-2222-4222-8222-222222222222"
JOINED = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"
UIDS = [f"{n}aaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" for n in range(3)]


def environ(**changes):
    accounts = [{"email": f"tester-{n}@example.com", "password": f"secret-{n}"} for n in (1, 2, 3)]
    return {
        "MOBE_STAGING_ISSUER": ISSUER,
        "MOBE_PROD_ISSUER": "https://prod.example.invalid",
        "MOBE_STAGING_ACCOUNTS_JSON": json.dumps({"origin": ISSUER, "accounts": accounts}),
        **changes,
    }


class Service:
    def __init__(self, *, delete_status=200):
        self.orgs = {PERSONAL: ("personal", UIDS[0]), GROUP: ("group", UIDS[0]),
                     JOINED: ("group", "someone"), OTHER: ("group", UIDS[1])}
        self.members = {JOINED: {UIDS[0]}}
        self.delete_status = delete_status
        self.deleted = []

    def mint(self, issuer, account, *, account_index, http_request):
        assert issuer == ISSUER
        return f"token-{account_index}"

    def http(self, url, *, method, headers, body):
        path = url.removeprefix(ISSUER)
        if path == "/.well-known/openid-configuration":
            return 200, {"issuer": ISSUER, "userinfo_endpoint": ISSUER + "/userinfo"}, []
        uid = UIDS[int(headers["authorization"].removeprefix("Bearer token-"))]
        if path == "/userinfo":
            return 200, {"sub": uid}, []
        path = path.removeprefix("/api/auth/mobe/org-registry/orgs")
        if method == "GET" and path == "":
            return 200, {"orgs": [
                {"id": org, "type": kind, "creator": owner if owner == uid else None,
                 "createdAt": 1_700_000_000_000, "joinAddress": None}
                for org, (kind, owner) in self.orgs.items()
                if owner == uid or uid in self.members.get(org, ())
            ]}, []
        org = path.removeprefix("/").removesuffix("/delete")
        assert method == "POST" and path.endswith("/delete") and self.orgs[org][1] == uid
        if self.delete_status == 200:
            del self.orgs[org]
            self.deleted.append(org)
            return 200, {"id": org, "deleted": True}, []
        return self.delete_status, {"error": "rate_limited"}, []


def run(service, *argv, env=None):
    return script.main(argv, environ=env or environ(), http=service.http, mint=service.mint)


def test_lists_created_organizations_without_deleting(capsys):
    service = Service()
    assert run(service) == 0
    out = capsys.readouterr().out
    assert service.deleted == []
    assert PERSONAL in out and GROUP in out and OTHER in out and JOINED not in out
    assert "--confirm" in out
    assert "tester-" not in out and "secret-" not in out and "token-" not in out


def test_confirm_deletes_only_what_the_selected_account_created(capsys):
    service = Service()
    assert run(service, "--confirm", "--account", "0") == 0
    assert sorted(service.deleted) == [PERSONAL, GROUP]
    assert sorted(service.orgs) == [JOINED, OTHER]
    assert "deleted 2 of 2" in capsys.readouterr().out


def test_a_failed_delete_is_reported(capsys):
    service = Service(delete_status=429)
    assert run(service, "--confirm", "--account", "1") == 1
    captured = capsys.readouterr()
    assert "deleted 0 of 1" in captured.out
    assert f"still registered: {OTHER}" in captured.err


@pytest.mark.parametrize("changes", [
    {"MOBE_PROD_ISSUER": ISSUER},
    {"MOBE_STAGING_ACCOUNTS_JSON": ""},
    {"MOBE_STAGING_ACCOUNTS_JSON": json.dumps({"origin": ISSUER, "accounts": [
        {"email": f"person-{n}@example.com", "password": "x"} for n in (1, 2, 3)]})},
])
def test_refuses_production_and_accounts_outside_the_test_slots(changes, capsys):
    service = Service()
    assert run(service, "--confirm", env=environ(**changes)) == 2
    assert service.deleted == []
    assert "refused" in capsys.readouterr().err


def test_refuses_an_unknown_slot():
    service = Service()
    assert run(service, "--confirm", "--account", "7") == 2
    assert service.deleted == []
