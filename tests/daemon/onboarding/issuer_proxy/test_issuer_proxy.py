"""Focused tests for per-home daemon proxy adoption across issuer HTTP transports."""

from __future__ import annotations

import http.client
import os
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any
import urllib.error
import urllib.request

import pytest

from mobe.core.app.configuration.daemon_proxy import DaemonProxy
from mobe.core.app.configuration.network_profile import issuer_transport
from mobe.core.app.daemon_wiring import (
    daemon_dependencies,
    org_request_mailbox_factory,
    org_request_verifier_factory,
)
from mobe.kernel import IdentityTransactionLock
from mobe.core.app.identity.jwks import JwksMailboxRequestVerifier, MailboxVerifierUnavailable
from mobe.core.domain.cells.kinds.user.onboarding.credentials.mailbox.client import (
    MailboxHttpClient,
)
from mobe.core.domain.cells.kinds.user.onboarding.credentials.oidc import OidcClient
from mobe.identity import (
    AuthProfile,
    CommitPermit,
    HttpTransport,
    IdentityCredentialService,
    IdentityError,
    IdentitySnapshot,
    MailboxHttpRequest,
    MailboxPrincipal,
)
from mobe.core.domain.cells.kinds.user.interface import MailboxUnavailable
from mobe.core.domain.cells.kinds.user.interface import MailboxNotLoggedIn

from .support import (
    LOOPBACK_V4,
    ORG_ID,
    OWNER,
    REMOTE_ISSUER,
    RecordingHttpProxy,
    SyntheticIssuerResponder,
    UID,
    make_private_home,
    patch_no_system_proxy_and_remote_dns,
    seed_bound_oidc_home,
    unused_loopback_port,
)


def _commit_permit(home: Path, operation_id: str, issuer: str) -> CommitPermit:
    return CommitPermit(
        operation_id=operation_id,
        nonce=f"nonce-{operation_id}",
        home=home,
        issuer=issuer,
        client_id="mobe",
        expected_identity=IdentitySnapshot(),
        expires_at=int(time.time()) + 300,
        bootstrap=True,
    )


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
        "MOBE_OWNER",
    ):
        monkeypatch.delenv(name, raising=False)


def test_issuer_transport_legacy_no_home_and_explicit_injected_transport_keep_working(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)
    responder = SyntheticIssuerResponder()
    with RecordingHttpProxy(responder, name="legacy") as proxy:
        env = {"ALL_PROXY": proxy.url}
        legacy = issuer_transport(env)
        assert legacy.proxy == proxy.url
        assert env == {"ALL_PROXY": proxy.url}
        endpoints = OidcClient(legacy).fetch_endpoints(
            AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
        )
        assert endpoints.token_endpoint == f"{REMOTE_ISSUER}/api/token"
        assert len(proxy.requests) == 1

        explicit = HttpTransport(proxy=proxy.url)
        OidcClient(explicit).fetch_endpoints(
            AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
        )
        assert len(proxy.requests) == 2

    ca_seen: list[str] = []
    contexts = []
    real_ssl_ctx = __import__("ssl").create_default_context

    def _spy_ssl_context(*, cafile: str | None = None, **kwargs: object) -> object:
        if cafile is not None:
            ca_seen.append(cafile)
        ctx = real_ssl_ctx(**kwargs)
        if cafile is not None:
            contexts.append(ctx)
        return ctx

    monkeypatch.setattr("ssl.create_default_context", _spy_ssl_context)
    ca_file = str(tmp_path / "ca.pem")
    policy = issuer_transport({}, home=make_private_home(tmp_path, "explicit-ca"))
    dynamic_with_ca = HttpTransport(
        ca_bundle=ca_file,
        proxy_handler_factory=policy.proxy_handler_factory,
    )
    opener = dynamic_with_ca.build_opener()
    secure_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(secure_handlers) == 1
    assert ca_seen == [ca_file]
    assert secure_handlers[0]._context is contexts[0]


def test_prelogin_save_re_evaluates_new_login_while_active_login_stays_on_original_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)
    home = make_private_home(tmp_path, "login-home")
    responder = SyntheticIssuerResponder()
    responder.token_poll_outcomes = [
        (400, {"error": "authorization_pending"}),
        (
            200,
            {
                "access_token": "synthetic-access-first",
                "refresh_token": "synthetic-refresh-first",
            },
        ),
    ]
    profile = AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
    settings = DaemonProxy.for_home(home, environ={})

    with (
        RecordingHttpProxy(responder, name="proxy-a") as proxy_a,
        RecordingHttpProxy(responder, name="proxy-b") as proxy_b,
    ):
        saved = settings.set(
            expected_revision=0, mode="custom", endpoint=proxy_a.url, no_proxy=[]
        )
        transport = issuer_transport({}, home=home)

        first = IdentityCredentialService()
        with IdentityTransactionLock.acquire(home, timeout=5.0):
            begin_first = first.begin(
                profile=profile,
                home=home,
                permit=_commit_permit(home, "op-1", REMOTE_ISSUER),
                transport=transport,
            )
            assert len(proxy_a.requests) == 2
            assert proxy_b.requests == []

            settings.set(
                expected_revision=saved["revision"],
                mode="custom",
                endpoint=proxy_b.url,
                no_proxy=[],
            )

            pending = first.poll_public(begin_first.operation_id)
            assert pending.state == "pending"
            committed = first.poll_public(begin_first.operation_id)
            assert committed.state == "committed", (
                committed.error_code,
                committed.error_message,
            )
            assert proxy_b.requests == []
            assert len(proxy_a.requests) == 5
        first.close()

        home_two = make_private_home(tmp_path, "login-home-2")
        settings_two = DaemonProxy.for_home(home_two, environ={})
        transport_two = issuer_transport({}, home=home_two)
        dead_port = unused_loopback_port()
        rev1 = settings_two.set(
            expected_revision=0,
            mode="custom",
            endpoint=f"http://{LOOPBACK_V4}:{dead_port}",
            no_proxy=[],
        )
        with pytest.raises(IdentityError) as failed_begin:
            OidcClient(transport_two).fetch_endpoints(profile)
        assert failed_begin.value.code == "ISSUER_UNREACHABLE"

        settings_two.set(
            expected_revision=rev1["revision"],
            mode="custom",
            endpoint=proxy_b.url,
            no_proxy=[],
        )
        second = IdentityCredentialService()
        with IdentityTransactionLock.acquire(home_two, timeout=5.0):
            begin_second = second.begin(
                profile=profile,
                home=home_two,
                permit=_commit_permit(home_two, "op-2", REMOTE_ISSUER),
                transport=transport_two,
            )
            done_second = second.poll_public(begin_second.operation_id)
            assert done_second.state == "committed"
        second.close()
        assert len(proxy_b.requests) == 4


def test_daemon_verifier_requires_an_explicit_home() -> None:
    with pytest.raises(TypeError, match="home"):
        org_request_verifier_factory()


def test_mailbox_and_jwks_re_evaluate_on_new_work_and_fail_closed_when_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)
    home = make_private_home(tmp_path, "mailbox-home")
    seed_bound_oidc_home(home, REMOTE_ISSUER)
    responder = SyntheticIssuerResponder()
    settings = DaemonProxy.for_home(home, environ={})

    with (
        RecordingHttpProxy(responder, name="proxy-a") as proxy_a,
        RecordingHttpProxy(responder, name="proxy-b") as proxy_b,
    ):
        rev1 = settings.set(
            expected_revision=0, mode="custom", endpoint=proxy_a.url, no_proxy=[]
        )
        transport = issuer_transport({}, home=home)
        mailbox_client = MailboxHttpClient(transport)
        verifier = org_request_verifier_factory(home=home)

        status, body, _hdrs = mailbox_client.send_json(
            issuer=REMOTE_ISSUER,
            request=MailboxHttpRequest(method="GET", path="/_fake/mailbox/ping"),
            auth_header=("Authorization", "Bearer synthetic-token"),
            timeout=5.0,
        )
        assert status == 200 and body["count"] == 1
        assert len(proxy_a.requests) == 1 and proxy_b.requests == []

        now_ms = 1765290000000
        req_id = "aaaaaaaaaaaaaaaaaaaaaa"
        mbox_id = "bbbbbbbbbbbbbbbbbbbbbb"
        nonce = "IiIiIiIiIiIiIiIiIiIiIg"
        dev_key = "ERERERERERERERERERERERERERERERERERERERERERE"
        claims = {
            "iss": REMOTE_ISSUER,
            "aud": "mobe-org-request-authority",
            "sub": UID,
            "preferred_username": OWNER,
            "requestId": req_id,
            "mailboxId": mbox_id,
            "devicePublicKey": dev_key,
            "nonce": nonce,
            "jti": "jti-1",
            "iat": now_ms // 1000 - 5,
            "exp": now_ms // 1000 + 60,
        }
        item_one = SimpleNamespace(
            request_id=req_id,
            mailbox_id=mbox_id,
            uid=UID,
            device_public_key=dev_key,
            nonce=nonce,
            expires_at_ms=now_ms + 60_000,
            request_jwt=responder.sign_proof(kid="kid-1", claims=claims),
        )
        verified_one = verifier.verify_request(
            item_one,
            expected_issuer=REMOTE_ISSUER,
            expected_mailbox_id=mbox_id,
            now_ms=now_ms,
        )
        assert verified_one.sub == UID
        assert len(proxy_a.requests) == 3 and proxy_b.requests == []

        rev2 = settings.set(
            expected_revision=rev1["revision"],
            mode="custom",
            endpoint=proxy_b.url,
            no_proxy=[],
        )
        status2, body2, _hdrs2 = mailbox_client.send_json(
            issuer=REMOTE_ISSUER,
            request=MailboxHttpRequest(method="GET", path="/_fake/mailbox/ping"),
            auth_header=("Authorization", "Bearer synthetic-token"),
            timeout=5.0,
        )
        assert status2 == 200 and body2["count"] == 2
        assert len(proxy_a.requests) == 3 and len(proxy_b.requests) == 1

        responder.active_kids = ["kid-1", "kid-2"]
        item_two = SimpleNamespace(
            request_id=req_id,
            mailbox_id=mbox_id,
            uid=UID,
            device_public_key=dev_key,
            nonce=nonce,
            expires_at_ms=now_ms + 60_000,
            request_jwt=responder.sign_proof(
                kid="kid-2", claims={**claims, "jti": "jti-2"}
            ),
        )
        verified_two = verifier.verify_request(
            item_two,
            expected_issuer=REMOTE_ISSUER,
            expected_mailbox_id=mbox_id,
            now_ms=now_ms,
        )
        assert verified_two.jti == "jti-2"
        assert len(proxy_a.requests) == 3 and len(proxy_b.requests) == 3

        (home / "daemon-proxy.json").write_text("{corrupt", encoding="utf-8")
        with pytest.raises(MailboxUnavailable) as mb_err:
            mailbox_client.send_json(
                issuer=REMOTE_ISSUER,
                request=MailboxHttpRequest(method="GET", path="/_fake/mailbox/ping"),
                auth_header=("Authorization", "Bearer synthetic-token"),
                timeout=5.0,
            )
        assert mb_err.value.detail == "network-unreachable"

        fresh_verifier = org_request_verifier_factory(home=home)
        with pytest.raises(MailboxVerifierUnavailable) as jwks_err:
            fresh_verifier.verify_request(
                item_one,
                expected_issuer=REMOTE_ISSUER,
                expected_mailbox_id=mbox_id,
                now_ms=now_ms,
            )
        assert str(jwks_err.value) == "issuer-unavailable"
        assert rev2["revision"] == 2


def test_redirects_refused_and_refresh_never_replayed_through_daemon_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)
    home = make_private_home(tmp_path, "redirect-home")
    seed_bound_oidc_home(home, REMOTE_ISSUER)
    responder = SyntheticIssuerResponder()
    responder.redirect_paths["/.well-known/openid-configuration"] = (
        f"{REMOTE_ISSUER}/redirect-landed"
    )
    responder.redirect_paths["/_fake/mailbox/ping"] = (
        f"{REMOTE_ISSUER}/redirect-landed"
    )
    settings = DaemonProxy.for_home(home, environ={})

    with RecordingHttpProxy(responder, name="redir-proxy") as proxy:
        settings.set(expected_revision=0, mode="custom", endpoint=proxy.url, no_proxy=[])
        transport = issuer_transport({}, home=home)

        with pytest.raises(IdentityError) as oidc_err:
            OidcClient(transport).fetch_endpoints(
                AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
            )
        assert oidc_err.value.code == "ISSUER_UNREACHABLE"

        with pytest.raises(MailboxUnavailable) as mb_err:
            MailboxHttpClient(transport).send_json(
                issuer=REMOTE_ISSUER,
                request=MailboxHttpRequest(method="GET", path="/_fake/mailbox/ping"),
                auth_header=("Authorization", "Bearer synthetic-token"),
                timeout=5.0,
            )
        assert mb_err.value.detail == "redirect-refused"

        verifier = JwksMailboxRequestVerifier(transport=transport)
        with pytest.raises(MailboxVerifierUnavailable):
            verifier._lookup_key(REMOTE_ISSUER, "kid-1")

        assert responder.redirect_target_hits == 0

    refresh_home = make_private_home(tmp_path, "refresh-home")
    seed_bound_oidc_home(refresh_home, REMOTE_ISSUER)
    refresh_responder = SyntheticIssuerResponder()
    refresh_settings = DaemonProxy.for_home(refresh_home, environ={})

    with (
        RecordingHttpProxy(
            refresh_responder, name="drop-token", drop_paths={"/api/token"}
        ) as drop_proxy,
        RecordingHttpProxy(refresh_responder, name="good-proxy") as good_proxy,
    ):
        rev1 = refresh_settings.set(
            expected_revision=0, mode="custom", endpoint=drop_proxy.url, no_proxy=[]
        )
        port = org_request_mailbox_factory(
            refresh_home,
            lambda: MailboxPrincipal(
                issuer=REMOTE_ISSUER, uid=UID, owner=OWNER, generation=1
            ),
        )
        with pytest.raises(MailboxNotLoggedIn) as dropped:
            port.create_mailbox(ORG_ID)
        assert dropped.value.detail == "relogin-required"
        assert len(drop_proxy.requests) == 2

        refresh_settings.set(
            expected_revision=rev1["revision"],
            mode="custom",
            endpoint=good_proxy.url,
            no_proxy=[],
        )
        with pytest.raises(MailboxNotLoggedIn) as second:
            port.create_mailbox(ORG_ID)
        assert second.value.detail == "relogin-required"
        assert good_proxy.requests == []


def test_serving_promoted_and_daemon_wiring_bind_selected_home_and_isolate_homes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)

    from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
    from mobe.core.app.application.onboarding.lifecycle import promoted

    class _App(_OnboardingAssemblyMixin):
        def __init__(self, home: Path) -> None:
            self.mobe_home = home
            self.state_dir = home / "state"
            self.epoch = "epoch-1"
            self.owner = OWNER
            self.user_id = UID
            self.user_issuer = REMOTE_ISSUER

        def _request_stop(self, *_args: object) -> None:
            return None

    home_a = make_private_home(tmp_path, "home-a")
    home_b = make_private_home(tmp_path, "home-b")
    seed_bound_oidc_home(home_a, REMOTE_ISSUER)
    seed_bound_oidc_home(home_b, REMOTE_ISSUER)
    responder = SyntheticIssuerResponder()

    with (
        RecordingHttpProxy(responder, name="proxy-a") as proxy_a,
        RecordingHttpProxy(responder, name="proxy-b") as proxy_b,
    ):
        DaemonProxy.for_home(home_a, environ={}).set(
            expected_revision=0, mode="custom", endpoint=proxy_a.url, no_proxy=[]
        )
        DaemonProxy.for_home(home_b, environ={}).set(
            expected_revision=0, mode="custom", endpoint=proxy_b.url, no_proxy=[]
        )

        app_a = _App(home_a)
        app_a._assemble_onboarding()
        OidcClient(app_a._onboarding_port._transport).fetch_endpoints(
            AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
        )
        assert len(proxy_a.requests) == 1 and proxy_b.requests == []

        captured: list[HttpTransport] = []

        class _StubGateway:
            def __init__(self, **kwargs: Any) -> None:
                captured.append(kwargs["transport"])

            def migrate_generation(self, *_args: Any, **_kwargs: Any) -> None:
                return None

        monkeypatch.setattr(promoted, "ServingOnboardingGateway", _StubGateway)
        runtime = SimpleNamespace(
            operation_service=None,
            home=home_b,
            state_dir=home_b / "state",
            claimed_operation_id="op-promoted",
            adopt_promoted_surface=lambda _s: None,
        )
        prom_app = SimpleNamespace(
            install_onboarding=lambda _p: None, _request_stop=lambda *_a: None
        )
        context = SimpleNamespace(
            surface=SimpleNamespace(
                home_binding=str(home_b),
                host_control_session_id="hc-1",
                view_session_id="v-1",
            ),
            owner=OWNER,
        )
        promoted.install_serving_port(
            runtime, prom_app, context=context, completed=lambda: None
        )
        OidcClient(captured[0]).fetch_endpoints(
            AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
        )
        assert len(proxy_b.requests) == 1 and len(proxy_a.requests) == 1

        admission = daemon_dependencies()["org_request_admission_factory"](app_a)
        admission.authority_ports.verifier._lookup_key(REMOTE_ISSUER, "kid-1")
        assert len(proxy_a.requests) == 3 and len(proxy_b.requests) == 1
        assert "HTTP_PROXY" not in os.environ


def test_off_ignores_ambient_proxy_and_unavailable_never_falls_back_to_direct(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_no_system_proxy_and_remote_dns(monkeypatch)
    _clear_proxy_env(monkeypatch)
    home = make_private_home(tmp_path, "off-home")
    responder = SyntheticIssuerResponder()
    direct_seen: list[str] = []

    def record(connection: http.client.HTTPConnection) -> None:
        direct_seen.append(connection.host)
        raise OSError("direct-probe-reached")

    monkeypatch.setattr(http.client.HTTPConnection, "connect", record)

    with RecordingHttpProxy(responder, name="ambient-proxy") as ambient_proxy:
        DaemonProxy.for_home(home, environ={}).set(
            expected_revision=0, mode="off", no_proxy=[]
        )
        off_transport = issuer_transport(
            {"HTTPS_PROXY": ambient_proxy.url, "ALL_PROXY": ambient_proxy.url},
            home=home,
        )
        opener = off_transport.build_opener()
        with pytest.raises(urllib.error.URLError) as direct_err:
            opener.open(f"{REMOTE_ISSUER}/.well-known/openid-configuration", timeout=2.0)
        assert direct_seen == ["issuer.example"]
        assert ambient_proxy.requests == []
        assert ambient_proxy.url not in str(direct_err.value)

        bad_home = make_private_home(tmp_path, "unavailable-home")
        bad_transport = issuer_transport(
            {"HTTPS_PROXY": "socks5://proxy.example:1080"}, home=bad_home
        )
        direct_seen.clear()
        with pytest.raises(IdentityError) as unavail_err:
            OidcClient(bad_transport).fetch_endpoints(
                AuthProfile(issuer=REMOTE_ISSUER, client_id="mobe")
            )
        assert unavail_err.value.code == "ISSUER_UNREACHABLE"
        assert "unavailable" in str(unavail_err.value).lower()
        assert direct_seen == []
        assert ambient_proxy.requests == []


def test_domain_transport_modules_stay_independent_of_core_app() -> None:
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[4] / "src" / "mobe" / "core" / "domain" / "cells" / "kinds" / "user" / "onboarding"
    for rel in ("ports.py", "credentials/oidc.py", "credentials/mailbox/client.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("mobe.core.app") for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("mobe.core.app")
