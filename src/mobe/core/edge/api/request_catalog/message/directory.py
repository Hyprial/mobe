# Decision record (UA1b, 2026-11-18; GUI owner review; UA4): a user agent,
# this machine's (its registry marker) or another machine's name form
# (``user_agent.naming.is_user_agent_address``), is never listed as an agent
# chat target; the server leaves it out. The bound UID names the local inbox.
# Slice GC6: the ``targets`` example lists alice's agents reviewer and
# worker with the ``a.`` ids the group examples use for them
# (request_catalog/conversations/group_examples.py), so a group's members
# are agents the directory shows.
# I4b (owner items Q0-a and Q0-d, 2026-11-23): ``channel_route`` leaves the
# target kinds with the retired ``route:<adapter>:<route>`` address.
# Multi-org preview (2026-12-09): ``multi-org-directory`` is the agent
# directory of the org examples' story (request_catalog/org/examples.py):
# alice's reviewer and worker carry the orgs they are published in, bob's
# agent comes from both mobe orgs and carol's from group-acme-lab, rows sorted
# by address and ``orgs`` in sorted org order, as ``list_message_targets`` and
# ``chat_directory_for_app`` build them.  The GUI sends ``{kind: agent}``, so,
# like ``shared-organization-agent``, it is reached by case name.
"""Deliverable target directory projected from the daemon's existing authority."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import (
    HttpBinding, IdentityBinding, MethodError, MethodExample, MethodExampleError,
    MethodExampleSet, MethodSpec, ipc_errors,
)

from ...ports import MessagePort

_STRING = {"type": "string", "minLength": 1}
_TARGET = {
    "type": "object",
    "properties": {
        "targetKind": {"enum": ["agent", "user"]},
        "targetUri": _STRING,
        "actor": _STRING,
        "status": _STRING,
        "deliverable": {"const": True},
        # Local agent rows only: the stable a.<id> address and the registry
        # display name (falling back to the actor name).
        "agentId": {"type": ["string", "null"]},
        "displayName": {"type": ["string", "null"]},
        "orgs": {"type": "array", "items": _STRING, "uniqueItems": True},
    },
    "required": ["targetKind", "targetUri", "actor", "status", "deliverable"],
    "additionalProperties": False,
}

TARGETS_SPEC = MethodSpec(
    name="targets",
    owner="daemon.messaging.directory",
    call_timeout_seconds=45,
    params_schema={
        "type": "object",
        "properties": {
            "kind": {"enum": ["agent", "user", None]},
            "actor": {**_STRING, "x-mobe-http-forbidden": True},
            "from": {**_STRING, "x-mobe-http-forbidden": True},
            "sessionRef": {**_STRING, "x-mobe-http-forbidden": True},
        },
        "additionalProperties": False,
    },
    result_schema={
        "type": "object",
        "properties": {
            "targets": {"type": "array", "items": _TARGET},
            "orgDirectoryStatus": {
                "type": "object",
                "additionalProperties": {"enum": ["ok", "partial", "unavailable"]},
                "description": (
                    "Completeness of each organization's agent list, by organization. "
                    "ok: every current member's agent records arrived and were verified. "
                    "partial: the listed agents are usable, but some may be missing or not yet verified. "
                    "unavailable: the organization could not be read and none of its agents are listed."
                ),
            },
        },
        "required": ["targets"],
        "additionalProperties": False,
    },
    errors=(
        MethodError(ipc_errors.INVALID_ARGUMENT),
        MethodError(ipc_errors.STALE_SESSION),
        MethodError(ipc_errors.SESSION_SUPERSEDED),
    ),
    mode="unary",
    mutates=False,
    retry="safe",
    audience=("local-operator",),
    http_exposed=True,
    http_binding=HttpBinding(IdentityBinding("none")),
    confirmation="none",
    ipc_param_validation="handler",
)


def targets(app: MessagePort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None) -> Any:
    return app.list_message_targets(dict(params))


CHAT_DIRECTORY_BINDINGS = ((TARGETS_SPEC, targets),)

TARGETS_EXAMPLES = MethodExampleSet(
    method="targets",
    cases=(
        MethodExample(name="deliverable-agent", kind="success",
                      description=(
                          "the daemon lists the device's main Agent mobe (never started, "
                          "no harness: offline but deliverable, messages wait in its inbox) "
                          "and alice's two deliverable agents, ordered by address; the "
                          "latter two are the members of the group examples"
                      ),
                      params={"kind": "agent"}, result={"targets": [{
                          "targetKind": "agent", "targetUri": "agent:acme:node-1:mobe",
                          "actor": "agent:acme:node-1:mobe", "status": "offline",
                          "deliverable": True,
                          "agentId": "a.mobe" + "a" * 22,
                          "displayName": "mobe",
                      }, {
                          "targetKind": "agent", "targetUri": "agent:alice:node:reviewer",
                          "actor": "agent:alice:node:reviewer", "status": "online",
                          "deliverable": True,
                          "agentId": "a.revieweraaaaaaaaaaaaaaaaaa",
                          "displayName": "reviewer",
                      }, {
                          "targetKind": "agent", "targetUri": "agent:alice:node:worker",
                          "actor": "agent:alice:node:worker", "status": "online",
                          "deliverable": True,
                          "agentId": "a.workeraaaaaaaaaaaaaaaaaaaa",
                          "displayName": "worker",
                      }]}),
        MethodExample(name="shared-organization-agent", kind="success",
                      description="a confirmed member's Agent appears in the existing chat directory",
                      params={"kind": "agent"}, result={
                          "targets": [{
                              "targetKind": "agent", "targetUri": "agent:bob:node:a." + "b" * 26,
                              "actor": "agent:bob:node:a." + "b" * 26,
                              "status": "unknown", "deliverable": True,
                              "agentId": "a." + "b" * 26,
                              "displayName": "peer", "orgs": ["group-team"],
                          }],
                          "orgDirectoryStatus": {"group-team": "partial"},
                      }),
        MethodExample(name="multi-org-directory", kind="success",
                      description=(
                          "agents across two root organizations and a sub-org, each "
                          "listing the organizations that publish it"
                      ),
                      params={"kind": "agent"}, result={
                          "targets": [{
                              "targetKind": "agent", "targetUri": "agent:alice:node:reviewer",
                              "actor": "agent:alice:node:reviewer", "status": "online",
                              "deliverable": True,
                              "agentId": "a.revieweraaaaaaaaaaaaaaaaaa",
                              "displayName": "reviewer",
                              "orgs": ['group-12345678-1234-4234-8234-123456789abc', 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', ],
                          }, {
                              "targetKind": "agent", "targetUri": "agent:alice:node:worker",
                              "actor": "agent:alice:node:worker", "status": "online",
                              "deliverable": True,
                              "agentId": "a.workeraaaaaaaaaaaaaaaaaaaa",
                              "displayName": "worker",
                              "orgs": ['group-12345678-1234-4234-8234-123456789abc', 'group-33345678-1234-4234-8234-123456789abc', 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', ],
                          }, {
                              "targetKind": "agent", "targetUri": "agent:bob:node:a." + "b" * 26,
                              "actor": "agent:bob:node:a." + "b" * 26,
                              "status": "unknown", "deliverable": True,
                              "agentId": "a." + "b" * 26,
                              "displayName": "designer",
                              "orgs": ['group-12345678-1234-4234-8234-123456789abc', 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', ],
                          }, {
                              "targetKind": "agent", "targetUri": "agent:carol:node:a." + "c" * 26,
                              "actor": "agent:carol:node:a." + "c" * 26,
                              "status": "unknown", "deliverable": True,
                              "agentId": "a." + "c" * 26,
                              "displayName": "lab-assistant",
                              "orgs": ['group-33345678-1234-4234-8234-123456789abc'],
                          }],
                          "orgDirectoryStatus": {
                              'group-33345678-1234-4234-8234-123456789abc': "ok",
                              'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b': "ok",
                              'group-12345678-1234-4234-8234-123456789abc': "ok",
                          },
                      }),
        MethodExample(name="bound-user-inbox", kind="success",
                      description="the serving account has a bound local UID inbox, without an IM route or Agent",
                      params={"kind": "user"}, result={"targets": [{
                          "targetKind": "user", "targetUri": "user:u.ou_" + "a" * 32,
                          "actor": "user:u.ou_" + "a" * 32, "status": "local-inbox", "deliverable": True,
                      }]}),
        MethodExample(name="no-targets", kind="empty",
                      description="a target kind has no configured recipients",
                      params={"kind": "user"}, result={"targets": []},
                      reason="no verified account binding or no local inbox route"),
        MethodExample(name="non-object-params", kind="invalid-params",
                      description="the registry rejects non-object params before legacy admission",
                      params=[],
                      error=MethodExampleError(
                          ipc_errors.INVALID_ARGUMENT,
                          "targets params must be an object",
                      )),
    ),
    domain_errors_not_applicable="a valid directory query has no domain error",
)
