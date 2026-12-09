"""``org.invite`` retires the hosted short link: long link only, zero network calls.

Decisions recorded here instead of inline (2026-12-09, PR #506):

* The hosted invite short-link service is offline.  ``org.invite`` returns the
  long-link result fields only (no ``short``, no ``shortLinkReason``) and its
  schema rejects those fields under ``additionalProperties: false``.
* Neither serving assembly nor promoted assembly attaches a short-link service,
  and invoking ``org.invite`` on an assembled serving application with a seeded
  login and ``MOBE_SHORTLINK_ENDPOINT`` set contacts neither the issuer nor the
  short-link endpoint.
* ``IdentityCredentialPort`` and ``IdentityCredentialService`` expose neither
  ``mint_invite_short_link`` nor ``refresh_access_token``, and ``src/`` defines
  neither function.
"""

from __future__ import annotations

import ast
import http.server
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from tests.daemon.identity.org_join_mint.support import MintingIssuer, seed_home

_INVITE_RESULT = {
    "org": "group-mobe-dev",
    "spaceId": "space-mobe-dev",
    "aclSpaceId": "space-mobe-dev-acl",
    "user": "user:bob@example",
    "link": "mobe://join#v2.example-payload",
    "deepLink": "mobe://join#v2.example-payload",
    "command": "mobe org join 'mobe://join#v2.example-payload'",
    "invite": "mobe-invite:v2:example-payload",
    "expiresAt": "2026-12-15T00:00:00+00:00",
    "member": {"spaceId": "space-mobe-dev", "user": "user:bob@example", "mode": "rw"},
    "aclMember": {"spaceId": "space-mobe-dev-acl", "user": "user:bob@example", "mode": "ro"},
}


class _AssemblyApp(_OnboardingAssemblyMixin):
    def __init__(self, home: Path) -> None:
        self.mobe_home = home
        self.state_dir = home / "state"
        self.epoch = "serving-epoch-1"
        self.stop_requests: list[str] = []

    def _request_stop(self, source: str, signal_number: int | None = None) -> None:
        self.stop_requests.append(source)


class _RecordingEndpoint:
    def __init__(self) -> None:
        self.hits: list[tuple[str, str]] = []
        owner = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                owner.hits.append(("POST", self.path))
                self.send_response(410)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/j"

    def __enter__(self) -> _RecordingEndpoint:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


def _seed_serving_home(tmp_path: Path, issuer: str) -> Path:
    home = seed_home(tmp_path, issuer)
    (home / "settings.json").write_text(
        json.dumps(
            {
                "identityIssuer": issuer,
                "identityMode": "oidc",
                "owner": "alice",
                "userId": "subject-1",
                "username": "alice",
            }
        ),
        encoding="utf-8",
    )
    return home


def test_org_invite_schema_excludes_short_link_fields() -> None:
    schema = METHOD_REGISTRY.get("org.invite").spec.result_schema
    assert "short" not in schema["properties"]
    assert "shortLinkReason" not in schema["properties"]
    assert "short" not in schema["required"]
    assert "shortLinkReason" not in schema["required"]
    validator = Draft202012Validator(dict(schema))
    assert validator.is_valid(_INVITE_RESULT)
    assert not validator.is_valid({**_INVITE_RESULT, "short": "https://s.example.invalid/1"})
    assert not validator.is_valid(
        {**_INVITE_RESULT, "shortLinkReason": "SHORT_LINK_NOT_LOGGED_IN"}
    )


def test_org_invite_answers_long_link_only_and_makes_no_short_link_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mobe.core.domain.cells.kinds.org.network.ipc as org_ipc

    calls: list[dict[str, Any]] = []

    def stub_ipc(_app: Any, params: dict[str, Any]) -> dict[str, Any]:
        calls.append(dict(params))
        return dict(_INVITE_RESULT)

    monkeypatch.setattr(org_ipc, "ipc_org_invite", stub_ipc)
    with MintingIssuer() as issuer, _RecordingEndpoint() as endpoint:
        monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", endpoint.url)
        home = _seed_serving_home(tmp_path, issuer.issuer)
        app = _AssemblyApp(home)
        app._assemble_onboarding()

        result = METHOD_REGISTRY.invoke(
            app, "org.invite", {"org": "group-mobe-dev", "user": "user:bob@example"}
        )

        assert not hasattr(app, "_invite_short_links")
        assert calls == [{"org": "group-mobe-dev", "user": "user:bob@example"}]
        assert result == _INVITE_RESULT
        assert "short" not in result
        assert "shortLinkReason" not in result
        assert endpoint.hits == []
        assert issuer.received == []


def test_identity_port_and_src_expose_no_short_link_or_refresh_wrapper() -> None:
    import mobe.core.app.login.flow as flow
    from mobe.identity import IdentityCredentialPort, IdentityCredentialService

    assert not hasattr(IdentityCredentialPort, "mint_invite_short_link")
    assert not hasattr(IdentityCredentialService, "mint_invite_short_link")
    assert not hasattr(IdentityCredentialPort, "refresh_access_token")
    assert not hasattr(IdentityCredentialService, "refresh_access_token")
    for name in ("refresh_access_token", "_require_issuer", "REFRESH_LOCK_TIMEOUT_SECONDS"):
        assert not hasattr(flow, name), name

    root = Path(__file__).resolve().parents[3] / "src"
    forbidden = {"refresh_access_token", "mint_invite_short_link"}
    defined = [
        f"{path.relative_to(root)}:{node.lineno}:{node.name}"
        for path in sorted(root.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in forbidden
    ]
    assert defined == []
