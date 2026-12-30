"""Operator account operations against the local management API.

A sign-in status read may park for ``wait_seconds`` (C1 A, 2026-12-08): the
daemon re-reads the flow every ``_WAIT_SLICE_SECONDS`` and answers at a terminal
state, when ``verificationUrl`` or ``userCode`` differs from the first read of
this wait, or when the wait runs out.  A cancelled request (the IPC client went
away) ends the wait after the current slice; the client never polls.  The wait
reads ``cancelled`` instead of subscribing to it: the network-reachability gate
resolves calls by name and takes any ``subscribe`` call for a transport one.

No change depends on Magpie's version (#2978).  A missing field or interface is
``change_unsupported``; after a change the reply and a fresh read must both show
it, otherwise the result is ``outcome_unknown``.
"""

import hashlib
import ipaddress
import json
import re
import time
from collections import Counter
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import current_request_cancellation

from .admin import MagpieManagement
from .editor.preferences import apply_preferences, preferences_match, project_efforts

if TYPE_CHECKING:
    from .grants import MagpieMutationPolicy


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_ICON_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_HOST = re.compile(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?")
_PROTOCOLS = frozenset({"chat", "responses", "anthropic", "gemini", "decide"})
_CATEGORIES = frozenset({"vendor", "relay", "local", "remote", "partner"})
_FLOW_ID = _IDENTIFIER
_GRANT_PREFIX = "mobe-grant-"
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


def _send_change(session, path, body):
    """Send one change; Magpie refuses a missing entry with 400, so 404 is a missing interface."""
    try:
        return session.request(path, body)
    except ModelProviderError as error:
        if error.reason == "target_not_found":
            raise ModelProviderError("change_unsupported") from None
        raise


def _require_switch_field(state, provider, scope, key_id):
    for row in _rows(state, "providers"):
        if row.get("id") != provider:
            continue
        if scope == "provider":
            missing = "off" not in row
        else:
            keys = _rows(row, "keyList", nullable=True)
            missing = any(key.get("id") == key_id and "on" not in key for key in keys)
        if missing:
            raise ModelProviderError("change_unsupported")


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


def _members(rows, source_id, output_id, *, missing_on=False):
    members = [
        {output_id: _text(row, source_id), "enabled": False if missing_on and "on" not in row else _flag(row, "on")} for row in rows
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
                project_efforts(row, item, levels)
            if "images" in item and type(row.get("imageSet", False)) is bool:
                item["imageOverride"] = row.get("imageSet", False)
            if _valid_text(row.get("default")):
                item["defaultName"] = _display(row["default"], ident)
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


def _selection_rows(state, dropped):
    if not isinstance(state, dict) or not isinstance(state.get("providers"), list):
        raise ModelProviderError("gateway_response", detail="directory_shape")
    if state.get("fileError"):
        raise ModelProviderError("gateway_response", detail="directory_file_error")
    rows = [row for row in state["providers"] if isinstance(row, dict) and _valid_id(row.get("id"))]
    counts = Counter(row["id"] for row in rows)
    kept = [
        row for row in rows
        if counts[row["id"]] == 1 and type(row.get("off")) is bool
        and (row["off"] or type(row.get("ready")) is bool)
    ]
    if len(kept) != len(state["providers"]):
        dropped.append("provider")
    return {row["id"]: row for row in kept if not row["off"] and row["ready"]}


def _picker_models(rows, dropped, *, groups=False):
    if not isinstance(rows, list):
        dropped.append("models")
        return []
    models = [parsed[0] for row in rows if (parsed := _directory_models([row], groups=groups))]
    counts = Counter(model["id"] for model in models)
    kept = [model for model in models if counts[model["id"]] == 1]
    if len(kept) != len(rows):
        dropped.append("model")
    return kept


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


def _chat_choices(state, available, visible, dropped):
    candidates = {}
    metadata = state.get("gateway")
    if isinstance(metadata, dict) and "groups" in metadata:
        for group in _picker_models(metadata["groups"], dropped, groups=True):
            candidates[group["id"]] = {"kind": "group", **group}
    for ident, row in available.items():
        if row.get("unlisted") or row.get("noModels") or row.get("switchOnly"):
            continue
        for model in _picker_models(row.get("models"), dropped):
            if not model["on"] or model.get("noAPI"):
                continue
            choice = _member_choice(row, ident, model)
            if choice["id"] in candidates:
                dropped.append("choice")
                continue
            candidates[choice["id"]] = choice
    return [candidates[ident] for ident in dict.fromkeys(visible) if ident in candidates]


def _editable_selection(raw):
    if any(raw.get(k) for k in (
        "headers", "clientKey", "vertex", "zhipuTeam", "accessKeyID", "workspace",
        "balanceURL", "modelsURL", "libraryMCP", "libraryShared", "connectAgents",
    )):
        return False
    if not (raw.get("account") or any(raw.get(api) for api in _PROTOCOLS)):
        return False
    return _has_edit_fields(raw) and all(_model_ref(item) for item in raw["chosen"])


def _has_edit_fields(raw, mode=None):
    flag = {"usage": "noModels", "best": "bestInFamily", "free": "freeOnly"}.get(mode)
    return (
        all(isinstance(raw.get(field), list) for field in ("chosen", "fallback", "models"))
        and type(raw.get("unlisted")) is bool
        and (flag is None or type(raw.get(flag)) is bool)
    )


def _edit_target(entry, raw):
    detail = _directory_provider(entry["provider"], raw)
    editable = _editable_selection(raw) and "models" in detail and "fallback" in detail
    if editable:
        detail["selected"] = raw["chosen"]
    detail["canEditModels"] = editable
    data = json.dumps([entry, detail, raw.get("contexts"), raw.get("outputs")], ensure_ascii=True, sort_keys=True).encode()
    detail["revision"] = hashlib.sha256(data).hexdigest()
    return detail


def _save_settings(raw, settings, rows, state):
    if not isinstance(settings, dict) or set(settings) - {"windows", "preferences"} != {"mode", "models", "unlisted", "fallback"}:
        raise ModelProviderError("invalid_target")
    mode = settings["mode"]
    models, fallback = settings["models"], settings["fallback"]
    if (
        mode not in ("selected", "all", "usage", "best", "free")
        or type(settings["unlisted"]) is not bool
        or not all(
            isinstance(items, list) and all(_model_ref(item) for item in items) and len(items) == len(set(items))
            for items in (models, fallback)
        )
    ):
        raise ModelProviderError("invalid_target")
    if not _has_edit_fields(raw, mode):
        raise ModelProviderError("change_unsupported")
    if (mode == "selected" and not models) or (mode == "best" and models != raw["chosen"]) or (mode not in ("selected", "best") and models):
        raise ModelProviderError("invalid_target")
    allowed = set(raw["fallback"])
    for name, other in rows.items():
        if other.get("ready") is True and other.get("off") is False:
            allowed.update(
                f"{name}/{item['id']}" for item in _directory_models(other.get("models")) or []
                if item["on"] and not item.get("noAPI")
            )
    meta = state.get("gateway")
    if isinstance(meta, dict):
        allowed.update(g["id"] for g in _directory_models(meta.get("groups"), groups=True) or [])
    if set(fallback) - allowed:
        raise ModelProviderError("stale_directory")
    body = {
        "id": raw["id"], "models": models, "fallback": fallback,
        "noModels": mode == "usage", "bestInFamily": mode == "best",
        "freeOnly": mode == "free", "unlisted": settings["unlisted"],
    }
    if "windows" in settings:
        overrides = raw.get("contexts", {})
        if not isinstance(overrides, dict) or not all(type(v) is int for v in overrides.values()):
            raise ModelProviderError("change_unsupported")
        known = {item["id"] for item in _directory_models(raw.get("models")) or []}
        updated = {}
        for change in _rows(settings, "windows"):
            ident, tokens = change.get("id"), change.get("tokens")
            if (
                not _model_ref(ident) or ident not in known or ident == "*" or ident in updated
                or type(tokens) is not int or not 0 < tokens <= 2**31 - 1
            ):
                raise ModelProviderError("invalid_target")
            updated[ident] = tokens
        body["contexts"] = {**overrides, **updated}
    if "preferences" in settings:
        apply_preferences(body, raw, _directory_models(raw["models"]), _rows(settings, "preferences"))
    if raw.get("account") is None:
        for key in (
            "name", "preset", "chat", "responses", "anthropic", "gemini", "decide",
            "catalog", "baseAPI", "searches", "pinUpstream", "unredacted", "countFree", "billing",
        ):
            if key in raw and isinstance(raw[key], (str, bool)):
                body[key] = raw[key]
    return body


def _settings_match(raw, settings):
    actual = _directory_provider(raw["id"], raw)
    overrides = raw.get("contexts", {})
    return (
        actual.get("mode") == settings["mode"]
        and actual.get("unlisted") is settings["unlisted"]
        and actual.get("fallback") == settings["fallback"]
        and isinstance(raw.get("chosen"), list)
        and all(_model_ref(item) for item in raw["chosen"])
        and (raw["chosen"] == settings["models"] if settings["mode"] == "best" else set(raw["chosen"]) == set(settings["models"]))
        and (settings["mode"] != "selected" or isinstance(raw.get("models"), list) and all(
            item in {row.get("id") for row in raw["models"] if isinstance(row, dict) and row.get("on") is True} for item in settings["models"]))
        and preferences_match(raw, actual, settings.get("preferences"))
        and all(
            isinstance(overrides, dict) and overrides.get(change["id"]) == change["tokens"]
            for change in settings.get("windows", [])
        )
    )


def _custom_request(ident, custom, secret):
    if (
        not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", ident)
        or not isinstance(custom, dict)
        or set(custom) != {"label", "protocol", "baseUrl", "models"}
        or not _valid_text(custom["label"])
        or _is_reserved(custom["label"])
        or not isinstance(custom["protocol"], str)
        or custom["protocol"] not in _PROTOCOLS
        or not isinstance(custom["models"], list)
        or not all(_model_ref(name) for name in custom["models"])
        or len(set(custom["models"])) != len(custom["models"])
    ):
        raise ModelProviderError("invalid_target")
    raw = custom["baseUrl"]
    if not _valid_text(raw) or any(c.isspace() or c in "\\?#" for c in raw):
        raise ModelProviderError("invalid_target")
    try:
        parts = urlsplit(raw)
        if (
            not parts.hostname or parts.username is not None or parts.port == 0
            or parts.scheme not in ("http", "https") or "%" in parts.netloc
            or (parts.scheme == "http" and not ipaddress.ip_address(parts.hostname).is_loopback)
        ):
            raise ValueError
    except ValueError:
        raise ModelProviderError("invalid_target") from None
    protocol = custom["protocol"]
    body = {
        "new": True, "id": ident, "name": custom["label"], "baseAPI": protocol,
        protocol: raw, "models": custom["models"],
    }
    if secret is not None:
        if (
            not isinstance(secret, str) or not secret or not secret.isprintable()
            or secret.strip("\"'`") != secret or len(secret.encode("utf-8")) > 16384
            or any(c.isspace() or c in ",;，；" for c in secret)
        ):
            raise ModelProviderError("invalid_key")
        body["key"] = secret
    return body


def _custom_matches(row, custom, requires_key):
    chosen = row.get("chosen")
    address = row.get(custom["protocol"])
    return (
        row.get("name") == custom["label"]
        and isinstance(address, str)
        and address.rstrip("/") == custom["baseUrl"].rstrip("/")
        and isinstance(chosen, list)
        and all(_model_ref(item) for item in chosen)
        and set(chosen) == set(custom["models"])
        and (not requires_key or bool(row.get("keyList")))
    )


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
    def impact(self, read_members, **target):
        from .impact.preview import preview

        return preview(self, read_members, **target)

    def __init__(self, management: MagpieManagement, *, policy: "MagpieMutationPolicy", log=None):
        if policy is None:
            raise TypeError("policy is required")
        self._management = management
        self._policy = policy
        self._log = log

    def record(self, event, **fields):
        """Write one daemon warning; the caller passes fixed, non-secret fields only."""
        if self._log is None:
            return
        try:
            self._log("warn", "daemon", event, **fields)
        except Exception:  # noqa: BLE001 - logging never replaces the reply
            pass

    def _require_ordinary(self, provider) -> None:
        if self._policy.protected(provider):
            raise ModelProviderError("managed_provider")

    def _catalog(self, provider=None, *, connect_only=False):
        state = self._management.request("providers", connect_only=connect_only)
        return self._project(state, provider)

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
                "enabled": not _flag(row, "off") if "off" in row else False,
                "keys": _members(_rows(row, "keyList", nullable=True), "id", "keyId", missing_on=True),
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

    def model_choices(self, harness, *, connect_only=False):
        if harness not in ("pi", "claude", "codex", "jev"):
            raise ModelProviderError("invalid_target")
        session = self._management.open_session(connect_only=connect_only)
        state = session.request("providers")
        dropped = []
        available = _selection_rows(state, dropped)
        if harness == "jev":
            models = _decision_choices(state, available)
        else:
            models = _chat_choices(state, available, session.visible_models, dropped)
        return {"models": models, **({"partial": True} if dropped else {})}

    def catalog(self, *, include_directory=False, connect_only=False):
        with self._policy.guard():
            self._policy.require_readable()
            session = self._management.open_session(connect_only=connect_only)
            state = session.request("providers")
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
                keys_with_on = {key.get("id") for key in _rows(raw_rows[name], "keyList", nullable=True) if "on" in key}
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
                        "canSetEnabled": not managed and "off" in raw_rows[name],
                        "keys": [
                            {
                                "keyId": item["keyId"],
                                "canRemove": not managed,
                                "canSetEnabled": not managed and _valid_text(item["keyId"]) and item["keyId"] in keys_with_on,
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
                    "providers": [
                        _edit_target(providers[name], row)
                        if name not in ambiguous and not self._policy.protected(name)
                        else _directory_provider(name, row)
                        for name, row in raw_rows.items()
                    ],
                    "presets": display_presets,
                }
                gateway_data = state.get("gateway")
                if isinstance(gateway_data, dict) and "groups" in gateway_data:
                    groups = _directory_models(gateway_data["groups"], groups=True)
                    if groups is not None:
                        directory["groups"] = groups
                result["directory"] = directory
            return result

    def update_entry(
        self, provider, *, action, expectedRevision=None, settings=None, confirm=False,
        custom=None, secret=None,
    ):
        if not _valid_id(provider) or action not in ("save", "remove", "create"):
            raise ModelProviderError("invalid_target")
        remove = action == "remove"
        create = action == "create"
        if (
            (remove and (confirm is not True or settings is not None)) or (not remove and confirm)
            or (create and (expectedRevision is not None or settings is not None))
            or (not create and (custom is not None or secret is not None))
        ):
            raise ModelProviderError("invalid_target")
        new_entry = _custom_request(provider, custom, secret) if create else None
        with self._policy.guard():
            self._policy.require_readable()
            self._require_ordinary(provider)
            session = self._management.open_session()
            state = session.request("providers")
            entries, _, rows = self._project_rows(state)
            raw = rows.get(provider)
            if create:
                if raw is not None:
                    raise ModelProviderError("already_configured")
                path, body = "provider/save", new_entry
            else:
                if raw is None:
                    raise ModelProviderError("target_not_found")
                if _is_reserved(raw.get("name")):
                    raise ModelProviderError("managed_provider")
                target = _edit_target(entries[provider], raw)
                if target["revision"] != expectedRevision:
                    raise ModelProviderError("stale_directory")
                if remove:
                    path, body = "provider/delete", {"id": provider}
                else:
                    if not _has_edit_fields(raw):
                        raise ModelProviderError("change_unsupported")
                    if not target["canEditModels"]:
                        raise ModelProviderError("edit_unavailable")
                    path, body = "provider/save", _save_settings(raw, settings, rows, state)
            try:
                reply = _send_change(session, path, body)
            except ModelProviderError as error:
                if error.reason in {"gateway_response", "gateway_offline"}:
                    raise ModelProviderError("outcome_unknown") from None
                raise
            try:
                for observed in (reply, session.request("providers")):
                    _, _, fresh = self._project_rows(observed)
                    if remove:
                        if set(fresh) != set(rows) - {provider}:
                            raise ModelProviderError("outcome_unknown")
                    elif create:
                        if (
                            set(fresh) != set(rows) | {provider}
                            or not _custom_matches(fresh[provider], custom, secret is not None)
                        ):
                            raise ModelProviderError("outcome_unknown")
                    elif provider not in fresh or not _settings_match(fresh[provider], settings):
                        raise ModelProviderError("outcome_unknown")
            except ModelProviderError:
                raise ModelProviderError("outcome_unknown") from None
            return {"provider": provider, "action": action}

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
            state = session.request("providers")
            _require_switch_field(state, provider, scope, keyId)
            before_providers, _, before_raw = self._project_rows(state)
            current = _find_target_enabled(before_providers, before_raw, provider, scope, keyId)
            if current is None:
                raise ModelProviderError("target_not_found")
            if current is enabled:
                return _target_result(provider, scope, current, keyId)
            if scope == "provider":
                path = "provider/on" if enabled else "provider/off"
                body = {"id": provider}
            else:
                path = "keys/on" if enabled else "keys/off"
                body = {"id": provider, "ref": keyId, **({} if enabled else {"hours": 0})}
            try:
                reply = _send_change(session, path, body)
            except ModelProviderError as error:
                if error.reason == "gateway_response":
                    raise ModelProviderError("outcome_unknown") from None
                raise
            try:
                _require_switch_field(reply, provider, scope, keyId)
                reply_providers, _, reply_raw = self._project_rows(reply)
                observed_reply = _find_target_enabled(reply_providers, reply_raw, provider, scope, keyId)
                if observed_reply is not enabled:
                    raise ModelProviderError("outcome_unknown")
                after = session.request("providers")
                _require_switch_field(after, provider, scope, keyId)
                after_providers, _, after_raw = self._project_rows(after)
                observed_after = _find_target_enabled(after_providers, after_raw, provider, scope, keyId)
            except ModelProviderError:
                raise ModelProviderError("outcome_unknown") from None
            if observed_after is not enabled:
                raise ModelProviderError("outcome_unknown")
            return _target_result(provider, scope, observed_after, keyId)

    def list_accounts(self, provider=None, *, connect_only=False):
        rows, _ = self._catalog(provider, connect_only=connect_only)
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
            self._require_created(saved, provider, before_ids)
            self._require_created(self._management.request("providers"), provider, before_ids)
        except ModelProviderError:
            raise ModelProviderError("outcome_unknown") from None

    def _require_created(self, state, provider, before_ids):
        after_ids = {_text(row, "id") for row in _rows(state, "providers")}
        after, _ = self._project(state, provider)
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
        """Forward a pasted callback address, except for a Claude sign-in.

        Magpie's own flow names the agent, so nothing is remembered here. A flow
        that does not name one could be Claude's, so nothing is sent for it.
        """
        path = _operation_path(operation_id)
        agent = self._management.request(path).get("agent")
        if not isinstance(agent, str) or not agent:
            raise ModelProviderError("unknown_signin")
        if agent == "claude":
            raise ModelProviderError("local_signin_only")
        self._management.request(path + "/callback", {"url": url})
        return self.status(operation_id)
