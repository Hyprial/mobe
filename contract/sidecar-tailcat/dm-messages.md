# Direct messages between users

An authenticated operator addresses the other participant by canonical UID.
The daemon resolves both bound UIDs in the current authority view of one
organization. It chooses one verified peer device, stores the route digest on
the existing outbox row and records the sender copy. The display name is never
a routing key. With no common verified route, the send fails with
`TARGET_UNRESOLVED`. Existing agent delivery and local owner copies have
separate admission rules.

For a user message, the choice prefers the device that last wrote in that
conversation if its daemon is announced online, then any other online device.
When none is known to be online, it prefers the device that last wrote. Within
each step the order is stable by space and device ID. Presence only orders
verified devices; it never admits one, and a failed presence read counts as
"none online". The choice is made once, when the message is accepted: if that
device then goes offline, the message waits for it. A reply to a specific
message still returns to the device that sent it.

The immediate result is local custody (`accepted`, `queued`). The existing
delivery worker handles network attempts. Retries use the same message ID.
The stored binding names the organization directory, the network and, for both
ends, the UID, device ID, both keys and the two seat timestamps. It names no
roster revision: a change to any other device or directory row moves the
revision and must not strand a queued message. Every attempt still verifies
the current roster on both ends and seals under its current revision. While
either end cannot verify the other, the message stays queued. A different
organization, network, device, key or seat never receives it. The authority
refuses a removed device ID, so a device that joins again has a new one.
If an account's device were readmitted under its old ID, keys and seat, it
would receive what was queued before its removal, within the hold window.
A message still queued at the end of the hold window is reported to the
sender as `expired`.
A changed binding cannot redirect queued content. Replaying an operation
with different content or conversation is refused.

Rows stored by earlier builds carry a binding that includes both revisions.
It is still accepted while those revisions are current, also when a retry
asks for the receipt of a message that an earlier build already stored.
After a change such a row is not delivered and ends as `expired`. The binding
is local to each end and never crosses the connection, so builds with either
form exchange messages. The initiator
and recipient each keep their own private conversation document. The two
ends derive the same default conversation from the UID pair. Their local
record IDs can differ.

## An Agent initiating a conversation

An authenticated local Agent may address another account's canonical UID
without an existing conversation or an earlier inbound message. The request
uses the same verified organization, pinned outbox and authenticated receipt
as a user direct message. Both daemons must find exactly one published Agent
with that ID in the selected organization. Its canonical URI must match the
owner and device of the sending seat. The sender also checks its live local
registration. A retired name, ambiguous publication or missing evidence
cannot select an external delivery target.

This body begins with the ASCII bytes `mobe-agent-dm/v1` and a single LF,
followed immediately by the canonical delivery frame. The size limit includes
the prefix. The v8 seal still binds two different UIDs. Its sender UID is
the holder of the sending device, while the frame's author is the verified
Agent. The digest covers the complete prefixed body. Only durable requests
with a summary, message, topic, optional posted block and a session or daemon
origin are valid. The frame ID is UUIDv5 in the URL namespace over
`mobe:dm:<author>:<operation>:<recipient>:<index>`. The recipient checks
the target and index suffix and recomputes the ID. The sender's route pin
and the receiver's route and body digests are local custody evidence.

A plain frame continues to require literal UID address equality at both
ends. An old peer cannot decode a prefixed body as a user message. A reply
to an inbound question still follows the original question's return path.
No generic status report authorizes retirement of the new outbox row.

## Transport

The query key is `mobe/v1/dm/<encoded device ID>`, using the normal KeySpace
identity encoding. Query and response use the same four JSON string fields.

| Field | Meaning |
| --- | --- |
| spaceId | Organization directory space |
| deviceId | Sending device of this frame |
| revision | Exact opaque revision of the authority publication |
| ciphertext | Unpadded base64url output from the sidecar |

Only the routing hints are visible. The application checks them against
the current roster and passes both devices' pinned keys and the current
versions to the sidecar. It does not accept the frame's fields as proof.
The unprefixed body is the UTF-8 encoding of the existing deterministic
`mobe-delivery-frame/v1` message with the originating device filled in.
The decoded body limit is 737280 bytes. A user direct message is a durable
request or reply. The envelope's two canonical UID addresses, originating
device, message ID, conversation ID and byte digest must match the opened
binding. A group identifier cannot select this path. The recipient rejects
bodies older than the default hold window and allows up to one minute of
forward clock skew.

The receiver checks the binding again, commits the original to the local
durable inbox and then seals an empty receipt under the receipt purpose
with the original binding. Its inbox idempotency key includes the body
and route digests. Duplicate delivery can confirm the same stored identity and digest.
A replay with a different author, device, conversation or body cannot
confirm it. A lost receipt leaves the sender's row queued. Only a receipt
authenticated for the complete original binding under a still-current
authority view can retire it. Generic inbox frames, mailbox custody,
plain fetch acknowledgements and unsigned status reports cannot complete
a direct user delivery. No adapter push is attempted.

Details of the internal v8 operations are in the dm-roster and dm-seal
contracts. These operations do not add daemon request methods.

### Reply to the same user's requesting device

A second device bound to the same user can receive an Agent's reply to a request
originating there. The devices must share an active verified organization route.
The Agent's host checks the retained request, the reply's local sender copy and
the published Agent identity. Before disclosing the reply body it challenges
the other device to match the original sender copy, including its content hash,
conversation and participants. The reply is committed once under its original
message ID. The user may have written the reply for the Agent on its host;
`origin` is then `operator` with `onBehalfOf` naming that same Agent, and a
device from before this rule refuses it. The acknowledgement binds the commit to the current encrypted
exchange. An offline peer or an unconfirmed exchange can be retried within
the existing retention window. A local commit alone acknowledges local storage.

This exchange grants access to that specific reply. Receiving unsolicited
messages or conversation history on another device requires separate authority.

### History between approved devices of the same user

A reply grant cannot authorize a history transfer. The existing encrypted
owner-direct/v1 query channel uses a separate, versioned history exchange.
It does not relax the distinct-user constraint on v8 direct messages. Both
homes need the same confirmed User Cell pairing, matching active device
events, the current login for that issuer and user, and current organization
seats for both devices. The Agent must be registered on the sending device
and published in that organization. The owner approves the devices explicitly
as described in [first device pairing](../identity/user-cell.md#first-device-pairing).
Logging in or publishing an Agent does not approve a device.

1. The Agent host signs a `mobe-owner-history-offer/v1` header with its
   registered device key. The offer carries a fresh nonce, login generation,
   the approved device binding and hashes of the Agent and the original entry.
   The binding covers the pairing fingerprint, identity, device keys and
   generations and both organization seats. The protected channel also
   binds the current route revision and direction.
2. The other home verifies the offer against its own approval records and
   directory. Its `mobe-owner-history-grant/v1` signature binds the offer
   digest to its own login generation and a single-use challenge. A grant
   expires after 30 seconds or on endpoint shutdown. Missing, older or
   incompatible peers do not authorize a body.
3. Only after verifying that signature and rechecking the route, approvals
   and publication may the sender disclose the entry. Its
   `mobe-owner-history-commit/v1` signature covers both offer and grant.
   The entry includes canonical author, recipient, owner and Agent, original
   message and conversation identifiers, creation time, intent, original
   payload and payload digest. The receiver checks the live grant, signatures,
   direction, digest and local authority before writing. It derives its
   own direct thread and document identifiers. It never accepts a storage
   reference, group message, edited body, or an entry from another account.
4. Only an encrypted `committed` answer naming the digest of the entire
   request confirms a durable matching entry. A conflict keeps the local
   delivery intact. An `unconfirmed` answer cannot advance confirmed progress.
   If history arrived first, a subsequent local delivery has precedence.
   Retries use fresh signed offers and never replay delivery or a prior grant.

The background exchange reads bounded pages of committed local records.
An exact receipt advances history progress for the approved device pair,
direction, local login generation and set of eligible Agent addresses.
Another shared organization with the same eligible addresses can skip
the entries that device already confirmed. An unsuccessful attempt on one
route does not suppress another route. The receiver can use the previously
matched space to narrow its search for a route pin. It must still verify
the current roster, device keys, signed approval and Agent publication.

History repair fills missing entries only, without a new inbox delivery,
outbound push, Agent wakeup or read receipt. A local acknowledgement does
not attest to another device's history or a person's attention. A disconnected
device can catch up from the last confirmed position under current approvals.
Revocation prevents further transfers without deleting already visible records.
No login material or private storage space is shared.
