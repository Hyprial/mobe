# Signed device list: row format

Status: the sidecar stores the rows, passes them between devices and uses the connection proof;
see [signed-roster-v1](../sidecar-tailcat/signed-roster-v1.md). The daemon signs rows only
where the list is turned on, which is not the default. There the list also decides which
devices may communicate and names the pair in direct messages.

The list has one row for each device of the organization network. A managing device of the
owner signs each row on its own. There is no version of the whole list.

| Field | Value |
|---|---|
| `v` | `1` |
| `org` | tailnet ID |
| `device` | device ID in the tailnet |
| `uid` | account, or null for a member without an account record; see below for a removed row |
| `deviceUid`, `signingPublic` | 32 lowercase hex digits, and an Ed25519 public key in standard base64; both set or both null |
| `masterPublic`, `serverPublic` | `nodekey:` and 64 lowercase hex digits, not all zero, different from each other; both set or both null; null only in a removed row |
| `spaces` | IDs of the spaces this device may enter; sorted by code point, no repeats, may be empty |
| `state` | `active`, `device-removed` (this device was removed) or `member-removed` (the person was removed or left) |
| `join` | how many times this device has joined, from 1 |
| `n` | row number, from 1; it rises with every change within a join |
| `signer` | Ed25519 public key of the signing device in standard base64 |

A row is one UTF-8 JSON object with exactly these fields, at most 64 KiB. Other text is 1 to
1024 bytes and has no U+FFFD. Numbers are integers up to 2^53 - 1. A reader refuses an
unknown `v`, an unknown, missing or repeated field, and a field name in another case.

The signature is Ed25519 over `mobe-org-roster-row-v1`, one zero byte, and the raw bytes of
the row. Store and pass on the raw bytes as received; never encode a row again.

## Merge

Of two rows of one device, the first difference decides: higher `join`; `member-removed`
over `device-removed` over `active`; higher `n`; higher SHA-256 of the raw bytes; higher
signature bytes. A row with an invalid form, another `org`, an untrusted `signer` or a wrong
signature is refused and does not affect other rows. A missing row means that the device is
not known, not that it is removed.

The next row of a device takes the winning row's `n` plus one. Within a join, a removed device
cannot return to `active`, and `member-removed` cannot return to `device-removed`; a removed row
can be signed again. A new invitation takes the winning row's `join` plus one, also with `n`
plus one.

Removing a person signs every row of that account again as `member-removed`, also rows that are
already `device-removed`. A removed row keeps the `uid` and both node keys of the row before it;
the keys are null only when no earlier row had them. Without its keys a removed device cannot
prove a connection and so never receives its own removed row. A reader sees one row at a time
and cannot check this, so it is the duty of the signer.

When the managing device changes its signing key, it first merges with the devices it can reach,
then signs every row again with the new key and `n` plus one, removed rows too.

Two devices may communicate when both rows are active and both node keys of each device match
its row. A member without `uid` and `spaces` is an ordinary member for this decision.
Both removed states have the same effect: the device may not communicate.

## Changing the signing key

The old key confirms the new one. One declaration is a UTF-8 JSON object of at most 4 KiB with
exactly these fields:

| Field | Value |
|---|---|
| `v` | `1` |
| `org` | tailnet ID |
| `previous` | the old signing public key, spelled as `signer` in a row |
| `signer` | the new signing public key |

One optional field may follow: `device`, the tailnet device ID of another managing device whose
key `signer` is. Without it the declaration changes the key and has the same bytes as before the
field existed; it is never null or empty. See [Several managing devices](#several-managing-devices).

The signature is Ed25519 with the private key of `previous` over `mobe-org-roster-signer-v1`, one
zero byte, and the raw bytes. A reader is as strict as with a row and also keeps the raw bytes.

Declarations form a chain, oldest first: the `signer` of each is the `previous` of the next, no
key occurs twice, and there are at most 16. One wrong declaration refuses the whole chain. The
owner's device leaves out the oldest ones when there would be more. A device further behind than
that has to pin the managing device again.

A device moves to the last key of a chain only when the key that it believes now is the `previous`
of one of the declarations. It does not move to a key that is already in its own chain. After the change it
accepts received rows only with the new key; the old key serves only to read the rows that it
already keeps, and is dropped when none of them needs it.

The first key comes from the pinned managing device over a checked connection, not from a
declaration. When the old private key is lost there is no declaration; the managing device is
pinned again and the key is taken from it like the first one. Rows of the earlier key are then
dropped in the same step that adds the new ones, so a device whose number, join and node keys did
not change keeps its connections. How a key is received is in
[signed-roster-v1](../sidecar-tailcat/signed-roster-v1.md).

## Several managing devices

The first managing device has the key that every device starts from. A new list is begun by the
first ID in `policy/authorities.json`, whose order is the order in which the devices were added.
From then on it is the device that the list names, as long as it manages; when it no longer does,
its key is dropped everywhere and the next ID begins again, signing every row in one step.

The first device confirms the key of each other managing device with a declaration that has
`device`. In a list of declarations the changes come first and the confirmations last, all signed
with the last key of the chain and at most 16 in all, with no device and no key twice. So a
confirmed device confirms nobody.

A row signed with a confirmed key is accepted only while all of this holds in the list and the
member table of the device that reads it:

- the confirmed device is a managing device;
- its row and the row of the first device are active and both signed by the first device;
- both rows have the same `uid`, not null, and the `signingPublic` of its row is the confirmed key.

The row of a managing device is accepted only from the first device. When one stops managing or is
removed, new rows that it signed are refused from that moment; rows that are already kept stay.

Who signs what:

- The first device signs the rows of all managing devices and signs again, with `n` plus one, every
  row that another one signed. It signs the removal of a managing device after the rows that the
  device signed. When the first device changes its key, it signs all confirmations again.
- Another managing device signs a row only when its own content changes, and never the row of a
  managing device; that waits for the first one. When both have different content for the same `join`
  and state, that of the first one stays. Taking a device off the managing devices works at once also
  while the first one is away.
- Before signing, a managing device tries every device that it can reach once and merges.

An active row that a managing device signed and that never reached the first one before it lost its
place or changed its key is void. The other devices drop it, and the device that signed it names it until it is done
again. The same holds for its spaces.

A removal is not void. A device that took it while the key of its signer counted goes on refusing
the removed device, also after a restart, although the first one still has an active row. It keeps
the removal apart from the list, so the digests agree and nobody takes it from another device. It
ends when the list has a row of that device with a higher `join`, or a removal of the same `join`.
A removal that arrives after its signer lost its place is refused like any other new row. The same
holds for every removal that a device has when the managing device is pinned again or the first
device lost its place, until the list that comes next has decided.

The devices hand such removals to the first one. It accepts one for display when the signing key is
that of another device of the owner's account in the list and the own row of the removed device is
active with no higher `join`. It does not obey it: the owner removes the device there as well, or
admits it with a higher `join`. The daemon names the device and the signer: `removed-elsewhere`.

The daemon turns such reasons into sentences that name the organization, the device, the cause and
the next step. `org.invite` and `org.network` return those of their organization as `notices`, and
`ps` those of all organizations as `orgNotices`, which `mobe daemon status` shows. The fields are
absent when there is nothing to say. Clients show the sentences as they are.

Known limits:

- The member tables of managing devices are not kept equal, so a managing device can remove only a
  device that is in its own table. Otherwise the one that invited it has to do it.
- When a person was removed by one managing device and another one had invited them before it saw the
  removal, that invitation does not admit them; the daemon gives `invite-again` as the reason. The
  owner removes the device there as well when that was meant.
- A removed device cannot come back with its data yet, also after a removal by mistake: the device
  table keeps its ID, and an ID in the table cannot redeem another invitation. Its data should be
  kept until #1905 is done. Joining from a new data directory works, but without the agents and
  the history of the earlier one.
- So a removal by mistake cannot be undone in one step on the first managing device yet, also when
  only other devices keep it. The list accepts a row with a higher `join`, but such a row is made
  only when the device joins with a new invitation (#1905). Confirming the removal is one step.
- When the first managing device names such a removal and its own member table does not have the
  device, the owner cannot remove it there. The device that signed the removal then has to manage
  again until the first one has taken the removal over. Without that device the notice stays; the
  devices that have the removal go on refusing.
- When two managing devices have different content for a device, only that of the first one counts
  until their tables agree.
- When the account or a key of a device changed once more after a row became void, the list never
  says the same as that row. The device goes on naming it until the join or the state changes.
- A managing device that was removed may name a row that the first one has already signed again,
  because it no longer receives rows.

## Place in the organization

The account's place in the organization is not in the list. The owner's device keeps it, and
it decides only whether the account may add devices.

## Shared examples

`contract/fixtures/signed-roster/rows.json` is read by the Python tests
(`tests/daemon/org/signed_roster/`) and the Go tests
(`sidecar/mobe-tailcat/internal/signedroster/`). `reissue.py` beside it writes the file.
`signer-changes.json` holds accepted and refused lists of declarations;
`reissue_signer_changes.py` writes it.
`pair.json` holds the values that name two rows in a direct message
(see [dm-seal](../sidecar-tailcat/dm-seal.md)).

## Connection proof

A device connects to each other device with a different connection key, derived from its
master private key and the other device's server public key. A row holds only the long-term
keys, so the connecting device proves to the accepting device that a connection key is its own.
The accepting device picks a random number of 32 bytes for one connection. The connecting
device answers with 32 bytes.

The message is these fields in this order. Each is a 4-byte big-endian length followed by the
bytes. Text and node keys are their UTF-8 text, a node key in the `nodekey:` spelling of a row.

| # | Field | Accepting device takes it from |
|---|---|---|
| 1 | purpose, `mobe-tailcat/connection-proof/v1` | itself |
| 2 | random number, 32 raw bytes | itself |
| 3 | `org` | itself |
| 4 | connecting `device` | the connecting device's row |
| 5 | connecting `masterPublic` | the connecting device's row |
| 6 | connecting `serverPublic` | the connecting device's row |
| 7 | accepting `device` | itself |
| 8 | accepting `masterPublic` | itself |
| 9 | accepting `serverPublic` | itself |
| 10 | connection public key | the connection |

The answer is HMAC-SHA256 of the message. Its key is 32 bytes of HKDF-SHA256 with the X25519
shared secret of the connecting master key and the accepting server key as input, the random
number as salt and the purpose as info.

Both sides refuse the exchange unless:

- `org` and both device IDs are 1 to 1024 bytes of UTF-8 without U+FFFD, and the two device
  IDs differ;
- the five keys are canonical X25519 public keys, not all zero and not of low order, and no two
  are equal;
- the random number is not all zero.

The connecting device also refuses when its private key does not match its `masterPublic`, and
when the connection public key is not the one it derives for the accepting `serverPublic`. It
answers only for itself. Of what the other side sent it uses the random number and nothing
else: it takes `org` and its own fields from itself, the accepting device's ID and keys from the
current row that it has checked, and the connection public key from its own derivation. A new
device has no row of the other device yet and takes them from the active member row of its
membership store; when it has both, they must agree. The functions cannot tell where a value
came from, so this is the caller's duty. The accepting device also refuses when its server private
key does not match its `serverPublic`, and compares the answer in constant time. It uses each
random number for one answer only; the functions keep no state.

An answer convinces only the accepting device. That device can compute the same answer itself,
so an answer is no evidence for a third party.

The caller keeps the result, bound to more than the message says:

- A proof counts only for a row that the merge rules keep and whose state is `active`. After it
  succeeds, the accepting device stores the connection public key under `org`, `device`, the
  row's `join`, its `masterPublic` and its `serverPublic`. `join` is not in the message, so the
  caller takes it from the row that it checked the proof against.
- When the row it keeps for the device is no longer `active`, or has another `join` or another
  long-term key, it deletes the stored key and closes the connection at once. The device has to
  prove the connection key again.
- The two directions between two devices are proved and stored separately.

`contract/fixtures/connection-proof/examples.json` is read by the Go tests
(`sidecar/mobe-tailcat/internal/connproof/`). `reissue.py` beside it writes the file.
