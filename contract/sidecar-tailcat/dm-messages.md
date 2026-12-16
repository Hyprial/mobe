# Direct messages between users

An authenticated operator addresses the other participant by canonical UID.
The daemon resolves both bound UIDs in the current authority view of one
organization. It chooses a verified peer device in stable space and device
ID order, stores the route digest on the existing outbox row and records the
sender copy. The display name is never a routing key. With no common verified
route, the send fails with `TARGET_UNRESOLVED`. Existing agent delivery and
local owner copies have separate admission rules.

The immediate result is local custody (`accepted`, `queued`). The existing
delivery worker handles network attempts. Retries use the same message ID
and recheck the pinned network, directory, revision, devices, UIDs and keys.
A changed binding cannot redirect queued content. Replaying an operation
with different content or conversation is refused. The initiator
and recipient each keep their own private conversation document. The two
ends derive the same default conversation from the UID pair. Their local
record IDs can differ.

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
The body is the UTF-8 encoding of the existing deterministic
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
