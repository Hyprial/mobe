from __future__ import annotations

from pathlib import Path

from mobe.core.domain.cells.kinds.user.onboarding.credentials import oidc, refresh
from mobe.core.domain.cells.kinds.user.onboarding.credentials.refresh import TokenSet
from mobe.core.domain.cells.kinds.user.onboarding.service import IdentityCredentialService


class _Client:
    def __init__(self, transport):
        self.transport = transport
        self.posts = []
        self.gets = []

    def fetch_endpoints(self, profile, *, timeout=None):
        return object()

    def request_json(self, url, *, data=None, headers=None, timeout=None):
        self.gets.append((url, headers))
        return 200, {"url": url}

    def request_json_body(self, url, *, document, headers=None, timeout=None):
        self.posts.append((url, document, headers))
        return 200, {"echo": document}


def test_with_access_token_keeps_the_token_inside_the_action(monkeypatch, tmp_path: Path):
    client = _Client(None)
    seen = {}

    monkeypatch.setattr(oidc, "OidcClient", lambda transport: client)

    def refresh_locked(home, **kwargs):
        seen["refresh"] = (home, kwargs)
        return TokenSet(access_token="access-secret", id_token=None)

    monkeypatch.setattr(refresh, "refresh_locked", refresh_locked)
    service = IdentityCredentialService()

    def action(post_json, get_json):
        assert post_json("https://issuer.example/challenge", {"deviceUid": "d"}) == (
            200,
            {"echo": {"deviceUid": "d"}},
        )
        assert get_json("https://issuer.example/jwks") == {"url": "https://issuer.example/jwks"}
        return "binding-documents"

    result = service.with_access_token(
        tmp_path,
        issuer="https://issuer.example",
        client_id="mobe",
        transport=object(),
        action=action,
        lock_held=True,
    )

    assert result == "binding-documents"
    assert client.posts[0][2]["Authorization"] == "Bearer access-secret"
    assert client.posts[0][1] == {"deviceUid": "d"}
    assert seen["refresh"][0] == tmp_path
    assert seen["refresh"][1]["issuer"] == "https://issuer.example"
    assert seen["refresh"][1]["client_id"] == "mobe"
