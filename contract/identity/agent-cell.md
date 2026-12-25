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

The holder is the device whose readable registry lists the Agent ID. After deletion, only the cleanup record described below authorizes further
changes by that device.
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
the current document is safely stored.

## Organization exclusions and withdrawal

A holder publishes to active organizations except those listed for the Agent
in `OrgAgentExclusionStore`, keyed by directory space ID. Exclusion affects
only that space. It preserves the local cell and is reversible. A device
without the Agent reads verified copies without applying local exclusions.
Local registration and messaging remain available when settings cannot be read
or landing is incomplete. The runtime defers adoption, withdrawal, repair and
publication while settings are unreadable or the carried exclusions file remains
in place, even for an empty list. Changing an exclusion wakes the runtime.

The holder withdraws verified copies in both layouts. It records the pending
path, node and version locally before replacing the body with `{}` using that
version. It saves the resulting version and uses it for ordinary `remove` by
node ID. A version mismatch returns `stale-write` and requires verification
again. Success or confirmed absence drops the copy record, then the pending
withdrawal. Pending withdrawals survive restart and take priority over repair
and recreation. Unreadable settings or a transient read error keep the record.

On resumption the holder checks the recorded node at its original path and
uses its current version. A moved node or a document with another author is
left alone. For a sole-writer `{}`, the holder finishes conditional removal
even after cancellation and recreates an active copy on a later pass. For a
nonblank document, the holder withdraws only a verified copy that is still
excluded. If the exclusion was cancelled before blanking, a peer restored a
live document in an active space, or the document cannot be verified, the
holder leaves the document intact. In each of these cases it drops the copy
record before clearing the pending withdrawal and waits until the next pass
to reconsider that Agent in that space.

All devices of one owner share the document path, so the node may belong to
another device once the Agent moves there. The membership read at the start
of a pass does not authorize a full write, a repair or a withdrawal step.
After it knows the version it will use, the device asks the registry again
whether it still holds the Agent. A pending local revision alone gives no authority to clean up a deleted Agent.

For a full write the device asks immediately before the document write: an
update and a conflict correction once the version they replace is known, a
first write once the path is known to be empty. A first write also asks
before it creates the writer's directory. Repair asks again before each
blank, removal, move or directory change. A withdrawal asks before it
records a pending withdrawal, before the blank, before the removal, before it
drops the copy record, and once more after the last settings read, before it
marks the cell for recreation or clears the pending withdrawal.

For ordinary publication, if the Agent has left this device or the registry cannot be read,
none of these steps writes, moves or removes a cell document. The device
records no copy and no new withdrawal, keeps the cell dirty, and keeps an
existing pending withdrawal and copy record unchanged. It continues on a pass
in which the registry confirms it again. A device that lost the Agent and got
it back within one pass is confirmed. Conditional writes and removals then
protect the target version another device wrote in between.

Repair removes a blank using the version returned by blanking and a legacy
copy using the version it compared. If blanking a foreign document fails
with `invalid-argument`, repair checks the holder again and may remove only
that document's originally listed version. For duplicates it ranks content read
with its version, rechecks the remaining versions before each removal and
keeps the highest-ranked document. A change it detects stops that repair
until a later pass. Storage checks the removal target atomically. It cannot
check every sibling in the same operation. A failed document read, including
a reread after a stale write, defers only that Agent in that space. A failed
space listing defers the space for the pass.

A holder or version check that stops repair before its first mutation lets
it retry on the next pass. Once repair sends a write or removal, or encounters
a storage or decoding error, it retains the growing retry delay even if the
repair did not finish.

A move of an owner directory requires confirmation for each Agent document
it contains. Shared directory work requires a confirmed holder from the
repair pass. Repair lists a spare directory to check that it is empty before
conditional removal. A child arriving afterwards does not change the parent
version. Storage enforces emptiness for shared directories, but an owner
directory can still lose a child in this interval. Even an emptiness check
inside the removal could not see a document created concurrently on another
replica. The holder republishes a live Agent's lost document within one
pass. A finished retirement record is not published again.

A sole path writer's `{}` means withdrawn. Readers omit it without reporting
a rejection or making the directory partial. It cannot establish retirement.
If the journal is missing, the holder records the blank and finishes its
conditional removal before recreating an active copy on a later pass.
Mixed authors and other malformed content remain subject to verification.
Excluded spaces retain unverified documents untouched. An excluded space
requires no full write, regardless of the document there. A pending
withdrawal or an unavailable space or Agent in that pass blocks completion
for that space. The scan decides which verified copies to withdraw.

A pass may skip work based on its settings snapshot. Adoption, conflict
correction, repair and old-layout removal require a fresh check outside the
runtime lock. The holder also checks immediately before and after a full write. If an
exclusion arrives during the write, the holder starts withdrawal in the same
pass without acknowledging the revision. After an interruption the next pass
rediscovers the excluded copy. Other devices see the change after sync.
Withdrawal cannot erase copies already saved by a reader.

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

The registry writes `agent-cell-cleanup:<agentId>` in `lifecycle_resources`
when it deletes or rekeys an Agent, in the same transaction. The active row
has its own resource token and a private payload with `agentId`, `owner`,
`machine`, `entityToken`, `reason` and `recordedAtMs` (UTC milliseconds).
The token and reason stay local. This row grants no addressing or recovery
rights. Registering that ID again clears the record atomically. An existing
registration wins, even when a restored database contains both rows.
A missing registration alone never authorizes cleanup. When the same
incarnation returns, for example after a compensated removal, the device
publishes the live cell again: over its own retirement document with a
higher revision and the remembered version, or as a new document after a
withdrawal.

For `destroyed` (IPC or PAC), replace each verified current document in an
included space with a `mobe-cell/v1` envelope. Keep the ID, kind, authority,
scope and binding. Increase `revision`, set `updatedAtMs` and `retired: true`,
empty the name and members, reset permissions and keep only `agent.device`
in `params`. Readers still accept older retirement envelopes with more data.
The device never creates a missing retirement document, including on repair
or after joining another organization. A settled destroy records `destroyed`
only when a stored destroy plan carries the same entity token; without one it
records `landing-rolled-back`.

Withdraw legacy copies and copies in excluded spaces with the two steps
above. `moved`, `landing-rolled-back`, `changed-id` and `unknown` (including
an older lifecycle operation without a reason) always use withdrawal.
Before each mutation check the exact record, the token-derived Agent ID,
absence from the live registry, the owner, local device and publication
policy. Use the verified document's node and version. After blanking, the
pending withdrawal identifies the node and path and the removal uses the
blank's version. A mismatch defers that item. Other Agents and spaces can
continue. Reopening the home retries outstanding work. Keep the local cell
and the original cleanup record after publication. Publication and retries
do not restart the retention interval defined in [section 2.4](../../docs/design/org-agent-list-from-cells-2026-12-21.md).

Every cleanup record is kept for 30 days from `recordedAtMs`, compared with
the registry clock that wrote it. The reason only decides when the document
is withdrawn: at once for the other reasons, after the 30 days for
`destroyed`, with the same two steps and checks. A `recordedAtMs` that is
missing, not an integer, zero, negative or ahead of the clock never expires.
Clock jumps are not detected. A clock that runs ahead only withdraws early.

After the 30 days the record is finished in a pass that withdrew nothing and
found all of the following: no pending withdrawal for the Agent, every
organization space listed and read without an error or a deferral, no document
of this device for the Agent in them in either layout, and no remembered copy
in a space that is not listed now. An organization this device left and a
space its storage refuses to open are not listed, so their remembered copies
keep the record until the space is back. A verified document of another device
does not count. An unverified or undecodable document at the Agent's path is
left in place and keeps the record. So is a verified document whose
`agent.device` is missing, empty or not a string. A space that holds a
document of this device together with one of another device keeps both, and
the record. A space joined later receives nothing and does not delay the
record.

The device then deletes the local cell together with its remembered copies,
and after that the exact record, each only while the registry still does not
list the Agent. It deletes the local cell only when its `agent.device` is this
device. A cell that names another device is a living Agent there and stays.
A crash between the steps leaves the record, and the next pass continues.
No other device deletes the record or the retirement document. When this
device does not return, both stay.

The registry deletes the record in one write transaction. Inside it the
stored record must equal the one the pass read, its 30 days must be over on
the registry clock, and the Agent must not be registered. This is the only
registry write that is not an Agent command. Neither of the two steps waits
for the registry: when its lock is held, or another process is writing the
database, the cell or the record stays, nothing is reported, and the next
pass continues. A registration of the same Agent that runs at the same time
always wins: the Agent and its cell stay, and a record written by a later
removal is never deleted in place of the earlier one.

Once the record is gone, this device treats the Agent like one it never
held. A replica that still has the earlier document merges into the removal
and lists nobody. A change made to that document offline either disappears
with it or leaves an undecodable document, which no reader lists; this
device reports it once and leaves it in place. Another device of the same
account that never read the retirement keeps the living cell in its own
cache and writes nothing. A document that a release without these rules
writes again is a live document: every reader lists it, this device adopts
it like a document of another device, and no record remains to withdraw it
([section 2.4](../../docs/design/org-agent-list-from-cells-2026-12-21.md), last paragraph).

While a current cleanup record exists for an Agent that the registry does not
list, this device adopts only a verified document whose `agent.device` is a
non-empty string naming another device. It never adopts its own document, an
unverified one or one without such a device, in either layout and whenever in
the pass the document arrives. If the records cannot be read in a pass, the
device adopts no document of an Agent it does not hold in that pass. A record
that cannot be checked holds back only its own Agent. A registered Agent is
held again and the earlier record does not block it.

## Leaving an organization

Before a device writes its own leave request, it withdraws its Agent documents
from that organization's directory space, with the two steps above. The one
broadcast of the leave request carries both. This happens once per attempt and
only while the leave request is not yet recorded as written. It is best effort:
no failure here delays, changes or prevents the leave, and the receipt is the
same. Being removed by the owner, and leaving an organization its owner
deleted, withdraw nothing. What stays is hidden by the readers' member table.

The device withdraws a document only when it is verified, has this account as
its authority and one of the following holds, asked again under the runtime
lock before each of the two steps. The registry lists the Agent on this device
now and the document's `agent.device` equals the one in the local cell, which
is not retired. Or a current cleanup record exists for the Agent and the
document's `agent.device` equals the record's `machine`; the record stays.
Both layouts count. A pending
withdrawal in that space is finished under the same rule. The device leaves in
place every document of another device of the account or of another member,
every unverified document, a `{}` it has no pending withdrawal for, and the
organization and user cells.

One limit of five seconds covers the whole step: waiting for a running pass,
the listing, the reads, every question to the registry and every write. It is
checked between documents, so only a storage call already sent can exceed it.
At the limit the device stops, logs one event and leaves.

Nothing in this step waits for the registry lock: not the list of cleanup
records, not the check of one record and not the question whether an Agent is
registered. While the registry is busy, the device asks again after a short
pause, never under the runtime lock, until the limit: for the list, for each
record whose Agent has a document or a pending withdrawal in the space, and
before the first step of a document. It asks about no other record. Without
the list inside the limit it withdraws nothing. Inside a withdrawal that has
begun it does not ask a second time: the documents of that Agent stay and the
others continue. Until
the first pass after a start has read which Agents are registered, no cleanup
record can be checked; a record whose Agent has a document or a pending
withdrawal in the space is then kept and counted. The event names one reason,
the first that applies of `registry-busy`, `time-limit`, `membership-unknown`
and `storage`; `busy` says that the running pass did not end within the limit.

A storage error on the documents of one Agent, or a deferred read of them,
keeps the documents of that Agent and the others continue. A withdrawal that
began and did not finish counts its Agent as kept in the event. A listing that
fails and any other error end the step, are logged once and the device leaves.

While the device leaves, it keeps the space ID in memory. It enters it before
the first withdrawal, under the runtime lock, and once more when the running
pass has ended, because a pass that read its list of spaces just before may
have forgotten it. From then on no pass reads, publishes,
repairs, retires or withdraws an Agent document in that space, and it records
no warning, conflict or delay for it. While any space ID is kept, no pass
deletes an expired cleanup record. A pass that was past its last check
finishes that one write; the leave waits for the pass to end and withdraws that
document too. The runtime lock is never held across a storage call. If the
pass does not end within the limit, nothing is withdrawn.

The device forgets the space ID when writing the leave request raises, so the
next pass publishes there again; after it discarded its local copies and
recorded the organization as left, on the first attempt or a resumed one; and
in any pass that no longer finds the space listed, for example after the owner
deleted the organization. In every other case it keeps the space ID, so
nothing is published there until the resume or a restart. That is a written
leave request whose local copies are not yet discarded, and a leave request
that was not written because the device is no longer a member there while its
local copies could not be discarded.

After leaving, the remembered copy of each withdrawn document is gone. The
remembered copy of a document that stayed remains and keeps its cleanup record
until the space is back, as described under Retirement. After joining again the
device publishes its living Agents there; a destroyed Agent gets no document.

Known limits. A document that names this device but has neither a registered
Agent nor a current cleanup record, as after a restore from an old backup,
stays. A document that still carries an earlier name of this machine while the
local cell or the record carries another stays. The space ID is not stored: in
the passes between a restart and the resumed leave the device may publish
again, and a resume that finds the leave request recorded as written does not
withdraw a second time. Between a start and the end of its first pass the
device withdraws no document of a destroyed Agent, because no record can be
checked yet; the event says so. An Agent that was registered again keeps its
document while its local cell is still retired, until the next pass. If the
cell runtime could not be composed at start, which is logged then, a leave
withdraws nothing and logs nothing more.
