"""Owner-key grants, rotation, launch, and revocation through the real service."""
from __future__ import annotations


from mobe.kernel import ipc_errors

from ..conftest import NOW, OTHER_SECRET, SECRET


def test_owner_key_lifecycle(world):
    login = world.service().login(provider="anthropic", kind="api-key", secret=SECRET, label="work", environment_names=["ANTHROPIC_API_KEY"])
    key_id = login["key"]["keyId"]
    assert login["key"]["state"] == "active" and login["key"]["label"] == "work"
    listed = world.service().list_keys(provider="anthropic")
    assert [row["keyId"] for row in listed["keys"]] == [key_id] and listed["invalid"] == []
    allowed = world.service().allow(agent=world.ref(), provider="anthropic")
    assert allowed["changed"] is True and allowed["grant"]["keyId"] == key_id
    status = world.service().status(agent=world.ref())
    assert [(row["grantId"], row["state"], row["unsealable"]) for row in status["grants"]] == \
        [("anthropic", "ok", True)]
    rotated = world.service().rotate(key_id=key_id, replace_secret=OTHER_SECRET)
    assert rotated["reissuedGrants"] == 1 and rotated["key"]["dekVersion"] == 2
    _, secrets = world.service().launch_secrets(world.ref(), now_ms=NOW + 1)
    assert [secret.value for secret in secrets] == [OTHER_SECRET]
    revoked = world.service().revoke(agent=world.ref(), grant_id="anthropic")
    assert revoked["changed"] is True and revoked["restart"] == {"state": "not-supported"}
    logout = world.service().logout(key_id=key_id)
    assert logout == {"keyId": key_id, "state": "deleted", "revokedGrants": [], "alreadyDeleted": False}
    deleted = world.service().list_keys(include_deleted=True)
    assert deleted["keys"][0]["grants"][0]["state"] == "revoked"


def test_logout_lists_revoked_grants(world):
    key_id = world.service().login(provider="anthropic", kind="api-key", secret=SECRET)["key"]["keyId"]
    world.service().allow(agent=world.ref(), provider="anthropic", key_id=key_id)
    logout = world.service().logout(key_id=key_id)
    assert logout["revokedGrants"] == [{"agent": world.ref().agent, "agentId": world.agent.agent_id,
                                        "grantId": "anthropic", "provider": "anthropic"}]


def test_status_of_missing_and_awaiting_slots_matches_the_schema(world):
    world.service().put_awaiting(agent=world.ref(), grant_id="legacy-slot", provider="deepseek",
                                 environment_names=["DEEPSEEK_API_KEY"],
                                 legacy_ref={"entryId": "deepseek", "fieldName": "key", "revision": 1})
    status = world.service().status(agent=world.ref())
    assert [(row["state"], row["code"]) for row in status["grants"]] == \
        [("awaiting-key", ipc_errors.PROVIDER_KEY_NOT_FOUND)]
    missing = world.service().status(agent=world.ref(), provider="openai")
    assert missing["grants"][0]["state"] == "missing"
