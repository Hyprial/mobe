"""The C2 legacy agent.secret.* adapter on the real owner service (contract §8.1, §8.4)."""
from __future__ import annotations

from mobe.core.edge.adapters.provider.provider_key_management import legacy, storage

from ..conftest import NOW, SECRET

GRANT = {"actor": "worker", "grantId": "gui-first-run", "source": "user-provider", "entryId": "deepseek",
         "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"], "revision": 1}


def _write(world, value: str) -> dict:
    return world.service().login(provider="deepseek", kind="api-key", secret=value,
                                 legacy_ref={"entryId": "deepseek", "fieldName": "key"})


def test_grant_before_write_waits_then_write_completes_and_launch_injects(world):
    row = legacy.dispatch(world.app, "agent.secret.grant", dict(GRANT))
    assert row == {"ok": True, "grant": {
        "actor": world.agent.actor, "grantId": "gui-first-run", "source": "user-provider",
        "entryId": "deepseek", "fieldName": "key", "environmentNames": ["DEEPSEEK_API_KEY"], "revision": 1,
        "ownerActor": None, "ownerEntityToken": None}}
    _write(world, SECRET)
    ref = world.ref()
    slots, secrets = world.service().launch_secrets(ref, now_ms=NOW + 1)
    assert slots == frozenset({"gui-first-run"})
    assert [(s.value, s.environment_names) for s in secrets] == [(SECRET, ("DEEPSEEK_API_KEY",))]
    assert legacy.dispatch(world.app, "agent.secret.grant", dict(GRANT)) == row
    assert world.service().grants_for(ref)[0]["seq"] == 2


def test_revoke_of_a_held_slot_goes_to_the_owner_authority(world):
    _write(world, SECRET)
    legacy.dispatch(world.app, "agent.secret.grant", dict(GRANT))
    result = legacy.dispatch(world.app, "agent.secret.revoke", {"actor": "worker", "grantId": "gui-first-run"})
    assert result == {"ok": True, "revoked": True}
    record = world.read_json(storage.grant_path(world.ref().agent, "gui-first-run"))["payload"]
    assert record["state"] == "revoked"
    assert legacy.dispatch(world.app, "agent.secret.revoke",
                           {"actor": "worker", "grantId": "never-held"}) is legacy.NOT_HANDLED
