"""Recheck the shown impact under the mutation lock and confirm the same target once."""

from mobe.core.runtime.ports import ModelProviderError

from ..accounts import MagpieAccounts, _chat_choices, _decision_choices, _selection_rows
from .preview import _target, snapshot


def _available(state, visible, members):
    dropped = []
    providers = _selection_rows(state, dropped)
    chat = {row["id"] for row in _chat_choices(state, providers, visible, dropped)}
    decisions = set()
    if any(member[2] == "jev" for member in members):
        decisions = {row["id"] for row in _decision_choices(state, providers)}
    if dropped:
        return None
    return {member for member in members if member[2] in ("pi", "claude", "codex", "jev")
            and member[3] in (decisions if member[2] == "jev" else chat)}


def _after(session, members, before):
    try:
        state = session.request("providers")
        current = _available(state, session.gateway.catalog(), members)
    except ModelProviderError:
        return {"impactAfter": "unknown"}
    if before is None or current is None:
        return {"impactAfter": "unknown"}
    return {"unavailable": [
        {"agentId": agent, "member": member, "model": model, "main": main}
        for agent, member, harness, model, main in sorted(before - current)
    ]}


def apply(
    accounts: MagpieAccounts, read_members, method, *, provider, impactVersion, scope=None,
    enabled=None, keyId=None, accountId=None,
):
    if method == "logout":
        target = _target(provider, "key" if keyId is not None else "account", "logout", keyId, accountId)
    elif method == "setEnabled" and enabled is False:
        target = _target(provider, scope, "disable", keyId, accountId)
    else:
        raise ModelProviderError("invalid_target")
    with accounts._policy.guard():
        accounts._policy.require_readable()
        session = accounts._management.existing_session()
        state = session.request("providers")
        members = sorted(read_members())
        try:
            current = snapshot(accounts, target, members, state, session.visible_models)
        except ModelProviderError as error:
            if error.reason == "target_not_found":
                raise ModelProviderError("preview_stale") from None
            raise
        if current["impactVersion"] != impactVersion:
            raise ModelProviderError("preview_stale")
        if current.get("refusal"):
            reason = "managed_provider" if current["refusal"] == "managed-account" else "change_unsupported"
            raise ModelProviderError(reason)
        accounts._require_ordinary(provider)
        before = _available(state, session.visible_models, members)
        if method == "logout":
            result = accounts._remove(session, state, provider, keyId, accountId)
        else:
            result = accounts._switch(session, state, provider, scope, False, keyId)
        if current["change"] == "none":
            return {**result, "unavailable": []}
        return {**result, **_after(session, members, before)}
