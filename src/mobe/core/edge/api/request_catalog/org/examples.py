"""Same-source Contract Mock cases for the declared org request methods.

Decision record (org-members batch 1, 2026-11-02)
- Example data lives beside the declarations and is validated against the
  owning ``MethodSpec`` schemas by the exporter; there is no second org DTO.
- ``org.list`` covers the empty organization list, a work-org owner view with
  a null role and a null space id, and the orgfs ambiguity rejection.
- ``org.fetch`` covers the two real result shapes: the mesh result and the
  orgfs result with its optional ``source``/``refreshed``/``spaceId`` fields,
Decision record (org lifecycle batch 2, 2026-11-02)
- ``org.create`` carries the two real result situations the daemon returns:
  a first create that published this device, and a resumed create whose
  device row was already current. Both publish flags confirm the requested
  state, including the idempotent case without another write.
- ``org.invite`` covers ordinary and account-verified invitations. Both
  examples contain synthetic link forms that cannot be redeemed.
- ``org.join`` shows the four bootstrap steps in execution order and the
  primary domain failures: a malformed link, an expired link, and an offline
  holder (``no-holder-online`` with the space it could not reach).
- Error messages are the ones the handlers really produce; no example invents
  a success for reject/update, which have no daemon method.
Decision record (multi-org preview, 2026-12-09)
- One story spans ``org.list``, ``org.create``, ``org.network``,
  ``orgfs.members`` and ``targets``: alice owns the root ``group-mobe-dev``
  and its sub-org ``group-mobe-design`` and is a member of carol's root
  ``group-acme-lab``.  Only examples are added; no schema or method shape
  changes.
- The sub-org row and the parented create carry ``parent`` and a
  ``tailnetId`` equal to the root's space id, and the sub-org shares the
  root's ``authorityDevice``, as ``list_orgs_payload`` and
  ``OrgNetworkService.create`` produce them.  Rows are sorted by org name.
- The sub-org's directory space id is UUID-shaped and shared with the
  ``orgfs.members`` example, so a preview that reads the members of the
  listed sub-org reaches that example by its ``spaceId``.
- ``org.list`` takes no params, so the multi-org list is reachable by case
  name only; the parented create is reachable by its ``parent`` param.
"""

from __future__ import annotations

import base64
import json

from mobe.kernel import (
    MethodExample,
    MethodExampleError,
    MethodExampleSet,
    ipc_errors,
)

__all__ = ["ORG_REQUEST_EXAMPLES"]

_SYNTHETIC_PENDING_PATH = "/tmp/mobe-example/org-context/pending.json"
_SYNTHETIC_RECEIVED_AT = "2026-11-02T09:30:00Z"
_SYNTHETIC_SPACE_ID = '12345678-1234-4234-8234-123456789abc'
_SUB_ORG = 'group-6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b'
_SUB_ORG_SPACE_ID = "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b"
_SUB_ORG_ACL_SPACE_ID = "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4c"
_SUB_ORG_CREATED_AT = "2026-11-03T09:05:00Z"

_ROOT_AUTHORITY = {
    "policy": "owner-grant", "authorities": ["node-a"], "eligibleDevices": ["node-a"],
    "localRole": "authority", "leaseRemainingSeconds": None, "syncState": "ready",
}

_ORG_LIST = MethodExampleSet(
    method="org.list",
    cases=(
        MethodExample(
            name="work-org-owner",
            kind="success",
            description="one joined work organization with an owner role",
            params={},
            result={
                "ok": True,
                "notices": [],
                "orgs": [
                    {
                        "org": 'group-12345678-1234-4234-8234-123456789abc',
                        "name": 'mobe dev', "spaceId": '12345678-1234-4234-8234-123456789abc',
                        "role": "owner",
                        "devices": 3,
                        "state": "active",
                        "authorityDevice": True,
                        "authority": _ROOT_AUTHORITY,
                        "kind": "work",
                        "current": False,
                    }
                ],
                "leftOrgs": [],
            },
        ),
        MethodExample(
            name="multi-org-with-sub-org",
            kind="success",
            description=(
                "two root organizations, a member row, and a sub-org that "
                "inherits its parent's tailnet"
            ),
            params={},
            result={
                "ok": True,
                "notices": [],
                "orgs": [
                    {
                        "org": 'group-12345678-1234-4234-8234-123456789abc',
                        "name": 'mobe dev', "spaceId": _SYNTHETIC_SPACE_ID,
                        "role": "owner",
                        "devices": 2,
                        "state": "active",
                        "authorityDevice": True,
                        "authority": _ROOT_AUTHORITY,
                        "kind": "work",
                        "current": True,
                    },{
                        "org": 'group-33345678-1234-4234-8234-123456789abc',
                        "name": 'acme lab', "spaceId": '33345678-1234-4234-8234-123456789abc',
                        "role": "member",
                        "devices": 2,
                        "state": "active",
                        "authorityDevice": False,
                        "kind": "work",
                        "current": False,
                    },
                    {
                        "org": _SUB_ORG,
                        "name": 'mobe design', "spaceId": _SUB_ORG_SPACE_ID,
                        "role": "owner",
                        "devices": 2,
                        "state": "active",
                        "authorityDevice": True,
                        "authority": _ROOT_AUTHORITY,
                        "parent": 'group-12345678-1234-4234-8234-123456789abc',
                        "tailnetId": _SYNTHETIC_SPACE_ID,
                        "kind": "work",
                        "current": False,
                    },

                ],
                "leftOrgs": [],
            },
        ),
        MethodExample(
            name="no-joined-orgs",
            kind="empty",
            description="this node has no joined organization yet",
            params={},
            result={"ok": True, "notices": [], "orgs": [], "leftOrgs": ['group-33345678-1234-4234-8234-123456789abc']},
            reason="a node that left its only organization has a legal empty list",
        ),
        MethodExample(
            name="non-object-body",
            kind="invalid-params",
            description="the empty object schema still rejects a non-object body",
            params=[],
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT, "params must be a JSON object"
            ),
        ),
        MethodExample(
            name="network-fallback",
            kind="domain-error",
            description="an unexpected orgfs failure is reported without claiming a specific code",
            params={},
            error=MethodExampleError(
                "ORG_NETWORK_ERROR",
                "the organization directory could not be read",
            ),
        ),
        MethodExample(
            name="ambiguous-space",
            kind="domain-error",
            description="two spaces carry the same org directory name",
            params={},
            error=MethodExampleError(
                "ambiguous-space",
                "more than one space carries the org directory name",
                {"space": 'group-12345678-1234-4234-8234-123456789abc', "count": 2},
            ),
        ),
    ),
)

_ORG_FETCH = MethodExampleSet(
    method="org.fetch",
    cases=(
        MethodExample(
            name="mesh-with-candidates",
            kind="success",
            description="the mesh answered with two candidates, one was rejected",
            params={"timeoutSeconds": 2, "requestMode": "neighbors"},
            result={
                "requestedSources": ["node-2", "node-3"],
                "responseCount": 2,
                "receivedCount": 1,
                "rejectedCount": 1,
                "candidates": [
                    {
                        "path": _SYNTHETIC_PENDING_PATH,
                        "version": 7,
                        "publisher": "user:lin",
                        "receivedAt": _SYNTHETIC_RECEIVED_AT,
                        "source": "node-2",
                    }
                ],
            },
        ),
        MethodExample(
            name="mesh-no-candidates",
            kind="empty",
            description="no neighbor offered a candidate before the timeout",
            params={"timeoutSeconds": 2, "requestMode": "neighbors"},
            result={
                "requestedSources": [],
                "responseCount": 0,
                "receivedCount": 0,
                "rejectedCount": 0,
                "candidates": [],
            },
            reason="a mesh with no answering source is a legal successful fetch",
        ),
        MethodExample(
            name="orgfs-refreshed",
            kind="success",
            description="the orgfs fetch shape with a deprecated source target",
            params={"timeoutSeconds": 2, "from": "node-2"},
            result={
                "requestedSources": ["node-2"],
                "responseCount": 1,
                "receivedCount": 1,
                "rejectedCount": 0,
                "candidates": [
                    {
                        "path": _SYNTHETIC_PENDING_PATH,
                        "version": 8,
                        "publisher": "user:lin",
                        "receivedAt": _SYNTHETIC_RECEIVED_AT,
                        "source": "node-2",
                    }
                ],
                "source": "orgfs",
                "refreshed": True,
                "spaceId": "space-mobe-context",
                "deprecatedSourceTarget": True,
                "sourceTargetHint": "use --from user:<name>",
            },
        ),
        MethodExample(
            name="timeout-not-positive",
            kind="invalid-params",
            description="the declared timeout has an exclusive lower bound",
            params={"timeoutSeconds": 0},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "timeoutSeconds must be greater than 0 and at most 30",
            ),
        ),
        MethodExample(
            name="source-unreachable",
            kind="domain-error",
            description="the selected source is not an online target",
            params={"timeoutSeconds": 2, "from": "node-9"},
            error=MethodExampleError(
                ipc_errors.ORG_SOURCE_UNREACHABLE,
                "org-context source is not an online mobe target",
                {"availableSources": ["node-2"]},
            ),
        ),
        MethodExample(
            name="space-not-joined",
            kind="domain-error",
            description="this node has not joined the org-context space",
            params={"timeoutSeconds": 2},
            error=MethodExampleError(
                ipc_errors.ORG_SPACE_NOT_JOINED,
                "this node has not joined the org-context space",
                {"hint": "mobe org fs space join <spaceId>"},
            ),
        ),
        MethodExample(
            name="ambiguous-space",
            kind="domain-error",
            description="two spaces carry the same org directory name",
            params={"timeoutSeconds": 2, "requestMode": "neighbors"},
            error=MethodExampleError(
                "ambiguous-space",
                "more than one space carries the org directory name",
                {"org": 'group-12345678-1234-4234-8234-123456789abc', "space": 'group-12345678-1234-4234-8234-123456789abc', "count": 2},
            ),
        ),
    ),
)

_SYNTHETIC_ACL_SPACE_ID = '22345678-1234-4234-8234-123456789abc'
_SYNTHETIC_CREATED_AT = "2026-11-02T09:30:00Z"
_SYNTHETIC_EXPIRES_AT = "2026-11-02T10:30:00Z"

_ORG_CREATE = MethodExampleSet(
    method="org.create",
    empty_not_applicable="a create either returns both spaces or a typed error",
    cases=(
        MethodExample(
            name="created-and-published",
            kind="success",
            description="a first create with a current device row",
            params={'name': 'mobe dev', 'spaceId': '12345678-1234-4234-8234-123456789abc'},
            result={
                "org": 'group-12345678-1234-4234-8234-123456789abc',
                "name": 'mobe dev', "spaceId": _SYNTHETIC_SPACE_ID,
                "aclSpaceId": _SYNTHETIC_ACL_SPACE_ID,
                "space": {
                    "spaceId": _SYNTHETIC_SPACE_ID,
                    "name": 'group-12345678-1234-4234-8234-123456789abc',
                    "owner": "user:lin",
                    "createdAt": _SYNTHETIC_CREATED_AT,
                },
                "aclSpace": {
                    "spaceId": _SYNTHETIC_ACL_SPACE_ID,
                    "name": 'group-12345678-1234-4234-8234-123456789abc-acl',
                    "owner": "user:lin",
                    "createdAt": _SYNTHETIC_CREATED_AT,
                },
                "existed": False,
                "aclExisted": False,
                "tailnetInitialized": True,
                "published": True,
                "devicePublished": True,
            },
        ),
        MethodExample(
            name="resumed-without-republishing",
            kind="success",
            description=(
                "a resumed create whose device row was already current, so both "
                "publish flags confirm the requested state without another write"
            ),
            params={'name': 'mobe dev', 'spaceId': '12345678-1234-4234-8234-123456789abc'},
            result={
                "org": 'group-12345678-1234-4234-8234-123456789abc',
                "name": 'mobe dev', "spaceId": _SYNTHETIC_SPACE_ID,
                "aclSpaceId": _SYNTHETIC_ACL_SPACE_ID,
                "space": {
                    "spaceId": _SYNTHETIC_SPACE_ID,
                    "name": 'group-12345678-1234-4234-8234-123456789abc',
                    "owner": "user:lin",
                    "createdAt": _SYNTHETIC_CREATED_AT,
                },
                "aclSpace": {
                    "spaceId": _SYNTHETIC_ACL_SPACE_ID,
                    "name": 'group-12345678-1234-4234-8234-123456789abc-acl',
                    "owner": "user:lin",
                    "createdAt": _SYNTHETIC_CREATED_AT,
                },
                "existed": True,
                "aclExisted": True,
                "tailnetInitialized": True,
                "published": True,
                "devicePublished": True,
            },
        ),
        MethodExample(
            name="sub-org-created",
            kind="success",
            description=(
                "a sub-org created under a parent: its own directory and ACL "
                "spaces, and the parent's tailnet"
            ),
            params={'name': 'mobe design', 'spaceId': '6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b', 'parent': 'group-12345678-1234-4234-8234-123456789abc'},
            result={
                "org": _SUB_ORG,
                "name": 'mobe design', "spaceId": _SUB_ORG_SPACE_ID,
                "aclSpaceId": _SUB_ORG_ACL_SPACE_ID,
                "space": {
                    "spaceId": _SUB_ORG_SPACE_ID,
                    "name": _SUB_ORG,
                    "owner": "user:alice",
                    "createdAt": _SUB_ORG_CREATED_AT,
                },
                "aclSpace": {
                    "spaceId": _SUB_ORG_ACL_SPACE_ID,
                    "name": f"{_SUB_ORG}-acl",
                    "owner": "user:alice",
                    "createdAt": _SUB_ORG_CREATED_AT,
                },
                "existed": False,
                "aclExisted": False,
                "tailnetInitialized": True,
                "published": True,
                "devicePublished": True,
                "parent": 'group-12345678-1234-4234-8234-123456789abc',
                "parentSpaceId": _SYNTHETIC_SPACE_ID,
                "tailnetId": _SYNTHETIC_SPACE_ID,
            },
        ),
        MethodExample(
            name="org-missing",
            kind="invalid-params",
            description="name and spaceId are required",
            params={},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT, "missing required fields"
            ),
        ),
        MethodExample(
            name="space-id-rejected",
            kind="semantic-param-error",
            description="spaceId must be a canonical UUID4",
            params={'name': 'Not A Name', 'spaceId': 'not-a-uuid'},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT,
                "spaceId must be a canonical UUID4",
            ),
        ),
        MethodExample(
            name="ambiguous-directory-space",
            kind="domain-error",
            description="two spaces carry the same org directory name",
            params={'name': 'mobe dev', 'spaceId': '12345678-1234-4234-8234-123456789abc'},
            error=MethodExampleError(
                "ambiguous-space",
                "ambiguous-space: ambiguous-space",
                {"space": 'group-12345678-1234-4234-8234-123456789abc', "count": 2},
            ),
        ),
        MethodExample(
            name="device-record-missing",
            kind="domain-error",
            description="the node has no device key to seed the new tailnet with",
            params={'name': 'mobe dev', 'spaceId': '12345678-1234-4234-8234-123456789abc'},
            error=MethodExampleError(
                "DEVICE_RECORD_MISSING",
                "no device record under the mobe home; run login to provision "
                "the device key first",
            ),
        ),
    ),
)

_ORG_INVITE = MethodExampleSet(
    method="org.invite",
    empty_not_applicable="an invite either returns the three link forms or a typed error",
    cases=(
        MethodExample(
            name="invite-created",
            kind="success",
            description="one recipient-free invitation with its join command",
            params={"org": 'group-12345678-1234-4234-8234-123456789abc'},
            result={
                "org": 'group-12345678-1234-4234-8234-123456789abc',
                "spaceId": _SYNTHETIC_SPACE_ID,
                "aclSpaceId": _SYNTHETIC_ACL_SPACE_ID,
                "link": "mobe://join#v3.example-payload",
                "deepLink": "mobe://join#v3.example-payload",
                "command": "mobe org join 'mobe://join#v3.example-payload'",
                "invite": "mobe-invite:v3:example-payload",
                "expiresAt": _SYNTHETIC_EXPIRES_AT,
            },
        ),
        MethodExample(
            name="invite-verified",
            kind="success",
            description="a one-use invitation requiring account and device verification",
            params={"org": "group-12345678-1234-4234-8234-123456789abc", "verifyAccount": True},
            result={
                "org": "group-12345678-1234-4234-8234-123456789abc",
                "spaceId": _SYNTHETIC_SPACE_ID,
                "aclSpaceId": _SYNTHETIC_ACL_SPACE_ID,
                "link": "mobe://join#v4.example-payload",
                "deepLink": "mobe://join#v4.example-payload",
                "command": "mobe org join 'mobe://join#v4.example-payload'",
                "invite": "mobe-invite:v4:example-payload",
                "expiresAt": _SYNTHETIC_EXPIRES_AT,
            },
        ),
        MethodExample(
            name="invite-with-notice",
            kind="success",
            description="an invitation, and what a person has to do about the organization",
            params={"org": "group-12345678-1234-4234-8234-123456789abc", "verifyAccount": True},
            result={
                "org": "group-12345678-1234-4234-8234-123456789abc",
                "spaceId": _SYNTHETIC_SPACE_ID,
                "aclSpaceId": _SYNTHETIC_ACL_SPACE_ID,
                "link": "mobe://join#v4.example-payload",
                "deepLink": "mobe://join#v4.example-payload",
                "command": "mobe org join 'mobe://join#v4.example-payload'",
                "invite": "mobe-invite:v4:example-payload",
                "expiresAt": _SYNTHETIC_EXPIRES_AT,
                "notices": [
                    "组织「研究组」：设备 node-b 已被另一台管理设备移除，这台电脑上的成员表里却还有它，所以它连不上。"
                    "请给它的使用者发一个新的邀请；这台设备以前登记过，对方要换一个新的数据目录（MOBE_HOME）再加入。"
                ],
            },
        ),
        MethodExample(
            name="recipient-field-rejected",
            kind="invalid-params",
            description="an invitation does not accept a recipient name",
            params={"org": 'group-12345678-1234-4234-8234-123456789abc', "user": "user:bob@example"},
            error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "unexpected parameter: user"),
        ),
        MethodExample(
            name="policy-denies-missing-org",
            kind="domain-error",
            description=(
                "a missing org fails closed in the ACL policy before any space "
                "lookup, so the code is authorization, not unknown-space"
            ),
            params={"org": "group-missing"},
            error=MethodExampleError(
                "ORG_ACTION_NOT_AUTHORIZED",
                "'invite' on 'org:members' in org 'group-missing' is not allowed",
            ),
        ),
        MethodExample(
            name="address-not-written",
            kind="domain-error",
            description="the forwarding sidecar has not written this device's address",
            params={"org": 'group-12345678-1234-4234-8234-123456789abc'},
            error=MethodExampleError(
                "DEVICE_ADDRESS_UNAVAILABLE",
                "the forwarding sidecar has not written this device's Tailcat "
                "address yet; retry once the daemon is connected",
            ),
        ),
    ),
)

_ORG_JOIN = MethodExampleSet(
    method="org.join",
    empty_not_applicable="a join returns the executed bootstrap steps",
    cases=(
        MethodExample(
            name="all-steps-executed",
            kind="success",
            description="the standard four-step bootstrap ran in order",
            params={"link": "mobe://join#v3.example-payload"},
            result={
                "org": 'group-12345678-1234-4234-8234-123456789abc',
                "spaceId": _SYNTHETIC_SPACE_ID,
                "steps": [
                    {
                        "kind": "connect-inviter",
                        "ok": True,
                        "detail": "tailnet redeemed; selected roster candidates mapped",
                    },
                    {
                        "kind": "join-org",
                        "ok": True,
                        "detail": "joined the org directory and ACL spaces",
                    },
                    {
                        "kind": "register-device",
                        "ok": True,
                        "detail": "registered this device in the org directory",
                    },
                    {
                        "kind": "connect-members",
                        "ok": True,
                        "detail": "mapped 2 member device(s)",
                    },
                ],
            },
        ),
        MethodExample(
            name="link-missing",
            kind="invalid-params",
            description="link is required",
            params={},
            error=MethodExampleError(
                ipc_errors.INVALID_ARGUMENT, "link must be a non-empty string"
            ),
        ),
        MethodExample(
            name="malformed-link",
            kind="domain-error",
            description="an https URL without the /join path is not an invite",
            params={"link": "https://invite.example.org/wrong#v3.abc"},
            error=MethodExampleError(
                "INVITE_MALFORMED",
                "invite https URL path must end with '/join', got "
                "'https://invite.example.org/wrong'",
            ),
        ),
        MethodExample(
            name="expired-link",
            kind="domain-error",
            description="an otherwise valid link whose expiry passed",
            params={"link": "mobe://join#v3.expired-payload"},
            error=MethodExampleError(
                "INVITE_EXPIRED", "invite expired at 2026-11-02T09:00:00Z"
            ),
        ),
        MethodExample(
            name="holder-offline",
            kind="domain-error",
            description="no other holder of the space answered within the join budget",
            params={"link": "mobe://join#v3.example-payload"},
            error=MethodExampleError(
                "no-holder-online",
                "no-holder-online: sync timed out waiting for a holder",
                {"spaceId": _SYNTHETIC_SPACE_ID},
            ),
        ),
        MethodExample(
            name="earlier-request",
            kind="domain-error",
            description="an earlier join request of this device is still being answered",
            params={"link": "mobe://join#v3.example-payload"},
            error=MethodExampleError(
                ipc_errors.REQUEST_PENDING, "an earlier request of this device is still being answered",
                {"requestId": "AgICAgICAgICAgICAgICAg", "retryAfterMs": 65_000, "earlierRequest": True},
            ),
        ),
    ),
)

def _checked_examples(confirmation: bool):
    action = "confirm" if confirmation else "preview"
    ref = {"operationId": "example-operation"}
    params = ref if confirmation else _ORG_JOIN.cases[0].params
    result = _ORG_JOIN.cases[0].result if confirmation else {
        **ref, "name": "Studio", "spaceId": _SYNTHETIC_SPACE_ID, "expiresAtMs": 4102444800000,
    }
    return MethodExampleSet(
        method="org.join." + action, empty_not_applicable="a checked invitation has one target",
        cases=(
            MethodExample("target", "success", "one checked invitation", params, result=result),
            MethodExample("missing", "invalid-params", "missing parameter", {},
                          error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "Missing parameter.")),
            MethodExample("expired", "domain-error", "the invitation is no longer active", params,
                          error=MethodExampleError("INVITE_INVALID", "Check the invitation again.")),
        ),
    )


def _mailbox_examples() -> tuple[MethodExampleSet, ...]:
    organization = {"org": 'group-12345678-1234-4234-8234-123456789abc'}
    org_id = "12345678-1234-4234-8234-123456789abc"
    public = {"issuer": "https://issuer.example.invalid", "mailboxId": "abcdefghijklmnopqrstuv",
              "authorityServerPublic": "nodekey:" + "01" * 32}
    locator = json.dumps({**public, "orgId": org_id}, sort_keys=True, separators=(",", ":")).encode()
    encoded = base64.urlsafe_b64encode(locator).rstrip(b"=")
    address = {"address": "mobe-org:v2:" + encoded.decode("ascii")}
    enabled = {**organization, "accept": True}
    disabled = {**organization, "accept": False}
    invalid = MethodExample("missing-fields", "invalid-params", "required input is missing", {},
                            error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "missing required fields"))
    closed = MethodExampleError(ipc_errors.ORG_REQUESTS_CLOSED, "membership requests are closed")
    return (
        MethodExampleSet("org.authority.configure", (
            MethodExample("automatic", "success", "the owner enables account authority admission",
                          {**organization, "policy": "same-account-auto"},
                          result={**organization, "policy": "same-account-auto", "authorities": ["node-a"]}),
            invalid,
            MethodExample("last", "domain-error", "the last remaining authority cannot be removed",
                          {**organization, "remove": "node-a"},
                          error=MethodExampleError("LAST_AUTHORITY_REFUSED", "appoint another authority first")),
        ), empty_not_applicable="a root retains an authority"),
        MethodExampleSet("org.address", (
            MethodExample("public-address", "success", "share the organization's mailbox address", organization,
                          result={**organization, **public, **address}),
            invalid, MethodExample("closed", "domain-error", "requests are disabled", organization, error=closed),
        ), empty_not_applicable="an enabled mailbox has a public address"),
        MethodExampleSet("org.request_policy.set", (
            MethodExample("enabled", "success", "the authority accepts requests", enabled, result=enabled),
            MethodExample("disabled", "success", "the authority closes membership requests", disabled, result=disabled),
            invalid, MethodExample("denied", "domain-error", "the principal lacks invitation permission", enabled,
                                   error=MethodExampleError("ORG_ACTION_NOT_AUTHORIZED", "permission denied")),
        ), empty_not_applicable="setting the policy returns its state"),
        MethodExampleSet("org.request", (
            MethodExample("joined", "success", "the approved device joined the same directory under its current name",
                          address, result={**_ORG_JOIN.cases[0].result, "org": 'group-12345678-1234-4234-8234-123456789abc', "spaceId": org_id}),
            invalid, MethodExample("pending", "domain-error", "use the same address to resume", address,
                                   error=MethodExampleError(ipc_errors.REQUEST_PENDING, "awaiting authority reply",
                                                            {"requestId": "AgICAgICAgICAgICAgICAg", "retryAfterMs": 5000})),
            MethodExample("wrong-space", "domain-error", "the opened invitation names a different directory",
                          address, error=MethodExampleError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED,
                                                            "invitation did not match the organization address")),
            MethodExample("closed", "domain-error", "the mailbox is closed", address, error=closed),
        ), empty_not_applicable="admission completes with the executed join steps"),
    )


_ORG_RENAME = MethodExampleSet(
    method="org.rename",
    empty_not_applicable="a rename returns the committed display name or a typed error",
    cases=(
        MethodExample(
            name="owner-renamed",
            kind="success",
            description="the directory metadata readback contains the trimmed Unicode name",
            params={"spaceId": "12345678-1234-4234-8234-123456789abc", "name": "  新名称 / group-acl  "},
            result={"spaceId": "12345678-1234-4234-8234-123456789abc", "name": "新名称 / group-acl"},
        ),
        MethodExample(
            name="extra-field-rejected",
            kind="invalid-params",
            description="the target is a space UUID, not a second org field",
            params={"spaceId": "12345678-1234-4234-8234-123456789abc", "name": "Name", "org": "group-old"},
            error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "unexpected parameter: org"),
        ),
        MethodExample(
            name="blank-name-rejected",
            kind="semantic-param-error",
            description="schema-valid whitespace is empty after trimming",
            params={"spaceId": "12345678-1234-4234-8234-123456789abc", "name": "  "},
            error=MethodExampleError(ipc_errors.INVALID_ARGUMENT, "name must not be empty"),
        ),
        MethodExample(
            name="member-cannot-rename",
            kind="domain-error",
            description="only the active bound directory owner may write orgName",
            params={"spaceId": "12345678-1234-4234-8234-123456789abc", "name": "Name"},
            error=MethodExampleError("ORG_ACTION_NOT_AUTHORIZED", "only the current owner of an active, bound organization may rename it"),
        ),
    ),
)


ORG_REQUEST_EXAMPLES: tuple[MethodExampleSet, ...] = (
    _ORG_CREATE,
    _ORG_RENAME,
    _ORG_LIST,
    _ORG_FETCH,
    _ORG_INVITE,
    _ORG_JOIN,
    _checked_examples(False),
    _checked_examples(True),
    *_mailbox_examples(),
)
