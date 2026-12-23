# Agent cell document

An Agent cell uses the `mobe-cell/v1` envelope. Each organization stores it at
`cells/agent/<owner>/<cellId>.json`. `<owner>` is the username of the OrgFS
writer `user:<owner>`. The path rules, verified authors and local account
binding must agree with the document authority. Readers rederive `cellId`
from `subject_cell_id("agent", agentId)` and check the filename.

| Fields | Meaning |
| --- | --- |
| `schema`, `kind` | `mobe-cell/v1` and `agent` |
| `cellId`, `binding` | Stable cell ID and `{"type":"subject","value":"<agentId>"}` with the registry's `a.` ID |
| `authority`, `scope` | Account authority and `{"kind":"org","org":null}` for a registered Agent |
| `name`, `members`, `permissions`, `params` | Display name, member records including the harness when attached, permissions and shared parameters |
| `revision`, `updatedAtMs`, `retired` | Revision, update time in milliseconds and retirement flag |

The daemon owns `params["agent.device"]`. Registration copies `machine` from
the Agent registry record and repairs a missing or mismatched device in an
existing cell while preserving owner settings. A machine rename leaves the
subject ID unchanged.

`agent.cell.update` leaves `params` unchanged when omitted. A supplied object
replaces the whole map. If the record has a machine, callers may omit
`agent.device`, supply the registered machine, or repeat the value stored
at `expectedRevision`. The daemon uses the registered machine in all three
cases, correcting any outdated value in the same write as the edit. If the
stored map lacks the key, only omission or the registered machine is accepted.
Any other value fails with `INVALID_ARGUMENT` before any write. This rule
applies before the user Agent's adapter checks. Without a registered machine,
the supplied map follows the usual cell rules.

## Writer and readers

The holder is the device whose readable registry lists the Agent ID. A device
can also finish writing a pending local retirement after the entry disappears.
A registry read failure suspends Agent cell writes and adoption for that pass.
Create, update and retire requests check live membership. The registrar retries
`registry-unavailable` as a deferred registration.

Other devices of the same account can adopt verified current documents,
including retirement. They accept higher revisions and resolve equal revisions
in favor of the remote copy if the local cache is dirty or the remote copy
ranks higher. They never write, repair or delete Agent documents.

A holder with no local cell may adopt a verified live document. A retired
copy alone leaves the holder free to create revision one. The correction
then exceeds the observed retirement revision. For the legacy path
`cells/agent/<cellId>.json`, the holder preserves existing local content,
migrates a verified live first copy and removes the old document only after
the current document is safely stored. An empty object `{}` is invalid cell
data and cannot establish retirement.

## Conflicts and recovery

Equal content preserves the greater revision and timestamp without a conflict.
For a different verified document of the same authority the holder keeps local
content at `max(localRevision, observedRevision + 1)`. It commits the dirty
cell before recording the observed node and version, warns once and attempts
the write immediately. A stale write permits one such correction and retry.

Each attempted correction starts a wait for that cell and organization,
starting at five seconds and doubling to ten minutes. During the wait, newer
local edits remain durable and differing copies remain unacknowledged. Other
organizations can still receive the latest revision. Twenty minutes without
a differing copy resets the delay. Waits and per-organization write suppression
live in memory. Restart can repeat a write but retains the committed cell.

## Retirement

The current runtime writes a regular versioned envelope with `retired` set to
`true`. Readers must tolerate existing members and parameters on that record.
The compact retirement record planned in [the design, section 2.4](../../docs/design/org-agent-list-from-cells-2026-12-21.md)
retains identity, revision and `agent.device`, clears members and removes the
other parameters. Compaction belongs to the later retirement change.
