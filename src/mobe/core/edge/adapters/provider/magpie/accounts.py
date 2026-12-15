"""Operator account operations against the local management API.

A sign-in status read may park for ``wait_seconds`` (C1 A, 2026-12-08): the
daemon re-reads the flow every ``_WAIT_SLICE_SECONDS`` and answers at a terminal
state, when ``verificationUrl`` or ``userCode`` differs from the first read of
this wait, or when the wait runs out.  A cancelled request (the IPC client went
away) ends the wait after the current slice; the client never polls.  The wait
reads ``cancelled`` instead of subscribing to it: the network-reachability gate
resolves calls by name and takes any ``subscribe`` call for a transport one.
"""

import re
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import current_request_cancellation

from .admin import MagpieManagement

if TYPE_CHECKING:
    from .grants import MagpieMutationPolicy


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_ICON_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_HOST = re.compile(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?")
_PROTOCOLS = frozenset({"chat", "responses", "anthropic", "gemini", "decide"})
_CATEGORIES = frozenset({"vendor", "relay", "local", "remote", "partner"})
_FLOW_ID = _IDENTIFIER
_GRANT_PREFIX = "mobe-grant-"
_SUPPORTED_SWITCH_VERSIONS = frozenset({"0.1.6098"})
_TERMINAL = frozenset({"done", "failed", "canceled"})
_WAIT_SLICE_SECONDS = 1.0


def _valid_id(value) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _valid_text(value) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 512
        and value.isprintable()
        and bool(value.strip())
    )


def _supports_switches(version) -> bool:
    return isinstance(version, str) and version in _SUPPORTED_SWITCH_VERSIONS


def _target_result(provider: str, scope: str, enabled: bool, key_id: str | None) -> dict:
    if scope == "key":
        return {
            "provider": provider,
            "scope": "key",
            "keyId": key_id,
            "enabled": enabled,
        }
    return {"provider": provider, "scope": "provider", "enabled": enabled}


def _find_target_enabled(
    providers: dict,
    raw_rows: dict,
    provider: str,
    scope: str,
    key_id: str | None,
) -> bool | None:
    entry = providers.get(provider)
    if entry is None:
        return None
    if _is_reserved(raw_rows[provider].get("name")):
        raise ModelProviderError("managed_provider")
    if scope == "provider":
        return entry["enabled"]
    for item in entry["keys"]:
        if item["keyId"] == key_id:
            return item["enabled"]
    return None


def _is_reserved(value) -> bool:
    return isinstance(value, str) and value.lower().startswith(_GRANT_PREFIX)


def _text(row: dict, field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ModelProviderError("gateway_response")
    return value


def _rows(row, field, *, nullable=False):
    rows = row.get(field)
    if nullable and rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(obj, dict) for obj in rows):
        raise ModelProviderError("gateway_response")
    return rows


def _flag(row, name):
    if type(row.get(name)) is not bool:
        raise ModelProviderError("gateway_response")
    return row[name]


def _members(rows, source_id, output_id):
    members = [
        {output_id: _text(row, source_id), "enabled": _flag(row, "on")} for row in rows
    ]
    if len({row[output_id] for row in members}) != len(members):
        raise ModelProviderError("gateway_response")
    return members


def _display(value, default):
    if not _valid_text(value) or "://" in value or value.startswith(("sk-", "Bearer ")):
        return default
    return value


def _model_ref(value):
    return (
        _valid_text(value)
        and not any(c.isspace() or c in "?#@\\" for c in value)
        and "://" not in value
    )


def _limits(source):
    return {
        key: value
        for key in ("context", "output")
        if type(value := source.get(key)) is int and 0 < value <= 2**53 - 1
    }


def _directory_models(rows, *, groups=False):
    if not isinstance(rows, list):
        return None
    models = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        ident = row.get("id")
        if not _model_ref(ident) or ident in seen:
            return None
        seen.add(ident)
        item = {"id": ident, "name": _display(row.get("name"), ident), **_limits(row)}
        if groups:
            if not ident.startswith(("group/", "auto/")) or not ident.partition("/")[2]:
                return None
        else:
            if type(row.get("on")) is not bool:
                return None
            item["on"] = row["on"]
            for flag in ("images", "noAPI"):
                if type(row.get(flag)) is bool:
                    item[flag] = row[flag]
            levels = row.get("efforts")
            if isinstance(levels, list) and all(_valid_id(level) for level in levels):
                item["efforts"] = levels
        models.append(item)
    return models


def _directory_provider(ident, row):
    display = {
        "provider": ident,
        "name": _display(row.get("name"), ident),
        "subscription": row.get("account") is not None,
    }
    host = row.get("host")
    if _valid_text(host) and _HOST.fullmatch(host):
        display["host"] = host
    for field in ("ready", "unlisted", "listOff"):
        if type(row.get(field)) is bool:
            display[field] = row[field]
    key = row.get("key")
    if isinstance(key, dict):
        for field, output in (("optional", "keyOptional"), ("set", "hasKey")):
            if type(key.get(field)) is bool:
                display[output] = key[field]
    speaks = row.get("speaks")
    if isinstance(speaks, list):
        display["protocols"] = [s for s in speaks if isinstance(s, str) and s in _PROTOCOLS]
    if row.get("noModels") is True:
        display["mode"] = "usage"
    elif row.get("bestInFamily") is True:
        display["mode"] = "best"
    elif row.get("freeOnly") is True:
        display["mode"] = "free"
    elif isinstance(row.get("chosen"), list):
        display["mode"] = "selected" if row["chosen"] else "all"
    models = _directory_models(row.get("models"))
    if models is not None:
        display["models"] = models
    fallback = row.get("fallback")
    if isinstance(fallback, list) and all(
        _model_ref(ref) and _valid_id(ref.partition("/")[0]) and ref.partition("/")[2]
        for ref in fallback
    ):
        display["fallback"] = fallback
    return display


def _directory_preset(ident, row):
    preset = {"provider": ident, "name": _display(row.get("short"), _display(row.get("name"), ident))}
    category = row.get("kind")
    if isinstance(category, str) and category in _CATEGORIES:
        preset["category"] = category
    icon = row.get("icon")
    if isinstance(icon, str) and icon != "generic" and _ICON_NAME.fullmatch(icon):
        preset["icon"] = icon
    if type(row.get("added")) is bool:
        preset["added"] = row["added"]
    return preset


def _member_choice(entry, ident, model, *, full_id=None):
    choice = {
        "kind": "model",
        "id": full_id or f"{ident}/{model['id']}",
        "provider": ident,
        "label": _display(entry.get("name"), ident),
        "name": _display(model.get("name"), model["id"]),
        **_limits(model),
    }
    icon = entry.get("icon")
    if isinstance(icon, str) and icon != "generic" and _ICON_NAME.fullmatch(icon):
        choice["icon"] = icon
    return choice


def _selection_rows(state):
    if not isinstance(state, dict) or state.get("fileError"):
        raise ModelProviderError("gateway_response")
    available = {}
    seen = set()
    for row in _rows(state, "providers"):
        ident = row.get("id")
        if not _valid_id(ident) or ident in seen:
            raise ModelProviderError("gateway_response")
        seen.add(ident)
        if not _flag(row, "off") and _flag(row, "ready"):
            available[ident] = row
    return available


def _decision_choices(state, available):
    options = {}
    for model in _rows(state, "deciders"):
        ident = _text(model, "provider")
        model_id = _text(model, "id")
        if ident in available and model_id.startswith(ident + "/") and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", model_id
        ):
            options[model_id] = _member_choice(available[ident], ident, model, full_id=model_id)
    return list(options.values())


def _chat_choices(state, available, visible):
    candidates = {}
    metadata = state.get("gateway")
    if isinstance(metadata, dict) and "groups" in metadata:
        groups = _directory_models(metadata["groups"], groups=True)
        if groups is None:
            raise ModelProviderError("gateway_response")
        for group in groups:
            candidates[group["id"]] = {"kind": "group", **group}
    for ident, row in available.items():
        if row.get("unlisted") or row.get("noModels") or row.get("switchOnly"):
            continue
        models = _directory_models(row.get("models"))
        if models is None:
            raise ModelProviderError("gateway_response")
        for model in models:
            if not model["on"] or model.get("noAPI"):
                continue
            choice = _member_choice(row, ident, model)
            if choice["id"] in candidates:
                raise ModelProviderError("gateway_response")
            candidates[choice["id"]] = choice
    return [candidates[ident] for ident in dict.fromkeys(visible) if ident in candidates]


def _operation_path(operation_id):
    if not _FLOW_ID.fullmatch(operation_id):
        raise ModelProviderError("invalid_operation")
    return "signin/" + operation_id


def _flow(row, expected=None):
    operation = _text(row, "id")
    state = _text(row, "state")
    if (
        not _FLOW_ID.fullmatch(operation)
        or expected is not None
        and operation != expected
        or state not in ("installing", "waiting", "done", "failed", "canceled")
    ):
        raise ModelProviderError("gateway_response")
    result = {"operationId": operation, "state": state}
    if state == "waiting" and row.get("url"):
        url = _text(row, "url")
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme == "https"
                and parts.hostname
                and parts.username is None
                and not parts.fragment
            )
            forbidden = {
                "access_token",
                "refresh_token",
                "id_token",
                "client_secret",
                "code",
            }
            valid = valid and not any(
                name.lower() in forbidden for name, _ in parse_qsl(parts.query)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ModelProviderError("gateway_response")
        result["verificationUrl"] = url
    if state == "waiting" and row.get("code"):
        result["userCode"] = _text(row, "code")
    return result


class MagpieAccounts:
    def __init__(
        self,
        management: MagpieManagement,
        *,
        policy: "MagpieMutationPolicy",
    ):
        if policy is None:
            raise TypeError("policy is required")
        self._management = management
        self._policy = policy

    def _require_ordinary(self, provider) -> None:
        if self._policy.protected(provider):
            raise ModelProviderError("managed_provider")

    def _catalog(self, provider=None):
        return self._project(self._management.request("providers"), provider)

    @staticmethod
    def _project_rows(state, provider=None):
        if not isinstance(state, dict) or state.get("fileError"):
            raise ModelProviderError("gateway_response")
        providers = {}
        agents = {}
        raw_rows = {}
        for row in _rows(state, "providers"):
            name = _text(row, "id")
            if not _valid_id(name):
                raise ModelProviderError("gateway_response")
            if provider is not None and name != provider:
                continue
            if name in providers:
                raise ModelProviderError("gateway_response")
            account = row.get("account")
            accounts = []
            if account is not None:
                if not isinstance(account, dict):
                    raise ModelProviderError("gateway_response")
                agents[name] = _text(account, "agent")
                accounts = _members(
                    _rows(account, "logins", nullable=True), "user", "accountId"
                )
            raw_rows[name] = row
            providers[name] = {
                "provider": name,
                "enabled": not _flag(row, "off"),
                "keys": _members(_rows(row, "keyList", nullable=True), "id", "keyId"),
                "accounts": accounts,
            }
            icon = row.get("icon")
            if isinstance(icon, str) and icon != "generic" and _ICON_NAME.fullmatch(icon):
                providers[name]["icon"] = icon
        return providers, agents, raw_rows

    @classmethod
    def _project(cls, state, provider):
        providers, agents, _ = cls._project_rows(state, provider)
        return providers, agents

    def model_choices(self, harness):
        if harness not in ("pi", "claude", "codex", "jev"):
            raise ModelProviderError("invalid_target")
        session = self._management.open_session()
        state = session.request("providers")
        available = _selection_rows(state)
        if harness == "jev":
            return {"models": _decision_choices(state, available)}
        return {"models": _chat_choices(state, available, session.visible_models)}

    def catalog(self, *, include_directory=False):
        with self._policy.guard():
            self._policy.require_readable()
            session = self._management.open_session()
            state = session.request("providers")
            switch_supported = _supports_switches(session.version)
            providers, agents, raw_rows = self._project_rows(state)
            presets = _rows(state, "presets", nullable=True)
            ambiguous = {
                name
                for name, row in raw_rows.items()
                if _is_reserved(row.get("name"))
            }
            choices = []
            display_presets = []
            seen = set()
            for row in presets:
                ident = _text(row, "id")
                if (
                    not _valid_id(ident)
                    or ident in ambiguous
                    or self._policy.protected(ident)
                ):
                    continue
                key = (ident, "api-key")
                if key in seen:
                    continue
                seen.add(key)
                choices.append({"provider": ident, "label": ident, "kind": "api-key"})
                if include_directory:
                    display_presets.append(_directory_preset(ident, row))
            capabilities = []
            for name, entry in providers.items():
                managed = name in ambiguous or self._policy.protected(name)
                can_switch = switch_supported and not managed
                agent = agents.get(name)
                agent_usable = (
                    not managed
                    and agent is not None
                    and _valid_id(agent)
                    and agent not in ambiguous
                    and not self._policy.protected(agent)
                )
                if agent_usable:
                    key = (agent, "subscription")
                    if key not in seen:
                        seen.add(key)
                        choices.append(
                            {"provider": agent, "label": agent, "kind": "subscription"}
                        )
                capabilities.append(
                    {
                        "provider": name,
                        "canImportKey": not managed,
                        "canAddAccount": agent_usable,
                        "canSetEnabled": can_switch,
                        "keys": [
                            {
                                "keyId": item["keyId"],
                                "canRemove": not managed,
                                "canSetEnabled": can_switch and _valid_text(item["keyId"]),
                            }
                            for item in entry["keys"]
                        ],
                        "accounts": [
                            {
                                "accountId": item["accountId"],
                                "canRemove": agent_usable,
                                "canSetEnabled": False,
                            }
                            for item in entry["accounts"]
                        ],
                    }
                )
            result = {"choices": choices, "capabilities": capabilities}
            if include_directory:
                directory = {
                    "providers": [_directory_provider(name, row) for name, row in raw_rows.items()],
                    "presets": display_presets,
                }
                gateway_data = state.get("gateway")
                if isinstance(gateway_data, dict) and "groups" in gateway_data:
                    groups = _directory_models(gateway_data["groups"], groups=True)
                    if groups is not None:
                        directory["groups"] = groups
                result["directory"] = directory
            return result

    def set_enabled(self, provider, *, scope, enabled, keyId=None):
        if not _valid_id(provider) or type(enabled) is not bool:
            raise ModelProviderError("invalid_target")
        if scope == "provider":
            if keyId is not None:
                raise ModelProviderError("invalid_target")
        elif scope == "key":
            if not _valid_text(keyId):
                raise ModelProviderError("invalid_target")
        else:
            raise ModelProviderError("invalid_target")
        with self._policy.guard():
            self._require_ordinary(provider)
            session = self._management.open_session()
            if not _supports_switches(session.version):
                raise ModelProviderError("switch_unavailable")
            before_providers, _, before_raw = self._project_rows(
                session.request("providers")
            )
            current = _find_target_enabled(
                before_providers, before_raw, provider, scope, keyId
            )
            if current is None:
                raise ModelProviderError("target_not_found")
            if current is enabled:
                return _target_result(provider, scope, current, keyId)
            if scope == "provider":
                path = "provider/on" if enabled else "provider/off"
                body = {"id": provider}
            else:
                path = "keys/on" if enabled else "keys/off"
                body = (
                    {"id": provider, "ref": keyId}
                    if enabled
                    else {"id": provider, "ref": keyId, "hours": 0}
                )
            try:
                reply = session.request(path, body)
            except ModelProviderError as error:
                if error.reason == "gateway_response":
                    raise ModelProviderError("outcome_unknown") from None
                raise
            try:
                reply_providers, _, reply_raw = self._project_rows(reply)
                observed_reply = _find_target_enabled(
                    reply_providers, reply_raw, provider, scope, keyId
                )
                if observed_reply is not enabled:
                    raise ModelProviderError("outcome_unknown")
                after_providers, _, after_raw = self._project_rows(
                    session.request("providers")
                )
                observed_after = _find_target_enabled(
                    after_providers, after_raw, provider, scope, keyId
                )
            except ModelProviderError:
                raise ModelProviderError("outcome_unknown") from None
            if observed_after is not enabled:
                raise ModelProviderError("outcome_unknown")
            return _target_result(provider, scope, observed_after, keyId)

    def list_accounts(self, provider=None):
        rows, _ = self._catalog(provider)
        return {"providers": list(rows.values())}

    def import_key(self, provider, secret, *, new=False):
        if (
            not secret
            or any(c.isspace() or c in ",;，；" for c in secret)
            or secret.strip("\"'`") != secret
            or len(secret.encode("utf-8", "replace")) > 16384
        ):
            raise ModelProviderError("invalid_key")
        with self._policy.guard():
            self._require_ordinary(provider)
            catalog = self._management.request("providers")
            existing, _, raw_rows = self._project_rows(catalog, provider)
            if provider in raw_rows and _is_reserved(raw_rows[provider].get("name")):
                raise ModelProviderError("managed_provider")
            if provider in existing:
                if new:
                    raise ModelProviderError("already_configured")
                self._add_key(provider, secret)
            else:
                self._create_from_preset(provider, secret, catalog)
        return {"provider": provider, "state": "ready"}

    def _create_from_preset(self, provider, secret, catalog):
        presets = _rows(catalog, "presets", nullable=True)
        if not any(_text(row, "id") == provider for row in presets):
            raise ModelProviderError("unknown_preset")
        before_ids = {_text(row, "id") for row in _rows(catalog, "providers")}
        saved = self._management.request(
            "provider/save",
            {"id": provider, "preset": provider, "key": secret, "new": True},
        )
        try:
            after_ids = {_text(row, "id") for row in _rows(saved, "providers")}
            after, _ = self._project(saved, provider)
        except ModelProviderError:
            raise ModelProviderError("outcome_unknown") from None
        if after_ids - before_ids != {provider} or not after[provider]["keys"]:
            raise ModelProviderError("outcome_unknown")

    def _add_key(self, provider, secret):
        state = self._management.request("keys/import", {"id": provider, "key": secret})
        if (state.get("added"), state.get("had")) not in (
            (1, None),
            (None, 1),
            (1, 0),
            (0, 1),
        ):
            raise ModelProviderError("outcome_unknown")

    def logout(self, provider, *, keyId=None, accountId=None):
        if (keyId is None) == (accountId is None):
            raise ModelProviderError("invalid_target")
        with self._policy.guard():
            self._require_ordinary(provider)
            providers, agents, raw_rows = self._project_rows(
                self._management.request("providers")
            )
            if provider in raw_rows and _is_reserved(raw_rows[provider].get("name")):
                raise ModelProviderError("managed_provider")
            field, group, ident = (
                ("accountId", "accounts", accountId)
                if keyId is None
                else ("keyId", "keys", keyId)
            )

            def present(rows):
                return any(
                    row[field] == ident
                    for row in rows.get(provider, {}).get(group, [])
                )

            if not present(providers):
                raise ModelProviderError("target_not_found")
            if keyId is not None:
                self._management.request("keys/remove", {"id": provider, "ref": keyId})
            else:
                agent = agents[provider]
                if not _valid_id(agent):
                    raise ModelProviderError("gateway_response")
                self._require_ordinary(agent)
                if agent in raw_rows and _is_reserved(raw_rows[agent].get("name")):
                    raise ModelProviderError("managed_provider")
                self._management.request(
                    "login/forget", {"agent": agent, "user": accountId}
                )
            try:
                after, _ = self._catalog(provider)
            except ModelProviderError:
                raise ModelProviderError("outcome_unknown") from None
            if present(after):
                raise ModelProviderError("outcome_unknown")
        return {"provider": provider, field: ident, "state": "removed"}

    def begin(self, provider):
        with self._policy.guard():
            self._require_ordinary(provider)
            _, agents, raw_rows = self._project_rows(
                self._management.request("providers")
            )
            if provider in raw_rows and _is_reserved(raw_rows[provider].get("name")):
                raise ModelProviderError("managed_provider")
            target = agents.get(provider, provider)
            if provider in agents and not _valid_id(target):
                raise ModelProviderError("gateway_response")
            self._require_ordinary(target)
            if target in raw_rows and _is_reserved(raw_rows[target].get("name")):
                raise ModelProviderError("managed_provider")
            return _flow(self._management.request("signin", {"agent": target}))

    def status(self, operation_id, wait_seconds=0):
        path = _operation_path(operation_id)
        flow = _flow(self._management.request(path), operation_id)
        if not wait_seconds:
            return flow
        seen = (flow.get("verificationUrl"), flow.get("userCode"))
        deadline = time.monotonic() + wait_seconds
        cancellation = current_request_cancellation()
        while (
            flow["state"] not in _TERMINAL
            and (flow.get("verificationUrl"), flow.get("userCode")) == seen
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(_WAIT_SLICE_SECONDS, remaining))
            if cancellation is not None and cancellation.cancelled:
                break
            flow = _flow(self._management.request(path), operation_id)
        return flow

    def cancel(self, operation_id):
        self._management.request(_operation_path(operation_id) + "/cancel", {})
        return {"operationId": operation_id, "accepted": True}

    def callback(self, operation_id, url):
        self._management.request(
            _operation_path(operation_id) + "/callback", {"url": url}
        )
        return self.status(operation_id)
