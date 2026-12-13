"""Pure synthetic management values; no runtime, configuration or credential reads.

Receipt digests below are fixed values
for the synthetic nodekey:333… and nodekey:444… identities, independently
compared with RemovalJournal in the producer tests.
"""


def removal_receipt(user: str | None) -> dict[str, object]:
    owner = "alice" if user is None else "alex"
    device = "node-1" if user is None else "node-alex"
    return {
        "operationId": "00000000000000000000000000000001",
        "tailnetId": "space-mobe-dev",
        "owner": owner,
        "deviceIds": [device],
        "expectedRevision": 3,
        "authorityDeviceId": "node-authority",
        "role": "member" if user is None else "authority",
        "phase": "pending-confirmation",
        "reason": "operator-removal",
        "confirmed": False,
        "targetIdentityDigests": {device: _IDENTITY_DIGESTS[owner]},
        "targetKeyDigests": _KEY_DIGESTS,
    }


def delete_preview() -> dict[str, object]:
    return {
        "org": "group-mobe-dev",
        "spaceId": "space-mobe-dev",
        "operationId": "00000000000000000000000000000002",
        "phase": "pending-confirmation",
        "deviceIds": ["node-1"],
        "confirmed": False,
        "irreversible": True,
        "migrationDoc": "docs/guides/migration-oc7-org-lifecycle.md",
        "expectedRevision": 3,
        "authorityDeviceId": "node-authority",
        "orgfsMarked": False,
        "tailnetPhase": None,
        "tailnetClosed": False,
        "tailnetForgotten": False,
    }


def delete_complete() -> dict[str, object]:
    return {
        "org": "group-mobe-dev",
        "spaceId": "space-mobe-dev",
        "operationId": "00000000000000000000000000000002",
        "phase": "complete",
        "deviceIds": ["node-1"],
        "confirmed": True,
        "irreversible": True,
        "migrationDoc": "docs/guides/migration-oc7-org-lifecycle.md",
        "expectedRevision": 3,
        "authorityDeviceId": "node-authority",
        "orgfsMarked": True,
        "tailnetPhase": "shutdown",
        "tailnetClosed": True,
        "tailnetForgotten": False,
        "deletedRecord": "/home/alice/.mobe/state/org/deleted-orgs/group-mobe-dev.json",
    }


_IDENTITY_DIGESTS = {
    "alice": "ff0c09a66b307adf9ec40813a6e4c8d67836af263c12da35b6096ec152dfe2a2",
    "alex": "39dc5614918a3ca7b85bc3374a1350ca5f5f04fef5f3b412769bfee2ce45c553",
}
_KEY_DIGESTS = [
    "35d8856a0dad8d8bef23ca0d9d9c83b1172c3eb5002ed169d22cf1045339e263",
    "6c3e7d35f1eb9c2a438420045de6c6aa636cceb6ad52e7ca4df3af0d9816d88f",
]
