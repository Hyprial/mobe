"""Shared schema fragments for the ``org.*`` membership declarations."""

from __future__ import annotations

NOTICES = {"type": "array", "items": {"type": "string"}}
SELECTION_PARAMS = {
    "type": "object",
    "properties": {"org": {"type": "string", "minLength": 1}, "spaceId": {"type": "string", "minLength": 1}},
    "additionalProperties": False,
}
SELECTION_ERROR = {
    "type": "object",
    "properties": {"candidates": NOTICES, "notices": NOTICES},
    "additionalProperties": False,
}
RESOLVE_RESULT = {
    "type": "object",
    "properties": {"ok": {"const": True}, "org": {"type": ["string", "null"]}, "spaceId": {"type": "string"}, "notices": NOTICES},
    "required": ["ok", "org", "spaceId", "notices"],
    "additionalProperties": False,
}
USE_PARAMS = {
    "type": "object",
    "properties": {"org": {"type": "string", "minLength": 1}, "clear": {"const": True}},
    "additionalProperties": False,
}
USE_RESULT = {
    "type": "object",
    "properties": {"ok": {"const": True}, "current": {"type": ["string", "null"]}, "notices": NOTICES},
    "required": ["ok", "current", "notices"],
    "additionalProperties": False,
}
AUTHORITY_POLICY = {"type": "string", "enum": ["same-account-auto", "owner-grant"]}
DEVICE_IDS = {"type": "array", "items": {"type": "string", "minLength": 1}}
AUTHORITY_VIEW = {
    "type": "object",
    "properties": {
        "policy": AUTHORITY_POLICY,
        "authorities": DEVICE_IDS,
        "eligibleDevices": DEVICE_IDS,
        "localRole": {"type": ["string", "null"]},
        "syncState": {"type": "string", "enum": ["ready", "pending", "waiting-for-sync", "unknown"]},
        "leaseRemainingSeconds": {"type": ["number", "null"]},
    },
    "required": ["policy", "authorities", "eligibleDevices", "localRole", "syncState", "leaseRemainingSeconds"],
    "additionalProperties": False,
}
LIST_PARAMS = {
    "type": "object",
    "properties": {"includeSelectionRevision": {"type": "boolean"}},
    "additionalProperties": False,
}
LIST_RESULT = {
    "type": "object",
    "properties": {
        "ok": {"const": True}, "notices": NOTICES, "leftOrgs": NOTICES,
        "selectionRevision": {"type": "string", "minLength": 1},
        "orgs": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "org": {"type": "string"}, "name": {"type": ["string", "null"]},
                "spaceId": {"type": ["string", "null"]},
                "role": {"type": ["string", "null"]}, "devices": {"type": "integer"},
                "state": {"type": "string"}, "kind": {"enum": ["work"]},
                "current": {"type": "boolean"},
                "authority": AUTHORITY_VIEW,
                "authorityDevice": {"type": ["boolean", "null"]},
                "parent": {"type": "string", "minLength": 1},
                "tailnetId": {"type": "string", "minLength": 1},
            },
            "required": ["org", "name", "spaceId", "role", "devices", "state", "kind", "current", "authorityDevice"],
            "additionalProperties": False,
        }},
    },
    "required": ["ok", "orgs", "leftOrgs", "notices"],
    "additionalProperties": False,
}
