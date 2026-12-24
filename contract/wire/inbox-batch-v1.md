# Coalesced inbox batch contract (`inbox-batch-v1`)

Status: additive. Existing `message.pending.list`, `message.pending.wait`,
`message.read_body`, `message.reply`, `message.ack`, `message.settle_hint` and
`message.status` request/response keys are unchanged. This document registers
one new IPC method, its request/response keys, the worker-channel exposure, the
`inbox-batch-v1` rendering format, and the notice-consumption change it
requires.

The existing `message.status` remains the same IPC projection; its catalog
binding does not change the batch or delivery-status response keys.

Design: `docs/design/inbox-batch-delivery-2026-10-22.md`.

## Method

`message.pending.batch` — one coalesced, full-body snapshot of the rows the
authenticated caller currently has pending.

- Exposed on the normal IPC allow-list and the bound worker-channel allow-list
  (`kernel.impl.contracts.channels.worker_channel`).
- Identity is the same boundary as `message.pending.list`: the caller's actor
  claim plus its session fence, or the local operator, or an adapter/channel
  identity. A cursor minted for another actor is `CALLER_NOT_AUTHORIZED`.
- It is a consuming **read**, not an acknowledgement: admitted rows receive the
  one-way fetched stamp and fetch receipts. `message.reply` and `message.ack`
  stay per `messageId`, and a transport failure after the call retains every
  message.

## Request keys

Exactly these optional keys in addition to the existing identity fields
(`actor`/`from`, `sessionRef`, `onBehalfOf` as admitted by the caller
boundary):

| key | meaning |
| --- | --- |
| `cursor` | replay one exact frozen snapshot (opaque token) |
| `afterCursor` | capture the successor of a previously consumed snapshot |

`cursor` and `afterCursor` are mutually exclusive; supplying both is
`INVALID_ARGUMENT`. A first capture supplies neither, and no exclusion list is
accepted: the signed predecessor cursor is the only successor boundary, so no
item-count exclusion cap can strand new work behind a larger unsettled
predecessor. A malformed, oversized, unsupported or
ancestry-inconsistent cursor is `INVALID_ARGUMENT`.

## Response keys

Schema version 1. The key set is fixed.

```json
{
  "ok": true,
  "schemaVersion": 1,
  "format": "inbox-batch-v1",
  "cursor": "<opaque>",
  "daemonEpoch": "<epoch>",
  "actor": "agent:owner:machine:name",
  "itemCount": 2,
  "totalBodyBytes": 1234,
  "inlineLimitBytes": 16384,
  "items": [
    {
      "messageId": "m1",
      "deliveryId": "m1",
      "conversationId": "c1",
      "from": "user:owner",
      "to": "agent:owner:machine:name",
      "intent": "request",
      "kind": "message",
      "createdAtMs": 1790000000000,
      "summary": "Please review",
      "body": "full body",
      "bodyBytes": 9,
      "origin": {},
      "class": "human",
      "expectedAction": "reply"
    }
  ],
  "delivery": {
    "mode": "inline",
    "text": "<the only connector injection text>",
    "spillPath": null,
    "spillBytes": null,
    "spillSha256": null
  }
}
```

- `messageId` and `deliveryId` remain identical; `deliveryId` is the per-id
  settlement identity, never the batch identity.
- `items[].class` is one of `human`, `request`, `workflow`, `system`.
  `items[].expectedAction` is `reply` for an ordinary or human request and
  for a human group follow-up that both quotes and mentions the receiving
  agent. A follow-up keeps `intent: "reply"` to describe the quote relationship.
  Other replies, including agent-authored group replies, retain `ack`.
  Notices always use `ack`. Action guidance never sends or settles a message.
- `items[].origin` is the provenance block `message.pending.list` returns,
  published in the declared shape only: `via`, `chatKind` (`dm`/`group`),
  `provider`, `platformMessageId`, `platformCreatedAt`, `onBehalfOf`,
  `mechanism` and `sender` (`kind`, `platformId`, `displayName`). A stored
  field the shape does not declare, or one whose value is unusable, is left
  out of the published view, and a `sender` without a `platformId` is left out
  whole; storage is not rewritten and a stored origin never fails the read. An
  origin with nothing left reads as the bare `via` of its sender. The item and its corresponding `delivery.text` block are projected
  from one origin-enriched immutable snapshot, so JSON and text cannot describe
  different provenance. An origin sender is rendered as
  `<displayName or platformId> (via <from>, account <platformId>)`, the same
  for every adapter kind, in both inline text and spill files (and in scalar
  delivery prompts); it makes no claim about who the person is and grants no
  owner authority. An item without a recorded origin reads
  `origin: (unrecorded)`.
- An item whose `conversationId` is a group id (`g.` prefix) gains one trusted
  text line in its header block, starting `group:`, after the origin lines. It
  names the group conversation id (the only interpolated value, set by the
  daemon), says that `harness_reply` answers in the group and not to the author
  alone, and points at the `harness_read` tool with that `conversationId`
  (the `conversations.history` request) for earlier messages. The JSON item keys are unchanged; direct items render
  exactly as before. For a human follow-up to the mentioned agent, the full
  rendering includes the quoted group message ID and excerpt inside the
  untrusted data block. They do not replace the delivery ID or change `body`
  or `bodyBytes`. Only the current delivery's `messageId` is used for settlement.
- Inline mode: `delivery.mode == "inline"`, `delivery.text` is the complete
  rendering, and every `items[].body` is the full body.
- Spill mode (`delivery.text` exceeds `inlineLimitBytes`): `delivery.mode ==
  "spill"`, every `items[].body` is `null`, and `spillPath`, `spillBytes`,
  `spillSha256` are populated. The injection contains per-item headers,
  summaries, body byte counts and the one absolute path; never a body prefix
  and never a truncation claim.
- Empty snapshot: `itemCount: 0`, `items: []`, `delivery.text: ""`. Connectors
  do not inject an empty batch.
- `inlineLimitBytes` is the daemon's configured aggregate budget
  (`MOBE_INBOX_BATCH_INLINE_BYTES`, 1024..1048576, default 16384; an invalid
  value is a startup configuration error). `daemonEpoch` is diagnostics only
  and is not part of cursor identity.
- If the rendering needs a spill file and no private actor state root is
  available, the call is refused with `INBOX_BATCH_SPILL_UNAVAILABLE`; it never
  falls back to a shared directory or an unbounded inline payload.

## Snapshot and cursor rules

The cursor is opaque: canonical JSON encoded as URL-safe base64 and MACed with
the installation's persistent, domain-separated inbox identity
(`mobe/inbox-batch/v1`). It carries the actor digest, both source
high-waters, the shared capture arrival ordinal, the exact ordered admitted
members, the exact deferred (unavailable at capture time, e.g. held by another acquirer) members, and — for a successor — the
predecessor's digest. It is self-contained, is not a second durable store, and
creates no batch ledger.

- Replay (`cursor`) reads only that member vector, in cursor order, and may
  only subtract members that became terminal (`replied`, `acked`, expired,
  withdrawn, otherwise settled). A held/nonmember row can never join an old
  cursor on replay.
- A successor (`afterCursor`) admits the predecessor's still-deferred rows plus
  rows above the predecessor's capture ordinal, and never repeats a predecessor
  member, regardless of how many members the predecessor had.
- Before any member settles, a retry returns byte-identical ordered items,
  rendering text, cursor and spill path.
- Neither rendering, spilling, retrying nor replaying acknowledges anything.

## Ordering

Class first (`human`, ordinary request, workflow, system), then the durable
arrival ordinal allocated by one durable authority sequence shared by inbox
rows and real system notices; FIFO within a class. An ordinal is never reused
after settlement, deletion, or daemon restart. Cursor replay matches the full
`(source, messageId, arrivalOrdinal)` identity, so a newer row that reuses a
message ID cannot replace an old cursor member. Sender-controlled `createdAtMs`
is displayed metadata and never used for selection or ordering.

## Notice consumption change (breaking for readers of `drain`)

`message.pending.list` and `message.pending.wait` no longer drain
`system_notices`. Both are doorbells: repeated calls return the same notice
until its explicit per-id acknowledgement, and `message.pending.batch` stamps a
notice fetched without deleting it. This is required so a doorbell poll cannot
delete a notice before the batch snapshot includes it.

A notice is acknowledged by `message.ack` with its `messageId`: after ordinary
inbox aliases fail, the daemon removes that one notice from the caller's own
notice rows (`dismiss_system_notice`, recipient-scoped). One id, one recipient,
no drain, no other message moved. The old drain helper is not called by any
connector, CLI observation or batch path.

## Connectors

Every connector consumes `delivery.text` byte for byte at its own injection
edge and never re-renders: Claude Code MCP channel wake and `harness_read`,
DSH, pi interactive attach, pi mobe, the managed worker MCP
and `harness_read`. `mobe message batch` emits the same text (human output) or
exactly one response object (`--json`). Mechanism/Python-worker hook frames stay
scalar by contract and are not concatenated with model text.
