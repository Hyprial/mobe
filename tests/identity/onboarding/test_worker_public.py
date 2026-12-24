"""The identity credential service's public protocol, in-process under the home lock.

The OIDC provider is the in-repo fake issuer on loopback.  This is a protocol
boundary test, not evidence of an external real login.
"""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import time

import pytest

from mobe.kernel import IdentityTransactionLock
from mobe.core.domain.cells.kinds.user.onboarding.credentials import oidc, refresh
from mobe.core.domain.cells.kinds.user.onboarding.credentials.refresh import TokenSet
from mobe.core.domain.cells.kinds.user.onboarding.ports import (
    AuthProfile,
    CommitPermit,
    HttpTransport,
    IdentityBegin,
    IdentityError,
    IdentityPublicState,
    IdentitySnapshot,
)
from mobe.core.domain.cells.kinds.user.onboarding.service import IdentityCredentialService
from tests.fixtures.network.fake_oidc import FakeOidcConfig, fake_oidc


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    return home


def _permit(
    home: Path, profile: AuthProfile, *, operation_id: str = "op-1"
) -> CommitPermit:
    return CommitPermit(
        operation_id=operation_id,
        nonce=f"nonce-{operation_id}",
        home=home,
        issuer=profile.issuer,
        client_id=profile.client_id,
        expected_identity=IdentitySnapshot(owner=None, mode=None, issuer=None),
        expires_at=int(time.time()) + 600,
        bootstrap=True,
    )


class _RecordingService(IdentityCredentialService):
    """Observe the public outputs without changing the service contract."""

    def __init__(self) -> None:
        super().__init__()
        self.outputs: list[dict[str, object]] = []

    def begin(
        self,
        *,
        profile: AuthProfile,
        home: Path,
        permit: CommitPermit | None,
        lock_fd: int | None = None,
        transport: HttpTransport | None = None,
    ) -> IdentityBegin:
        response = super().begin(
            profile=profile,
            home=home,
            permit=permit,
            lock_fd=lock_fd,
            transport=transport,
        )
        self.outputs.append({"op": "begin", "response": asdict(response)})
        return response

    def poll_public(self, operation_id: str) -> IdentityPublicState:
        response = super().poll_public(operation_id)
        self.outputs.append({"op": "poll-public", "response": asdict(response)})
        return response


def test_begin_poll_commit_exposes_only_public_identity_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    home = _home(tmp_path)
    with fake_oidc(FakeOidcConfig(pending_polls=1)) as server:
        profile = AuthProfile(issuer=server.issuer, client_id="fake-client-id")
        lock = IdentityTransactionLock.acquire(home)
        service = _RecordingService()
        try:
            begin = service.begin(
                profile=profile,
                home=home,
                permit=_permit(home, profile),
                lock_fd=None,
            )
            assert begin.operation_id == "op-1"
            assert begin.user_code == "FAKE-CODE"
            assert begin.verification_uri.startswith(server.base_url)

            assert service.poll_public("op-1").state == "pending"
            committed = service.poll_public("op-1")
            assert committed.state == "committed"
            assert committed.owner == "alicesmith"
            assert committed.issuer == server.issuer
            assert committed.error_code is None

            credential = json.loads(
                (home / "secrets" / "login.json").read_text(encoding="utf-8")
            )
            assert credential["refreshToken"] == server.config.refresh_token
            assert "accessToken" not in credential
            settings = json.loads(
                (home / "settings.json").read_text(encoding="utf-8")
            )
            assert settings["owner"] == "alicesmith"
            assert settings["identityMode"] == "oidc"
            assert settings["identityIssuer"] == server.issuer

            observed = json.dumps(service.outputs)
            for secret in (
                server.config.device_code,
                server.config.access_token,
                server.config.refresh_token,
                server.config.id_token,
            ):
                assert secret not in observed
            assert service.outputs[0]["op"] == "begin"
        finally:
            service.close()
            lock.close()


@pytest.mark.parametrize("response", [(429, None), (400, {"error": "slow_down"})])
def test_device_poll_throttling_increases_the_next_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: tuple[int, object],
) -> None:
    home = _home(tmp_path)
    with fake_oidc(FakeOidcConfig()) as server:
        profile = AuthProfile(issuer=server.issuer, client_id="fake-client-id")
        lock = IdentityTransactionLock.acquire(home)
        service = IdentityCredentialService()
        try:
            begin = service.begin(profile=profile, home=home, permit=_permit(home, profile))
            request_json = oidc.OidcClient.request_json
            next_response = iter((response, (400, {"error": "authorization_pending"})))

            def throttled_request(client, url, **kwargs):
                if kwargs.get("data", {}).get("grant_type") == oidc.DEVICE_GRANT_TYPE:
                    return next(next_response)
                return request_json(client, url, **kwargs)

            monkeypatch.setattr(oidc.OidcClient, "request_json", throttled_request)
            for _ in range(2):
                state = service.poll_public(begin.operation_id)
                assert state.state == "pending"
                assert state.retry_after_seconds == (5 if begin.interval is None else begin.interval) + 5
        finally:
            service.close()
            lock.close()


class _AccessTokenClient:
    def __init__(self, transport):
        self.transport = transport
        self.posts = []
        self.gets = []

    def fetch_endpoints(self, profile, *, timeout=None):
        return object()

    def request_json(self, url, *, data=None, headers=None, timeout=None):
        self.gets.append((url, headers))
        return 200, {"url": url}

    def post_refresh(self, url, data, timeout):
        raise AssertionError("the refresh itself is replaced in this test")

    def request_json_body(self, url, *, document, headers=None, timeout=None):
        self.posts.append((url, document, headers))
        return 200, {"echo": document}


def test_with_access_token_keeps_the_token_inside_the_action(monkeypatch, tmp_path: Path):
    client = _AccessTokenClient(None)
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
    )

    assert result == "binding-documents"
    assert client.posts[0][2]["Authorization"] == "Bearer access-secret"
    assert client.posts[0][1] == {"deviceUid": "d"}
    assert seen["refresh"][0] == tmp_path
    assert seen["refresh"][1]["issuer"] == "https://issuer.example"
    assert seen["refresh"][1]["client_id"] == "mobe"

    def foreign(post_json, get_json):
        return post_json("https://evil.example/challenge", {})

    with pytest.raises(IdentityError):
        service.with_access_token(
            tmp_path,
            issuer="https://issuer.example",
            client_id="mobe",
            transport=object(),
            action=foreign,
        )
