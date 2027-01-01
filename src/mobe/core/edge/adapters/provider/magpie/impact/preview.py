"""Preview an account change from a single, already authorized gateway snapshot.

Use only the model directory's provider association, never a model ID prefix.
No request to a model, account mutation or administration key provisioning.
"""

import hashlib
import json

from mobe.core.runtime.ports import ModelProviderError

from ..accounts import (
    _chat_choices,
    _decision_choices,
    _directory_provider,
    _edit_target,
    _is_reserved,
    _selection_rows,
    _valid_id,
    _valid_text,
)


def _target(provider, scope, action, key_id, account_id):
    if not _valid_id(provider) or (action, scope) not in {
        ("disable", "provider"), ("disable", "key"), ("logout", "key"), ("logout", "account"),
    }:
        raise ModelProviderError("invalid_target")
    target = {"provider": provider, "scope": scope, "action": action}
    for kind, name, value in (("key", "keyId", key_id), ("account", "accountId", account_id)):
        if scope == kind:
            if not _valid_text(value):
                raise ModelProviderError("invalid_target")
            target[name] = value
        elif value is not None:
            raise ModelProviderError("invalid_target")
    return target


def _switch(target, entry, raw):
    scope = target["scope"]
    if scope == "provider":
        return entry["enabled"], "unknown", "off" in raw
    field = scope + "Id"
    items = entry[scope + "s"]
    selected = next((row for row in items if row[field] == target[field]), None)
    if selected is None:
        raise ModelProviderError("target_not_found")
    rows = raw["keyList"] if scope == "key" else raw["account"]["logins"]
    known = all(type(row.get("on")) is bool for row in rows)
    last = selected["enabled"] and sum(item["enabled"] for item in items) == 1
    supported = scope != "key" or any(
        row["id"] == target["keyId"] and type(row.get("on")) is bool for row in rows
    )
    return selected["enabled"], ("yes" if last else "no") if known else "unknown", supported


def _classify(target, members, state, visible, raw, accounts):
    provider = target["provider"]
    dropped = []
    available = _selection_rows(state, dropped)
    chat = {row["id"]: row for row in _chat_choices(state, available, visible, dropped)}
    decisions = {}
    if any(member[2] == "jev" for member in members):
        decisions = {row["id"]: row for row in _decision_choices(state, available)}
    affected, possible = [], []
    complete = not dropped
    for agent_id, member, harness, model, main in members:
        item = {"agentId": agent_id, "member": member, "model": model, "main": main}
        choice = (decisions if harness == "jev" else chat).get(model)
        if harness not in ("pi", "claude", "codex", "jev") or not choice:
            reason = "unknown"
            complete = False
        elif choice["kind"] == "group":
            reason = "routing"
            complete = False
        elif choice["provider"] == provider:
            if target["scope"] == "provider":
                affected.append(item)
                continue
            reason = "credential-changed"
        elif target["scope"] == "account" and accounts.get(provider) == accounts.get(choice["provider"]):
            reason = "shared-login"
        else:
            source = raw[choice["provider"]]
            fallback = _directory_provider(choice["provider"], source).get("fallback")
            if fallback is None and source.get("fallback") is not None:
                reason = "unknown"
                complete = False
            elif fallback:
                routes = [chat.get(ref) for ref in fallback]
                unresolved = any(not row or row.get("kind") == "group" for row in routes)
                if not unresolved and not any(row["provider"] == provider for row in routes):
                    continue
                reason = "routing"
                complete = complete and not unresolved
            else:
                continue
        possible.append({**item, "reason": reason})
    return affected, possible, complete


def preview(accounts, read_members, *, provider, action, scope, keyId=None, accountId=None):
    target = _target(provider, scope, action, keyId, accountId)
    accounts._policy.require_readable()
    session = accounts._management.existing_session()
    state = session.request("providers")
    return snapshot(accounts, target, sorted(read_members()), state, session.visible_models)


def _managed(accounts, raw, provider):
    return accounts._policy.protected(provider) or _is_reserved(raw.get(provider, {}).get("name"))


def snapshot(accounts, target, members, state, visible):
    provider = target["provider"]
    action = target["action"]
    entries, logins, raw = accounts._project_rows(state)
    if provider not in entries:
        raise ModelProviderError("target_not_found")
    enabled, last, supported = _switch(target, entries[provider], raw[provider])
    change = "none" if action == "disable" and supported and not enabled else "write"
    result = {**target, "change": change, "lastEnabled": last}
    managed = _managed(accounts, raw, provider)
    if managed or (target["scope"] == "account" and _managed(accounts, raw, logins[provider])):
        result["refusal"] = "managed-account"
    elif action == "disable" and not supported:
        result["refusal"] = "change-unsupported"
    affected, possible, complete = [], [], True
    if change == "write":
        affected, possible, complete = _classify(
            target, members, state, visible, raw, logins,
        )
    result.update(affected=affected, possible=possible, complete=complete)
    directory = _directory_provider(provider, raw[provider]) if managed else _edit_target(entries[provider], raw[provider])
    binding = [result, entries[provider], logins.get(provider), directory]
    encoded = json.dumps(binding, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {**result, "impactVersion": hashlib.sha256(encoded).hexdigest()}
