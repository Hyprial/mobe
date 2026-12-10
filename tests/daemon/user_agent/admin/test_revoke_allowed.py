"""Revoking a grant held by the user agent stays possible; granting stays refused.

A grant an older build wrote for the user agent must remain removable, as
with ``org.acl.revoke``: revocation only removes.  Each test seeds the grant
straight into its store (the public grant methods refuse the user agent) and
revokes it through the public method.
"""

from __future__ import annotations

from pathlib import Path


from mobe.core.app.application import DaemonRequestError
from mobe.core.domain.cells.user_agent import local_user_agent
from tests.support.user_cell.retained import install_retained_user_agent
from mobe.identity import (
    AgentCapabilityGrantCompleted,
    AgentSecretGrantCompleted,
    GrantAgentCapabilityCommand,
    GrantAgentSecretCommand,
    SecretSource,
)
from mobe.kernel import canonical_user_uri
from tests.identity.agents.registry.entity.support import (
    OWNER,
    _close_test_applications as _close_test_applications,
    application,
)

CODE = "USER_AGENT_IMMUTABLE"
_SCOPE = '["agent:visitor:elsewhere:helper"]'


def _ensured(tmp_path: Path):  # type: ignore[no-untyped-def]
    app = application(tmp_path)
    install_retained_user_agent(app)
    agent = local_user_agent(app.agents.list(), OWNER)
    assert agent is not None
    return app, agent


def _refused(app, method: str, params: dict[str, object]) -> str | None:  # type: ignore[no-untyped-def]
    try:
        app.handle(method, params, _trusted_message_origin="ipc")
    except DaemonRequestError as error:
        return error.code
    return None


def test_a_capability_grant_on_the_user_agent_can_be_revoked(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)
    app._agent_session_domains.call_agent(
        GrantAgentCapabilityCommand("seed:grant", agent.uri, "g-1", "send-to", _SCOPE,
                                    canonical_user_uri(OWNER), 1),
        AgentCapabilityGrantCompleted,
    )

    assert _refused(app, "agent.grant", {"actor": agent.uri, "grantId": "g-2",
                                         "capability": "send-to", "scope": _SCOPE,
                                         "revision": 1}) == CODE
    revoked = app.handle("agent.revoke", {"actor": agent.uri, "grantId": "g-1"},
                         _trusted_message_origin="ipc")

    assert revoked == {"ok": True, "revoked": True}
    grants = app.handle("agent.grants", {"actor": agent.uri})
    assert [row for row in grants["grants"] if row.get("revokedAtMs") is None] == []


def test_a_secret_grant_on_the_user_agent_can_be_revoked(tmp_path: Path) -> None:
    app, agent = _ensured(tmp_path)
    app._agent_session_domains.call_agent(
        GrantAgentSecretCommand("seed:secret", agent.uri, "g-1", SecretSource.USER_PROVIDER,
                                "e-1", "f", ("X_TOKEN",), 1, None, None),
        AgentSecretGrantCompleted,
    )

    assert _refused(app, "agent.secret.grant", {
        "actor": agent.uri, "grantId": "g-2", "source": "agent-private", "entryId": "e-1",
        "fieldName": "f", "environmentNames": ["Y_TOKEN"], "revision": 1,
    }) == CODE
    revoked = app.handle("agent.secret.revoke", {"actor": agent.uri, "grantId": "g-1"},
                         _trusted_message_origin="ipc")

    assert revoked == {"ok": True, "revoked": True}
    assert app.handle("agent.secret.list", {"actor": agent.uri})["grants"] == []
