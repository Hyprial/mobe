"""The real ``org.invite`` catalog entry carries ``short`` and ``shortLinkReason``.

Decisions recorded here instead of inline:

* Driven through ``METHOD_REGISTRY.invoke`` so the result is validated by the
  real result schema (``additionalProperties: false``); ``ipc_org_invite`` is
  replaced by a stub returning today's answer, so no org actor runs.
* An application without the attached short-link service still answers, with
  ``short`` null and ``SHORT_LINK_NOT_LOGGED_IN`` (B1: the long link never
  depends on the short one).
* The end-to-end case attaches ``InviteShortLinks`` over the real
  ``IdentityCredentialService`` with a loopback issuer and a loopback ``/j``.
* The schema lists both fields as required; the reason's non-null values are
  exactly the plan's §2.4 codes, collected from any ``enum``/``const`` under
  the property so the schema's exact spelling is not prescribed.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.daemon.identity.invite_short_link.support import (
    FIRST_REFRESH,
    JServer,
    MintingIssuer,
    seed_home,
)
from tests.daemon.identity.invite_short_link.support import LINK as J_LINK
from tests.daemon.identity.invite_short_link.support import SHORT as J_SHORT

from .support import (
    REASONS,
    SHORT_LINKS_ATTRIBUTE,
    UNREACHABLE_ENDPOINT,
    invite_result,
    invites,
    seed_settings,
)

PARAMS = {"org": "group-mobe-dev", "user": "user:bob@example"}


def _stub_ipc(monkeypatch: pytest.MonkeyPatch, link: str | None = None) -> list[Any]:
    import mobe.core.domain.cells.kinds.org.network.ipc as ipc

    calls: list[Any] = []

    def fake(app, params):
        calls.append(params)
        return invite_result() if link is None else invite_result(link)

    monkeypatch.setattr(ipc, "ipc_org_invite", fake)
    return calls


def _invoke(app: Any) -> dict[str, Any]:
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

    return METHOD_REGISTRY.invoke(app, "org.invite", dict(PARAMS))


def _schema() -> dict[str, Any]:
    from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY

    return METHOD_REGISTRY.get("org.invite").spec.result_schema


def _strings(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict) or hasattr(node, "items"):
        for key, value in node.items():
            if key == "enum":
                found.update(item for item in value if isinstance(item, str))
            elif key == "const" and isinstance(value, str):
                found.add(value)
            else:
                found |= _strings(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            found |= _strings(item)
    return found


def test_the_result_schema_requires_both_fields() -> None:
    schema = _schema()
    assert "short" in schema["properties"]
    assert "shortLinkReason" in schema["properties"]
    assert {"short", "shortLinkReason"} <= set(schema["required"])


def test_the_reason_schema_lists_exactly_the_fixed_codes() -> None:
    from jsonschema import Draft202012Validator

    reason = _schema()["properties"]["shortLinkReason"]
    assert _strings(reason) == set(REASONS)
    validator = Draft202012Validator(dict(reason))
    assert validator.is_valid(None)
    assert not validator.is_valid("SHORT_LINK_FAILED (RuntimeError)")


def test_an_app_without_the_short_link_service_answers_not_logged_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", UNREACHABLE_ENDPOINT)
    calls = _stub_ipc(monkeypatch)
    home = tmp_path / "home"
    seed_settings(home)
    app = SimpleNamespace(mobe_home=home)

    result = _invoke(app)

    assert len(calls) == 1
    assert result["short"] is None
    assert result["shortLinkReason"] == "SHORT_LINK_NOT_LOGGED_IN"
    for key, value in invite_result().items():
        assert result[key] == value


def test_an_attached_service_puts_the_short_link_into_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.identity import AuthProfile, HttpTransport, IdentityCredentialService

    monkeypatch.setenv("MOBE_SHORTLINK_ENDPOINT", UNREACHABLE_ENDPOINT)
    _stub_ipc(monkeypatch, link=J_LINK)
    with MintingIssuer() as issuer, JServer() as j:
        home = seed_home(tmp_path, issuer.issuer)
        seed_settings(home, issuer.issuer)
        service = invites().InviteShortLinks(
            identity_factory=IdentityCredentialService,
            profile_resolver=lambda _home: AuthProfile(issuer=issuer.issuer, client_id="mobe"),
            transport=HttpTransport(),
            endpoint=j.endpoint,
        )
        app = SimpleNamespace(mobe_home=home, **{SHORT_LINKS_ATTRIBUTE: service})

        result = _invoke(app)

        assert result["short"] == J_SHORT
        assert result["shortLinkReason"] is None
        assert result["link"] == J_LINK
        assert issuer.received == [FIRST_REFRESH]
        assert [body for _p, body, _h in j.posted()] == [J_LINK]
