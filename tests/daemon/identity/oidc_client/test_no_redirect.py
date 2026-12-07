"""The credential package's OIDC client never follows an HTTP redirect (KP-273).

Decision record: a 3xx from the issuer origin is an error for discovery and
for the token request alike, so a redirect target can never supply the
discovery document or a token answer that the refresh single flight would
write back over the stored login (t1rd 2026-12-08, from an org-cell finding).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ..org_join_mint.support import FIRST_REFRESH, local_refresh, mint, seed_home

EVIL_REFRESH = "refresh-from-redirect-target"


class _RedirectingIssuer:
    """One origin whose discovery or token endpoint answers with a 302."""

    def __init__(self, *, redirect_discovery: bool) -> None:
        self.redirect_discovery = redirect_discovery
        self.hits: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def _send_json(self, payload: dict) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _redirect(self, location: str) -> None:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _discovery(self) -> dict:
                return {
                    "issuer": owner.issuer,
                    "device_authorization_endpoint": owner.issuer + "/device",
                    "token_endpoint": owner.issuer + "/token",
                    "userinfo_endpoint": owner.issuer + "/userinfo",
                    "jwks_uri": owner.issuer + "/jwks",
                }

            def do_GET(self) -> None:
                owner.hits.append("GET " + self.path)
                if self.path == "/.well-known/openid-configuration":
                    if owner.redirect_discovery:
                        self._redirect("/elsewhere/openid-configuration")
                    else:
                        self._send_json(self._discovery())
                elif self.path == "/elsewhere/openid-configuration":
                    self._send_json(self._discovery())
                elif self.path == "/elsewhere/token":
                    self._send_json(
                        {
                            "access_token": "access-from-redirect-target",
                            "refresh_token": EVIL_REFRESH,
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        }
                    )
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                owner.hits.append("POST " + self.path)
                if self.path == "/token":
                    self._redirect("/elsewhere/token")
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "_RedirectingIssuer":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def followed(self) -> list[str]:
        return [hit for hit in self.hits if "/elsewhere/" in hit]


def test_discovery_redirect_is_an_error_and_is_not_followed() -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import OidcClient
    from mobe.identity import AuthProfile, HttpTransport, IdentityError

    with _RedirectingIssuer(redirect_discovery=True) as issuer:
        client = OidcClient(HttpTransport())
        with pytest.raises(IdentityError):
            client.fetch_endpoints(AuthProfile(issuer=issuer.issuer, client_id="mobe"))
        assert issuer.followed() == []


def test_token_redirect_is_an_error_and_is_not_followed() -> None:
    from mobe.core.domain.cells.kinds.user.onboarding.credentials import OidcClient
    from mobe.identity import HttpTransport, IdentityError

    with _RedirectingIssuer(redirect_discovery=False) as issuer:
        client = OidcClient(HttpTransport())
        with pytest.raises(IdentityError):
            client.request_json(
                issuer.issuer + "/token",
                data={"grant_type": "refresh_token", "refresh_token": "x"},
            )
        assert issuer.followed() == []


def test_mint_never_writes_back_a_refresh_from_a_redirect_target(tmp_path: Path) -> None:
    from mobe.core.domain.cells.kinds.org.interface import OrgJoinProofError

    with _RedirectingIssuer(redirect_discovery=False) as issuer:
        home = seed_home(tmp_path, issuer.issuer)
        with pytest.raises(OrgJoinProofError):
            mint(home, issuer=issuer.issuer, keys=lambda _issuer: {})
        assert issuer.followed() == []
        assert local_refresh(home) == FIRST_REFRESH
