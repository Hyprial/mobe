# org.create recovery contract

`org.create {name, spaceId, parent?}` is idempotent for one creator after any
completed OrgFS step. The caller generates a canonical UUID4 once for each
create intent. The directory key is `group-<spaceId>` and the public `name`
comes from directory metadata. A retry by the same owner on the same node with the same UUID
resumes the durable local create intent without overwriting a renamed `orgName`
and returns one directory space plus one bound ACL space. A different UUID with
the same name creates a different organization. A retry by another owner returns
`ORG_ACTION_NOT_AUTHORIZED` and performs no OrgFS write.

The daemon executes an admitted IPC request to completion before writing the
response. After a timeout or disconnect the outcome is unknown. Callers retry
with the same `spaceId`. If an unfinished creation stops after the directory
space exists, the daemon answers `SUBMIT_OUTCOME_UNKNOWN` with
`commitState: saved`; if storage cannot tell whether that space was written,
`commitState` is `unknown`. The message holds the original code and cause; an
error without its own code gives only its type and, for an operating system
error, its reason, never a local path, and the daemon log holds the full text.
The caller repeats with the same `spaceId`, `name` and `parent`. An error keeps
its own code when the organization was already complete before the request,
when it was deleted or left, when the creation is refused, when the arguments
are invalid or the parent is missing, and on an actor timeout. Once the directory space exists, creation writes
`directory/org.json` with `state: creating` before
creating the ACL space. It writes `state: active` only after all applicable
create steps have finished. The normal path includes tailnet initialization and
the device publication attempt; the isolated path includes only local creation.

`org.list` exposes lifecycle state. The method is now declared as a
daemon-request MethodSpec and the legacy router shadow mapping is removed; the
fields and classification below are unchanged except for the additive required
`name`. A row carries `name: null` until its replicated `orgName` metadata is
available; it may also carry `spaceId: null` or `role: null` when the source
cannot confirm them. Consumers must render an unknown state rather than invent
a name, space, or role. Only explicit `state: creating`
and `state: partial` markers classify an otherwise bound org as incomplete. A
missing marker or malformed marker uses the legacy classification: a space
with an `aclSpaceId` binding is `legacy-active`; an unbound space is `partial`.
Malformed means unparseable JSON, a parsed non-object, an object with absent or
null `state`, or an object with empty or non-string `state`. Explicit `active`
and `deleted` retain their normal meaning. Any other non-empty string state
fails closed as `partial`.

Aggregate `org.network` keeps unavailable orgs in the response and uses
`creating`, `partial`, or `policy-denied` in `unavailableOrgs[].reason`.
Every malformed marker and unknown explicit state appears in `dataProblems`.
Each object is exactly `{org, path, reason, value?}` and uses
`path: directory/org.json`. The complete lifecycle-marker reason set is
`invalid-json`, `invalid-object`, `missing-state`, `invalid-state`, and
`unknown-state`; `value` is present only for `unknown-state` and contains the
reported marker value. `contract/org-network/data-problem-reasons.json` pins
this set.

Classification order is: a genuinely missing marker -> legacy classification
without a data problem; unparseable JSON -> `invalid-json` plus legacy
classification; a parsed non-object -> `invalid-object` plus legacy
classification; absent or null `state` -> `missing-state` plus legacy
classification; empty or non-string `state` -> `invalid-state` plus legacy
classification; an unknown non-empty string state -> `unknown-state`,
`partial`, and its value in `dataProblems`; explicit `creating`/`partial` are
refused; explicit `deleted` keeps the dev behaviour. The daemon emits a warn
event for each observed data problem, and `mobe doctor` reports them as
`org-metadata`. `missing-acl-binding` remains an `org.repair` candidate reason,
but is not an `org.network` unavailable reason: the lifecycle classification
for that unbound space is `partial`.

The create result includes the committed display `name`, `tailnetInitialized`,
`published`, and the compatibility alias `devicePublished`.

`org.rename {spaceId, name}` changes only the directory space's replicated
`orgName` metadata and returns `{spaceId, name}` after readback. It is a
local-operator-only unary write with `retry=never`. The caller must be the
current owner of the exact active, bound `group-<spaceId>` directory; members,
administrators who are not the owner, unbound organizations, and deleted or
partial organizations cannot rename. Names are trimmed, nonempty Unicode
without control characters. Slashes, spaces, `group-` prefixes, and `-acl`
suffixes remain display text and never enter a path or stable identity. Invalid
input returns `INVALID_ARGUMENT`; a non-owner returns
`ORG_ACTION_NOT_AUTHORIZED`; an unknown target returns `unknown-space`; an
unavailable binding or mismatched readback returns `unavailable`. Actor timeout
keeps the declared unknown-outcome error and is never wrapped as success. On the normal path,
`tailnetInitialized` is `true` after membership initialization. Device
publication returns `true` on success and `false` when an attempted publication
fails; a failure makes `org create` emit `ok:false` and exit 1 without claiming
that publication succeeded. The completed org remains retryable and a
same-creator retry does not create another directory or ACL space.

With `MOBE_NETWORK_ISOLATED=1`, `org.create` completes only the local org,
directory space, ACL space, policy, and directory roots. It does not start the
forwarding supervisor, initialize a tailnet, or attempt device publication. The
result has `tailnetInitialized:false` and `published` / `devicePublished` set to
null, meaning not attempted rather than failed. The CLI emits `ok:true` and
exits 0. Lifecycle state `active` means local creation is complete, not that
cross-node networking is ready. `org.invite` and `org.join` still return
`MEMBERSHIP_NOT_INITIALIZED`. Repeating `org.create` after normal forwarding is
available initializes the missing tailnet without creating duplicate spaces.

`org.repair {org?, apply?}` inspects incomplete creations. The default is
`apply: false`. A repaired directory has a nullable `name` when no initial
name was recorded. The following example shows an inspection before repair.

```json
{
  "apply": false,
  "candidates": [
    {
      "org": "group-12345678-1234-4234-8234-123456789abc",
      "spaceId": "12345678-1234-4234-8234-123456789abc",
      "reason": "missing-acl-binding",
      "repairable": true
    }
  ],
  "repaired": []
}
```

Candidates are unique directory spaces whose ACL binding is missing, unknown,
or owner-mismatched, or whose bound ACL grant document or directory lifecycle
entry is missing. `repairable` is true only when the directory owner is the
current daemon owner and any durable intent belongs to this daemon node.

- `refused-acl-space` means the directory's bound ACL was refused at startup.
  Global repair reports it with `repairable: false`. Named repair returns
  `unavailable` with the refused ACL's `spaceId`.
- `acl-recovery-unavailable` means a directory has no usable ACL binding, a
  refused space could contain the ACL, and there is no durable intent that
  identifies a unique readable ACL. Both named and global repair report
  `repairable: false`.

With `apply: true`, each repairable candidate is resumed through `org.create`.
`repaired` contains those standard create results. Non-repairable candidates
are skipped without creating a repair intent. The command does not delete
spaces.

Login completion reports `ORG_STORAGE_UNAVAILABLE` if startup refused the
known default directory or its bound ACL, or if refused storage leaves the
account's default undecided. The message directs the user to repair the
storage and restart the daemon.
