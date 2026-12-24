"""The sign-in stand-in of the group member scenario, driven through the product's own client parsers (#2132, #2453)."""

import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mobe.core.app.identity.jwks import JwksMailboxRequestVerifier, load_keys
from mobe.core.app.user_key.issuer.client import IssuerClient
from mobe.core.domain.cells.kinds.org.network.request.address import OrgAddressV2, encode_address_v2
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox.client import MailboxHttpClient
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox.wire import BetterAuthMailboxWireContract
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.core.domain.cells.kinds.user.onboarding.credentials.org_registry.wire import (
    BetterAuthOrgRegistryWireContract,
    parse_org_row,
)
from mobe.core.domain.cells.kinds.user.onboarding.ports import AuthProfile, HttpTransport
from mobe.identity import UserKey

E2E = Path(__file__).resolve().parents[4] / "contract/e2e"
REGISTRY = "/api/auth/mobe/org-registry/orgs"
MAILBOX = "/api/auth/mobe/org-request"
USER_KEY = "/api/auth/mobe/user-key"
NODEKEY = "nodekey:" + "1a" * 32
NONCE = "AAAAAAAAAAAAAAAAAAAAAA"


class Run:
    """One running stand-in, a client that trusts its CA and every secret value the client has seen."""

    def __init__(self, modules, issuer, ca, log):
        self.auth, self.issuer, self.ca, self.log = modules, issuer, ca, log
        self.origin = issuer.origin
        self.transport = HttpTransport(ca_bundle=str(ca))
        self.oidc = OidcClient(self.transport)
        self.profile = AuthProfile(issuer=self.origin, client_id="mobe")
        self.opener = self.transport.build_opener(urllib.request.ProxyHandler({}))
        self.now = [None]
        self.secrets = {value for account in issuer.accounts for value in (account.password, account.email)}

    def call(self, method, path, *, body=None, form=None, token=None, headers=()):
        headers = dict(headers)
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        if form is not None:
            data, headers["Content-Type"] = urlencode(form).encode(), "application/x-www-form-urlencoded"
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.origin + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.load(response), response.headers
        except urllib.error.HTTPError as error:
            return error.code, json.load(error), error.headers

    def browser(self, account):
        status, _, headers = self.call("POST", "/api/auth/sign-in/email", headers={"Origin": self.origin},
                                       body={"email": account.email, "password": account.password})
        assert status == 200
        cookie = headers["Set-Cookie"].split(";")[0]
        self.secrets.add(cookie.split("=", 1)[1])
        return {"Origin": self.origin, "Cookie": cookie}

    def device(self):
        endpoints = self.oidc.fetch_endpoints(self.profile)
        authorization = self.oidc.request_device_authorization(endpoints, self.profile)
        self.secrets |= {authorization.device_code, authorization.user_code}
        return endpoints, authorization

    def login(self, index):
        account = self.issuer.accounts[index]
        endpoints, authorization = self.device()
        assert self.oidc.poll_device_token_once(endpoints, self.profile, authorization).outcome == "pending"
        browser = self.browser(account)
        assert self.call("GET", "/api/auth/get-session", headers=browser)[1]["user"]["emailVerified"] is True
        assert self.call("GET", f"/api/auth/device?user_code={authorization.user_code}", headers=browser)[0] == 200
        approved = self.call("POST", "/api/auth/device/approve", headers=browser,
                             body={"userCode": authorization.user_code})
        assert approved[0] == 200
        result = self.oidc.poll_device_token_once(endpoints, self.profile, authorization)
        assert result.outcome == "tokens"
        self.secrets |= {result.access_token, result.refresh_token}
        assert self.oidc.fetch_userinfo(endpoints, result.access_token) == (account.username, account.uid)
        return result.access_token, result.refresh_token

    def mailbox(self, request, *, bearer):
        status, payload, _ = MailboxHttpClient(self.transport).send_json(
            issuer=self.origin, request=request, auth_header=("Authorization", f"Bearer {bearer}"), timeout=10)
        return status, payload

    def address(self, org_id, mailbox_id):
        return encode_address_v2(OrgAddressV2(org_id=org_id, issuer=self.origin, mailbox_id=mailbox_id,
                                              authority_server_public=NODEKEY))


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(E2E))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    import _signin_stand_in as auth
    import _signin_stand_in_orgs as orgs

    ca, certificate, key = auth.write_certificates(tmp_path)
    offset = [0.0]
    issuer = auth.Issuer(clock=lambda: time.time() + offset[0])
    orgs.Registry(issuer)
    orgs.Mailboxes(issuer)
    log = io.StringIO()
    with auth.Server(issuer, certificate, key, log):
        running = Run(auth, issuer, ca, log)
        running.offset = offset
        yield running


def test_the_product_clients_accept_a_whole_two_account_run_and_no_secret_is_logged(run, capfd):
    (a_token, a_refresh), (b_token, _) = run.login(0), run.login(1)
    a, b = run.issuer.accounts

    status, rotated, _ = run.call("POST", "/api/auth/oauth2/token", form={
        "grant_type": "refresh_token", "client_id": "mobe", "refresh_token": a_refresh})
    assert status == 200 and rotated["refresh_token"] != a_refresh
    run.secrets |= {rotated["access_token"], rotated["refresh_token"]}

    keys = load_keys(run.origin, lambda url: run.call("GET", url.removeprefix(run.origin))[1])

    def post_json(url, document):
        return run.call("POST", url.removeprefix(run.origin), body=dict(document), token=a_token)[:2]

    client = IssuerClient(issuer=run.origin, post_json=post_json)
    signing = Ed25519PrivateKey.generate()
    public = base64.b64encode(signing.public_key().public_bytes_raw()).decode()
    challenge = client.challenge(device_uid=uuid4().hex, public_key=public)
    proof = base64.b64encode(signing.sign(challenge["challenge"].encode())).decode()
    bound = client.bind(challenge_id=challenge["challengeId"], proof=proof)
    found = client.lookup(subject=a.uid, key_id=bound["keyId"])
    binding = UserKey.verify_binding(found["binding"], issuer=run.origin, keys=keys, now=time.time())
    assert (binding.owner, binding.sub, binding.public_key) == (a.username, a.uid, public)
    assert UserKey.verify_revocations(found["revocations"], issuer=run.origin, keys=keys, now=time.time()).sub == a.uid

    registry, org_id = BetterAuthOrgRegistryWireContract(), str(uuid4())
    claim = registry.build_claim_org(org_id, "group")
    status, payload = run.mailbox(claim, bearer=a_token)
    assert registry.parse_claim_org(requested_id=org_id, requested_type="group", expected_creator_uid=a.uid,
                                    status=status, payload=payload).outcome == "created"

    wire = BetterAuthMailboxWireContract()
    status, payload = run.mailbox(wire.build_create_mailbox("public"), bearer=a_token)
    created, capability = wire.parse_create_mailbox(run.origin, status, payload)
    run.secrets.add(capability)
    address = run.address(org_id, created.mailbox_id)
    assert run.call("POST", f"{REGISTRY}/{org_id}/join-address", token=a_token, body={"joinAddress": address})[0] == 200
    assert run.call("GET", f"{REGISTRY}/{org_id}/join-address", token=b_token)[1]["joinAddress"] == address

    posted = wire.build_post_request(created.mailbox_id, device_public_key=NODEKEY, nonce=NONCE)
    receipt = wire.parse_post_request(created.mailbox_id, *run.mailbox(posted, bearer=b_token))
    assert wire.parse_post_request(created.mailbox_id, *run.mailbox(posted, bearer=b_token)).request_id == receipt.request_id
    page = wire.parse_list_requests(
        created.mailbox_id, *run.mailbox(wire.build_list_requests(created.mailbox_id), bearer=capability))
    [item] = page.items
    verifier = JwksMailboxRequestVerifier(transport=run.transport)
    verified = verifier.verify_request(item, expected_issuer=run.origin, expected_mailbox_id=created.mailbox_id,
                                       now_ms=int(time.time() * 1000))
    assert (verified.sub, verified.preferred_username, verified.device_public_key) == (b.uid, b.username, NODEKEY)
    run.secrets.add(item.request_jwt)

    reply = wire.build_reply_request(created.mailbox_id, receipt.request_id, decision="approve",
                                     reply_ciphertext="c2VhbGVkLXJlcGx5LWJ5dGVz", error_code=None, retry_after_ms=None)
    wire.parse_reply_request(created.mailbox_id, receipt.request_id, *run.mailbox(reply, bearer=capability))
    read = wire.build_read_request(created.mailbox_id, receipt.request_id)
    view = wire.parse_read_request(created.mailbox_id, receipt.request_id, *run.mailbox(read, bearer=b_token))
    assert (view.status, view.decision) == ("replied", "approved")

    status, joined, _ = run.call("POST", f"{REGISTRY}/{org_id}/members/self", token=b_token, body={})
    assert (status, joined) == (201, {"orgId": org_id, "memberUid": b.uid, "created": True})
    row = run.call("GET", f"{REGISTRY}/{org_id}", token=b_token)[1]["org"]
    assert parse_org_row(row, expected_creator_uid=b.uid, allow_redacted=True).creator is None
    removed = run.call("POST", f"{REGISTRY}/{org_id}/members/remove", token=a_token, body={"memberUid": b.uid})
    assert removed[1]["deleted"] is True
    assert run.call("GET", f"{REGISTRY}/{org_id}", token=b_token)[0] == 404

    written = run.log.getvalue() + "".join(capfd.readouterr())
    assert f"POST {MAILBOX}/request/{{id}}/reply 201" in written
    assert not [value for value in run.secrets if value in written]
    for header in ("Bearer", "Authorization", "Cookie", "user_code", org_id, created.mailbox_id, a.uid):
        assert header not in written


def test_sign_in_and_device_codes_are_refused(run):
    account = run.issuer.accounts[0]
    credentials = {"email": account.email, "password": account.password}
    assert run.call("POST", "/api/auth/sign-in/email", body=credentials)[0] == 403
    wrong = run.call("POST", "/api/auth/sign-in/email", headers={"Origin": run.origin},
                     body={**credentials, "password": "wrong"})
    assert wrong[0] == 401 and wrong[1]["code"] == "INVALID_EMAIL_OR_PASSWORD"
    assert run.call("GET", "/api/auth/get-session")[0] == 401
    assert run.call("POST", "/api/auth/device/code", form={"client_id": "other"})[1]["error"] == "invalid_client"

    _, authorization = run.device()
    approve = {"userCode": authorization.user_code}
    assert run.call("POST", "/api/auth/device/approve", headers={"Origin": run.origin}, body=approve)[0] == 401
    assert run.call("GET", "/api/auth/device?user_code=NOPE")[0] == 400

    def poll(code, client_id="mobe"):
        return run.call("POST", "/api/auth/oauth2/token", form={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": client_id,
            "device_code": code})[1]["error"]

    assert poll("unknown") == "invalid_grant"
    assert poll(authorization.device_code, "other") == "invalid_client"
    assert poll(authorization.device_code) == "authorization_pending"
    run.offset[0] = 601
    assert poll(authorization.device_code) == "expired_token"
    assert run.call("POST", "/api/auth/device/approve", headers=run.browser(account), body=approve)[0] == 400


def test_tokens_and_user_keys_are_refused(run):
    (token, refresh), (other, _) = run.login(0), run.login(1)
    form = {"grant_type": "refresh_token", "client_id": "mobe", "refresh_token": refresh}
    assert run.call("POST", "/api/auth/oauth2/token", form=form)[0] == 200
    assert run.call("POST", "/api/auth/oauth2/token", form=form)[1]["error"] == "invalid_grant"
    assert run.call("GET", "/api/auth/oauth2/userinfo", token="forged")[0] == 401
    assert run.call("GET", "/api/auth/unknown")[0] == 404

    signing = Ed25519PrivateKey.generate()
    public = base64.b64encode(signing.public_key().public_bytes_raw()).decode()

    def challenge():
        return run.call("POST", f"{USER_KEY}/challenge", token=token,
                        body={"deviceUid": uuid4().hex, "publicKey": public})[1]

    def bind(issued, key, bearer=token):
        proof = base64.b64encode(key.sign(issued["challenge"].encode())).decode()
        return run.call("POST", f"{USER_KEY}/bind", token=bearer,
                        body={"challengeId": issued["challengeId"], "proof": proof})[:2]

    assert bind(challenge(), Ed25519PrivateKey.generate()) == (400, {"error": "invalid_proof"})
    issued = challenge()
    assert bind(issued, signing, other)[0] == 404
    assert bind(issued, signing)[0] == 200
    assert bind(issued, signing)[0] == 404
    lookup = run.call("POST", f"{USER_KEY}/lookup", token=other,
                      body={"subject": run.issuer.accounts[0].uid, "keyId": issued["keyId"]})
    assert lookup[0] == 403
    run.offset[0] = 901
    assert run.call("GET", "/api/auth/oauth2/userinfo", token=token)[0] == 401


def test_registry_and_mailbox_access_is_refused(run):
    (owner, _), (other, _) = run.login(0), run.login(1)
    org_id, personal = str(uuid4()), str(uuid4())

    def claim(org, kind, token):
        status, body, _ = run.call("POST", REGISTRY, token=token, body={"id": org, "type": kind})
        return status, body.get("error")

    assert claim(org_id, "group", owner)[0] == 201
    assert run.call("POST", f"{REGISTRY}/{org_id}/members/self", token=owner, body={})[0] == 201
    assert claim(org_id, "group", other) == (409, "org_id_conflict")
    assert claim(org_id, "personal", owner) == (409, "org_type_mismatch")
    assert claim("not-a-uuid", "group", owner)[0] == 400
    assert claim(personal, "personal", owner)[0] == 201
    assert claim(str(uuid4()), "personal", owner) == (409, "personal_org_exists")
    assert run.call("GET", f"{REGISTRY}/{org_id}", token=other)[1] == {"error": "org_not_found"}
    assert run.call("POST", f"{REGISTRY}/{personal}/members/self", token=other, body={})[0] == 404
    assert run.call("GET", f"{REGISTRY}/{personal}/join-address", token=other)[0] == 404
    for path, body in (("join-address", {"joinAddress": None}), ("delete", {}), ("members/remove", {"memberUid": "x"})):
        assert run.call("POST", f"{REGISTRY}/{org_id}/{path}", token=other, body=body)[0] == 403
    foreign = run.address(str(uuid4()), "A" * 22)
    assert run.call("POST", f"{REGISTRY}/{org_id}/join-address", token=owner, body={"joinAddress": foreign})[0] == 400

    assert run.call("POST", f"{MAILBOX}/mailbox", token=owner, body={"purpose": "other"})[0] == 400
    assert run.call("POST", f"{MAILBOX}/mailbox", token="forged", body={"purpose": "public"})[0] == 401
    first = run.call("POST", f"{MAILBOX}/mailbox", token=owner, body={"purpose": "public"})[1]
    second = run.call("POST", f"{MAILBOX}/mailbox", token=owner, body={"purpose": "invite"})[1]
    assert "expiresAt" in second and "expiresAt" not in first
    request = {"mailboxId": first["mailboxId"], "devicePublicKey": "A" * 43, "nonce": NONCE}
    assert run.call("POST", f"{MAILBOX}/request", token=other, body={**request, "nonce": "short"})[0] == 400
    assert run.call("POST", f"{MAILBOX}/request", token=other, body={**request, "mailboxId": "B" * 22})[0] == 404
    request_id = run.call("POST", f"{MAILBOX}/request", token=other, body=request)[1]["requestId"]
    assert run.call("GET", f"{MAILBOX}/request/{request_id}", token=owner)[0] == 404
    assert run.call("GET", f"{MAILBOX}/mailbox/requests", token=owner)[0] == 401
    reply = f"{MAILBOX}/request/{request_id}/reply"
    refusal = {"decision": "refuse", "reason": "invalid_request"}
    assert run.call("POST", reply, token=second["capability"], body=refusal)[0] == 404
    assert run.call("POST", reply, token=first["capability"], body={"decision": "approve"})[0] == 400
    assert run.call("POST", reply, token=first["capability"], body=refusal)[0] == 201
    assert run.call("POST", reply, token=first["capability"], body=refusal)[:2] == (
        409, {"error": "request_not_pending", "status": "refused"})
    for _ in range(2):
        assert run.call("POST", f"{MAILBOX}/mailbox/close", token=first["capability"])[0] == 200
    assert run.call("GET", f"{MAILBOX}/mailbox/requests", token=first["capability"])[0] == 410
    assert run.call("POST", f"{MAILBOX}/request", token=other, body=request)[1]["error"] == "mailbox_closed"


def test_the_launcher_hands_over_the_three_settings_and_leaves_nothing(tmp_path):
    child = tmp_path / "child.py"
    seen = tmp_path / "seen.json"
    child.write_text(f"""
import json, os, sys
sys.path.insert(0, {str(E2E)!r})
from _org_network_membership_auth import load_verified_invite_accounts
accounts = load_verified_invite_accounts(os.environ, count=2)
accounts.require_reachable()
names = ("MOBE_E2E_CA_FILE", "MOBE_E2E_ACCOUNTS_FILE", "MOBE_E2E_SIGNIN_STAND_IN")
open({str(seen)!r}, "w").write(json.dumps({{name: os.environ[name] for name in names}}))
raise SystemExit(7)
""", encoding="utf-8")
    log = tmp_path / "stand-in.log"
    done = subprocess.run([sys.executable, str(E2E / "run-with-signin-stand-in.py"), "--log", str(log), "--",
                           sys.executable, str(child)], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "NO_PROXY": "127.0.0.1"})
    assert (done.returncode, done.stdout, done.stderr) == (7, "", "")
    handed = json.loads(seen.read_text())
    assert handed["MOBE_E2E_SIGNIN_STAND_IN"] == "1"
    assert not Path(handed["MOBE_E2E_CA_FILE"]).parent.exists()
    assert log.read_text().splitlines() == ["signin-stand-in GET /healthz 200"]
