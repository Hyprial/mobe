# Signed device list: row format

Status: format and pure functions only. No product path produces, stores or reads these rows yet.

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
already `device-removed`. A removed row keeps the `uid` of the row before it. A reader sees one
row at a time and cannot check this, so it is the duty of the signer.

When a managing device changes its signing key, the owner's device signs every row again with
the new key and `n` plus one, removed rows too.

Two devices may communicate when both rows are active and both node keys of each device match
its row. A member without `uid` and `spaces` is an ordinary member for this decision.
Both removed states have the same effect: the device may not communicate.

The account's place in the organization is not in the list. The owner's device keeps it, and
it decides only whether the account may add devices.

## Shared examples

`contract/fixtures/signed-roster/rows.json` is read by the Python tests
(`tests/daemon/org/signed_roster/`) and the Go tests
(`sidecar/mobe-tailcat/internal/signedroster/`). `reissue.py` beside it writes the file.
