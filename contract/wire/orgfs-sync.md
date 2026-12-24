# OrgFS sync wire contract (protocol 3)

OrgFS nodes exchange the current state of a space, not a log. This contract
covers the four exchanges between nodes. `<prefix>` is the transport key
prefix. Design: `docs/design/orgfs-minimal-design-2026-11-25.md` §4.

There is no compatibility with the earlier journal protocol: its keys have no
subscriber and no supplier, and an announce without `"protocol": 3` is ignored.

| Exchange | Key | Kind | `schemaVersion` |
| --- | --- | --- | --- |
| Pull | `<prefix>/org/fs3/sync/<spaceId>/<node>` | query | 3 |
| Broadcast | `<prefix>/org/fs3/update/<spaceId>` | put / subscribe | 3 |
| Announce | `<prefix>/org/fs/announce/<node>` | put / subscribe | 1 |
| Blob | `<prefix>/org/fs/blob/<digest>` | query | 1 |

A node declares one handler for all its pulls (`<prefix>/org/fs3/sync/*/<node>`)
and one for all block requests (`<prefix>/org/fs/blob/*`). It subscribes to the
broadcasts of each space it holds by the exact key, so it never receives the
content of another space.

Pull and broadcast frames are JSON objects. A decoder validates the whole
frame before anything is applied, and refuses unknown top-level keys: the
version field is the extension point.

## Pull

Request, sent to one supplier node:

```json
{"schemaVersion": 3, "type": "sync", "spaceId": "<space>", "round": "<uuid>",
 "requester": {"node": "<node>", "author": "<principal>"},
 "vectors": {"meta": "<b64 state vector>", "tree": "<b64 state vector>",
             "doc-…": "<b64 state vector>"},
 "maxBytes": 1048576}
```

`vectors` always holds `meta` and `tree`, plus at most 128 content documents;
a document the requester does not hold carries an empty vector.

Reply:

```json
{"schemaVersion": 3, "type": "sync-reply", "spaceId": "<space>", "round": "<uuid>",
 "supplier": "<node>",
 "updates": [{"docId": "meta", "update": "<b64>", "vector": "<b64 state vector>"},
             {"docId": "doc-…", "blob": "<sha256>", "size": 123456,
              "vector": "<b64 state vector>"}],
 "vectors": {"meta": "<b64 state vector>", "tree": "<b64 state vector>"},
 "omitted": ["doc-…"]}
```

- For each requested document the supplier returns the update the requester
  lacks together with the supplier's current vector of that document. A
  document the requester already covers is not returned.
- An update larger than half the page budget is not inlined. The reply names
  a temporary blob (`blob`, `size`) that the requester fetches over the blob
  exchange and checks against the digest.
- Documents that did not fit are listed in `omitted`; the requester asks again.
- `vectors` are the supplier's `meta` and `tree` vectors. One round does not
  carry updates in both directions. A supplier that sees request vectors it
  does not cover starts its own pull from the requester.

Refusal:

```json
{"schemaVersion": 3, "type": "sync-error", "spaceId": "<space>", "round": "<uuid>",
 "supplier": "<node>", "code": "<code>", "message": "<text>"}
```

`round` is the empty string when the request could not be parsed. `spaceId` is
the space named in the key.

The codes of `sync-error` are `invalid-argument`, `no-holder-online`,
`unavailable`, `not-a-member` and `busy`; see [Refusals](#refusals).

Who is served:

| `requester.author` | Served |
| --- | --- |
| Current member of the space | Every requested document |
| Removed member (its member row remains, marked removed) | `meta` only, so it learns of its removal |
| Never a member | Nothing; `not-a-member` |

For a space of an organization, a node first checks the device against the
roster of that organization. A device that the roster marks removed is served
nothing (`not-a-member`) and is not a supplier: its updates are not applied and
a member does not send it a pull. A blob is checked by its digest, not by which
device answered: a chunk may come from any node, and bytes that do not match the
digest are dropped. Only a row marked removed counts.

A node applies a change of its roster to these checks within a few seconds.
While the roster cannot be read, the last removals it read stay in force. After
a restart these come from the roster stored on the device.

A device that is joining the space does not pull from a device that the roster
marks removed. An organization that uses the network of its parent is checked
against the roster of that network, which the invitation names.

Before the space is listed, the joining device looks its organization up again
and checks every device that sent content or broke off while it was asked. A
device that refused, was busy or does not hold the space does not count. When
one of them is marked removed, the join ends with `not-a-member` and
`supplierRemoved: true`; a join by invitation then asks the other devices
within its time limit.

A join by the space id alone is checked against the rosters this device holds.
It ends with `invalid-argument`, reason `org-join-required`, for an access
control space whose directory is not joined here, and for a directory whose
network is not known here when a device that answered is marked removed in one
of those rosters.

A closed organization marks every device removed, so this protocol serves its
former members nothing, including the `deleted` marker. A member that missed the
marker learns of the deletion from the closed roster, which stays readable to
former members. A device removed from an organization that is still open is not
told that the organization was deleted.

`requester.node` and `requester.author` are self-reported. These rules bind
unmodified nodes; they are not cryptographic isolation.

## Broadcast

After a local commit is durable, the node publishes one frame per changed
document:

```json
{"schemaVersion": 3, "type": "update", "spaceId": "<space>", "node": "<node>",
 "docId": "<doc>", "update": "<b64>", "vector": "<b64 state vector after the commit>"}
```

A frame that would exceed 2 MiB is sent without `update`; the other fields
stay. The same form is used while a device that the roster of the space's
organization marks removed is connected to the sending node. A receiver that
gets such a frame, or whose admission answers that a predecessor is missing,
pulls from `node`.

A receiver applies a broadcast only when the sending node belongs to a current
member. A receiver that is itself a removed member applies `meta` broadcasts
only. Broadcasts are not acknowledged and can be lost; pulls repair the loss.

## Announce

```json
{"schemaVersion": 1, "type": "orgfs-announce", "protocol": 3, "node": "<node>",
 "durable": true,
 "spaces": [{"spaceId": "<space>", "roles": ["member"], "mode": "rw"}]}
```

When the frame would exceed 2 MiB, each entry of `spaces` carries `spaceId`
only.

A node lists only the spaces it can serve now. Changes within one second are
combined into one announce. An empty list says that the node serves no space;
a receiver then forgets it as a holder of every space. A shorter list that is
not empty does not remove the node as a holder of the missing spaces.

## Blob

Request for one chunk of a binary content or of a temporary sync blob:

```json
{"schemaVersion": 1, "type": "orgfs-blob", "spaceId": "<space>", "digest": "<sha256>",
 "requester": {"node": "<node>", "author": "<principal>"},
 "offset": 0, "length": 768000}
```

`requester` is required. `offset` defaults to 0 and must be a multiple of
768000; `length` defaults to 768000 and may not exceed it.

Reply:

```json
{"schemaVersion": 1, "type": "orgfs-blob-chunk", "digest": "<sha256>",
 "offset": 0, "length": 768000, "total": 123456789, "data": "<b64>"}
```

A supplier answers only a requester whose author is a current member of
`spaceId`; any other requester gets an `orgfs-error` frame with code
`not-a-member`. The requester verifies the digest of the assembled bytes.

Refusal:

```json
{"schemaVersion": 1, "type": "orgfs-error", "code": "<code>", "message": "<text>",
 "details": {"nodeId": "<node>", "spaceId": "<space>"}}
```

`details` can hold more fields, and has no `spaceId` when the request could not
be parsed.

The codes of `orgfs-error` are `invalid-argument`, `unknown-space`,
`unavailable`, `not-a-member` and `busy`, and two more: `unknown-blob` (this
node lacks the block or the named space does not reference it) and
`out-of-range` (`offset` or `length` is not allowed, or lies outside the block).

## Refusals

A pull is refused with a `sync-error` frame and a block request with an
`orgfs-error` frame, never the other way round. The first row that applies
decides:

| State of the supplier | Pull | Block |
| --- | --- | --- |
| The request is malformed, or a pull names another space in its body than in its key | `invalid-argument` | `invalid-argument` |
| It does not hold the space, or has purged it | `no-holder-online` | `unknown-space` |
| It holds the space but cannot serve it now: not bound, joining, closing or being purged | `unavailable` | `unavailable` |
| The roster of the space's organization marks the requesting device as removed | `not-a-member` | `not-a-member` |
| The author was never a member | `not-a-member` | `not-a-member` |
| The author is a removed member | served, `meta` only | `not-a-member` |
| Two requests of this space are being answered, or one has taken more than 0.5 s | `busy` | `busy` |
| A block request needs a node lookup and cannot acquire its locks, or no reference was found and the nodes changed during the check | — | `busy` |
| Any failure while answering, or the space was removed meanwhile | `unavailable` | `unavailable` |

- Membership is checked before `busy`, against the member table of the space
  that the request names. A requester that is not a member cannot learn whether
  the space is busy.
- A refusal concerns one space. A requester keeps pulling other spaces from the
  same node. A requester treats a code it does not know the same way. No answer
  at all counts against the node, for every space.
- A pull says `no-holder-online` for a space that the supplier does not hold,
  because released versions keep waiting for a holder on that code only, when
  they join an organization. They count it against the node, as they count no
  answer. A newer requester counts it against that node for that space only,
  until an announce of the node lists the space.
- Released versions do not answer at all for a space they do not hold. A
  requester that shares only one of many spaces with such a node can therefore
  pause the node before it asks for the shared space, and may not sync it for
  a long time (#1850). The refusal solves this only when both nodes are new.
- `busy` and `unavailable` are temporary; the requester asks again later.
- A released version that joins an organization while its only holder answers
  `busy` does not ask again: its `org.join` does not declare `busy` and answers
  `DAEMON_ERROR`, and the user joins again. A newer requester waits for a busy
  holder; the join waits only when both nodes are new.
- A newer requester that joins also asks a device again when its pull answers
  `unavailable`: the owner of a new space answers so until its sync is open.
  When the wait ends it reports `unavailable` with reason `holder-not-ready`,
  and an organization join repeats that until its own limit. The answer does
  not say that the device is the owner or holds the space: a device that is
  itself joining answers the same, so such an answer never takes the first
  question away from another device. While a device answered so, the requester
  reads its candidates again before each new round and also asks the others,
  each of them briefly. Otherwise `no-holder-online`, `unknown-space` and
  silence are not asked again within one join.
- For a block request, which reaches every node, `unknown-space` and
  `unknown-blob` say nothing about other nodes. A chunk from any node wins over
  every refusal.
