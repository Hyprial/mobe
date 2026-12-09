from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.user_key.issuer import bridge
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
        return {"state": "bound", "code": ""}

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

    result = step("/home", "/state", "owner", SimpleNamespace(owner="owner"))

    assert result == {"state": "bound", "code": ""}
    assert identity.closed is True
    assert calls["binding"][1]["issuer"] == "https://issuer.example"
    assert calls["binding"][1]["now"] == 12.5
    assert calls["binding"][1]["issue_binding"].__name__ == "issue_binding"
    assert callable(calls["binding"][1]["keys"])


def test_login_user_key_step_falls_back_to_local_key_when_profile_fails(monkeypatch):
    monkeypatch.setattr(
        bridge, "ensure_login_user_key", lambda *args: {"state": "local", "code": ""}
    )

    def resolve(home):
        raise RuntimeError("no profile")

    step = login_user_key_step(
        identity_factory=lambda: pytest.fail("identity must not be built"),
        profile_resolver=resolve,
        transport=SimpleNamespace(),
    )

    assert step("/home", "/state", "owner", None) == {"state": "local", "code": ""}
