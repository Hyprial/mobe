from __future__ import annotations

import base64
import hashlib
import time
from types import SimpleNamespace

import pytest

from mobe.core.app.application.onboarding.service import BootstrapOnboardingGateway
from mobe.core.app.user_key.issuer import bridge
from mobe.core.app.user_key.issuer.client import IssuerError
from mobe.core.app.user_key.login_key import ensure_login_user_key
from mobe.kernel import machine_identity, MachineIdentity
from mobe.identity import IdentityTransactionLock, UserKey
from mobe.core.app.user_key.issuer.bridge import login_user_key_step, user_key_binding


class _Identity:
    def __init__(self) -> None:
        self.kwargs = None
        self.closed = False

    def with_access_token(self, home, *, issuer, client_id, transport, action, timeout, lock_held=False):
        self.kwargs = {
            "home": home,
            "issuer": issuer,
            "client_id": client_id,
            "transport": transport,
            "timeout": timeout,
            "lock_held": lock_held,
        }
        calls = []

        def post_json(url, document):
            calls.append((url, document))
            if url.endswith("/challenge"):
                return 200, {
                    "challengeId": "challenge-1",
                    "challenge": "sign-me",
                    "expiresAt": 1,
                    "keyId": "ed25519:" + "a" * 32,
                }
            if url.endswith("/bind"):
                return 200, {
                    "binding": "binding-token",
                    "expiresAt": 2,
                    "keyId": "ed25519:" + "a" * 32,
                }
            if url.endswith("/lookup"):
                return 200, {"binding": "binding-token", "revocations": "revocations-token"}
            raise AssertionError(url)

        def get_json(url):
            return {"url": url}

        self.calls = calls
        return action(post_json, get_json)

    def close(self):
        self.closed = True


def test_user_key_binding_uses_the_credential_action_and_returns_only_documents(monkeypatch):
    monkeypatch.setattr(bridge, "load_keys", lambda issuer, get_json: {"kid": "key"})
    identity = _Identity()
    issue, keys = user_key_binding(
        identity,
        home=SimpleNamespace(),
        issuer="https://issuer.example",
        client_id="mobe",
        transport=SimpleNamespace(),
        timeout=7.0,
    )

    result = issue(
        device_uid="device-1",
        public_key="public-key",
        subject="subject-1",
        sign=lambda challenge: "proof:" + challenge,
    )

    assert result == {"binding": "binding-token", "revocations": "revocations-token"}
    assert keys() == {"kid": "key"}
    assert identity.kwargs == {
        "home": identity.kwargs["home"],
        "issuer": "https://issuer.example",
        "client_id": "mobe",
        "transport": identity.kwargs["transport"],
        "timeout": 7.0,
        "lock_held": False,
    }
    assert [call[0].rsplit("/", 1)[-1] for call in identity.calls] == [
        "challenge", "bind", "lookup",
    ]
    assert identity.calls[1][1] == {"challengeId": "challenge-1", "proof": "proof:sign-me"}


def test_login_user_key_step_composes_profile_identity_and_binding(monkeypatch):
    identity = _Identity()
    calls = {}

    def binding(*args, **kwargs):
        calls["binding"] = (args, kwargs)
        return {"state": "bound", "code": None}

    monkeypatch.setattr(bridge, "ensure_login_user_key_and_binding", binding)
    monkeypatch.setattr(bridge, "ensure_login_user_key", lambda *args: {"state": "local"})
    step = login_user_key_step(
        identity_factory=lambda: identity,
        profile_resolver=lambda home: SimpleNamespace(
            issuer="https://issuer.example", client_id="mobe"
        ),
        transport=SimpleNamespace(),
        clock=lambda: 12.5,
    )

    result = step(
        "/home", "/state", "owner", SimpleNamespace(owner="owner"),
        MachineIdentity("known", "test", "fingerprint"),
    )

    assert result == {"state": "bound", "code": None}
    assert identity.closed is True
    assert calls["binding"][1]["issuer"] == "https://issuer.example"
    assert calls["binding"][1]["now"]() == 12.5
    assert calls["binding"][1]["issue_binding"].__name__ == "issue_binding"
    assert callable(calls["binding"][1]["keys"])


def test_login_user_key_step_falls_back_to_local_key_when_profile_fails(monkeypatch):
    monkeypatch.setattr(
        bridge, "ensure_login_user_key", lambda *args: {"state": "local", "code": None}
    )

    def resolve(home):
        raise RuntimeError("no profile")

    step = login_user_key_step(
        identity_factory=lambda: pytest.fail("identity must not be built"),
        profile_resolver=resolve,
        transport=SimpleNamespace(),
    )

    assert step(
        "/home", "/state", "owner", None,
        MachineIdentity("known", "test", "fingerprint"),
    ) == {"state": "local", "code": None}


OWNER = "alice@test.invalid"
SUBJECT = "test-sub"
ISSUER = "https://issuer.test.invalid"


class _BootstrapIdentity:
    def __init__(self, issuer, device_uid, public_key):
        self.issuer = issuer
        self.device_uid = device_uid
        self.public_key = public_key
        self.seen = []

    def with_access_token(self, home, *, issuer, client_id, transport, action, timeout, lock_held=False):
        assert lock_held is True
        raw = base64.b64decode(self.public_key)
        key_id = "ed25519:" + hashlib.sha256(raw).hexdigest()[:32]
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": "mobe-user-key", "sub": SUBJECT, "name": OWNER,
            "owner": "mobe", "keyId": key_id, "publicKey": self.public_key,
            "keyAlg": "Ed25519", "deviceUid": self.device_uid,
            "iat": now, "nbf": now, "exp": now + 30 * 86400, "jti": "jti",
        }
        revoked = {
            "iss": ISSUER, "aud": "mobe-user-key", "sub": SUBJECT, "seq": 1,
            "revokedKeyIds": [], "iat": now, "exp": now + 86400,
        }

        def post_json(url, document):
            self.seen.append((url, document))
            if url.endswith("/challenge"):
                return 200, {
                    "challengeId": "challenge-1", "challenge": "sign-me",
                    "expiresAt": 1, "keyId": key_id,
                }
            if url.endswith("/bind"):
                return 200, {
                    "binding": self.issuer.token(claims),
                    "expiresAt": claims["exp"], "keyId": key_id,
                }
            if url.endswith("/lookup"):
                return 200, {
                    "binding": self.issuer.token(claims),
                    "revocations": self.issuer.token(revoked, typ="mobe-user-key-revocations+jwt"),
                }
            raise AssertionError(url)

        return action(post_json, lambda url: {} )

    def close(self):
        return None


def test_bootstrap_gateway_passes_the_identity_lock_to_the_binding_step(
    tmp_path, issuer, home_and_device, monkeypatch
):
    home, device = home_and_device
    state_dir = tmp_path / "state"
    profile = SimpleNamespace(issuer=ISSUER, client_id="mobe")
    identity = _BootstrapIdentity(issuer, device.device_uid, None)
    ensure_login_user_key(home, state_dir, OWNER, device)
    record = UserKey.Store(
        state_dir=state_dir, owner=OWNER, subject=SUBJECT,
        device_uid=device.device_uid, identity=machine_identity(),
    ).load_for_signing()
    identity.public_key = record.public_key

    monkeypatch.setattr(bridge, "load_keys", lambda issuer_name, get_json: issuer.keys)
    gateway = BootstrapOnboardingGateway(
        runtime=SimpleNamespace(home=home, state_dir=state_dir),
        profile_resolver=lambda _home: profile,
        transport=object(),
        identity_factory=lambda: identity,
    )

    lock = IdentityTransactionLock.acquire(home)
    try:
        result = gateway.ensure_login_key(OWNER, device)
    finally:
        lock.close()

    assert result["state"] == "bound"


class _RevokedIdentity:
    def __init__(self, lookup_response=(200, {"binding": None, "revocations": "revocations-token"})):
        self.lookup_response = lookup_response
        self.calls = []

    def with_access_token(self, home, *, issuer, client_id, transport, action, timeout, lock_held=False):
        def post_json(url, document):
            self.calls.append(url.rsplit("/", 1)[-1])
            if url.endswith("/challenge"):
                return 403, {"code": "KEY_REVOKED"}
            if url.endswith("/lookup"):
                return self.lookup_response
            raise AssertionError(url)

        return action(post_json, lambda url: {})


def _issue_revoked(identity):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(bridge, "load_keys", lambda issuer, get_json: {"kid": "key"})
    try:
        issue, _keys = user_key_binding(
            identity,
            home=SimpleNamespace(),
            issuer="https://issuer.example",
            client_id="mobe",
            transport=SimpleNamespace(),
        )
        return issue(
            device_uid="device-1",
            public_key=base64.b64encode(b"x" * 32).decode(),
            subject="subject-1",
            sign=lambda challenge: "proof",
        )
    finally:
        monkeypatch.undo()


def test_user_key_binding_fetches_revocations_when_challenge_is_revoked():
    identity = _RevokedIdentity()
    result = _issue_revoked(identity)
    assert result == {"binding": None, "revocations": "revocations-token"}
    assert identity.calls == ["challenge", "lookup"]


@pytest.mark.parametrize("lookup_response", [
    (500, {}),
    (200, {"binding": "still-valid", "revocations": "revocations-token"}),
])
def test_user_key_binding_reraises_the_challenge_error_unless_lookup_is_null(lookup_response):
    identity = _RevokedIdentity(lookup_response)
    with pytest.raises(IssuerError):
        _issue_revoked(identity)
    assert identity.calls == ["challenge", "lookup"]


def test_key_id_matches_the_issuer_fixed_vector():
    assert bridge._key_id(base64.b64encode(bytes(range(32))).decode()) == (
        "ed25519:630dcd2966c4336691125448bbb25b4f"
    )
