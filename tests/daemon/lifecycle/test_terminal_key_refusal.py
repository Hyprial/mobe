"""The refusal of a terminal start with a key names steps that really help.

Each case follows the text it was given: the start is refused again until every
step is done, and it is accepted after the last one.  A Magpie model is stood in
for by ``logical``, which is what ``agent.start`` passes for such a model.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application.actors.agent_start.preflight import check_member
from mobe.identity import AgentSecretStore, SecretSource
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors
from tests.daemon.lifecycle.test_unified_agent_start import app as app

REVOKE = "mobe agent secret revoke worker"
REMOVE = "mobe agent secret remove --agent worker --service vendor"
SIGN_IN = "mobe agent provider login pi --actor worker"
SPEC = HarnessLaunchSpec("pi", "worker", False, member="worker")


def _grant(app, grant_id: str, entry: str, environment: str) -> None:
    app._agent_registry.ensure_home("worker")
    app._agent_registry.grant_secret(
        "worker", grant_id=grant_id, source=SecretSource.AGENT_PRIVATE, entry_id=entry,
        field_name="KEY", environment_names=(environment,), revision=1,
    )


def _store(app) -> AgentSecretStore:
    store = AgentSecretStore(Path(app._agent_registry.ensure_home("worker").path))
    store.set(service="vendor", field="OPENAI_API_KEY", value="fixture-only", actor="worker", via="daemon", at_ms=1)
    return store


def _check(app, *, logical: bool = False) -> None:
    check_member(app, app.agents.get("worker"), SPEC, [], logical=logical)


def _refused(app, *, logical: bool = False) -> str:
    with pytest.raises(DaemonRequestError) as refusal:
        _check(app, logical=logical)
    assert refusal.value.code == ipc_errors.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    text = str(refusal.value)
    assert text.startswith("This Agent runs in a terminal, and mobe does not pass keys or tokens to a terminal.")
    assert "fixture-only" not in text
    return text


def test_a_model_key_gives_way_to_a_magpie_model_or_the_own_sign_in(app) -> None:
    app.agents.create("worker")
    _grant(app, "model", "deepseek", "DEEPSEEK_API_KEY")

    text = _refused(app)

    assert "Choose a Magpie model" in text and "service secret" not in text
    assert f"{REVOKE} model" in text and SIGN_IN in text
    _check(app, logical=True)
    app._agent_registry.revoke_secret_grant("worker", "model")
    _check(app)


def test_a_service_secret_has_to_go_before_a_magpie_model_helps(app) -> None:
    app.agents.create("worker")
    _grant(app, "forge", "forge", "FORGE_TOKEN")

    text = _refused(app)

    assert text.index(f"{REVOKE} forge") < text.index("choose a Magpie model")
    assert "A Magpie model does not replace this step." in text
    again = _refused(app, logical=True)
    assert f"{REVOKE} forge" in again and "Its Magpie model can stay." in again
    assert "choose a Magpie model" not in again and SIGN_IN not in again
    app._agent_registry.revoke_secret_grant("worker", "forge")
    _check(app)
    _check(app, logical=True)


def test_a_service_secret_and_keys_are_removed_in_the_order_of_the_text(app) -> None:
    app.agents.create("worker")
    _grant(app, "forge", "forge", "FORGE_TOKEN")
    _grant(app, "model", "deepseek", "DEEPSEEK_API_KEY")
    store = _store(app)

    text = _refused(app)

    steps = [f"{REVOKE} forge", "Then choose a Magpie model", f"{REVOKE} model", REMOVE, SIGN_IN]
    assert [text.count(step) for step in steps] == [1] * len(steps)
    assert sorted(steps, key=text.index) == steps
    app._agent_registry.revoke_secret_grant("worker", "forge")
    _check(app, logical=True)
    app._agent_registry.revoke_secret_grant("worker", "model")
    assert REMOVE in _refused(app)
    store.remove(service="vendor", field=None, actor="worker", via="cli", at_ms=2)
    _check(app)


def test_a_new_claude_agent_is_created_without_a_program_first(app) -> None:
    app.agents.create("custodian")
    AgentSecretStore(Path(app._agent_registry.ensure_home("custodian").path)).set(
        service="claude", field="CLAUDE_CODE_OAUTH_TOKEN", value="fixture-only", actor="custodian", via="daemon", at_ms=1,
    )
    app._agent_registry.set_default_claude_credential("custodian", "claude")
    spec = HarnessLaunchSpec("claude", "worker", False)

    with pytest.raises(DaemonRequestError) as refusal:
        check_member(app, None, spec, [])

    text = str(refusal.value)
    assert "'mobe agent create --name worker'" in text and "Magpie model" in text
    assert "mobe agent provider login claude --actor worker" in text
    created = app.agents.create("worker")
    assert app._agent_registry.secret_inventory(created.actor) == ()
    check_member(app, created, spec, [])
