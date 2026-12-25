# Request mailbox lifecycle with the issuer

The issuer is the BetterAuth service. Its internal Forgejo repository is in the
`Infrastructure` group and its name ends in `-betterauth`. Its side of this contract is issue 40 and
PR 41 there. This file records what the daemon relies on.

## Create

The daemon sends exactly one field to
`POST /api/auth/mobe/org-request/v1/mailbox`:

```json
{ "purpose": "invite" }
```

| `purpose` | Used for | Expiry at the issuer |
| --- | --- | --- |
| `invite` | account-verified invitations of one organization | after 7 days without activity |
| `public` | the request mailbox of an active organization (kept open regardless of `acceptRequests`; non-members are gated by `acceptRequests`) | never |

The client must send `purpose`. For older clients the issuer treats an empty
body, or a body without the field, as `public`. An unknown value or any other
field is `400 invalid_request`. The 201 response is unchanged.

Activity is a posted request or an authenticated list or reply; the issuer
records it at most hourly.

## Closed mailboxes

Every use of a closed mailbox answers `410 mailbox_closed`, except that closing
it again answers 200. The daemon therefore:

- lists a saved mailbox once before it reuses it, and creates another when the
  answer is `mailbox_closed` or `mailbox_not_found`. It issues no invitation
  when the question is not answered.
- replaces a public mailbox found closed on an active organization without
  changing `acceptRequests`, and publishes the new organization address. It
  retries at most hourly. Addresses shared earlier stop working.
- compares the address in the organization registry with the current one after
  the first successful list of each daemon run, and writes it when they differ.
  A failed write, including one that follows a replacement, is retried at most
  hourly. The account that registered the organization is the only writer.
- drops the local record of an invitation mailbox found closed. Its
  outstanding invitations stop working.
- checks one rule whenever it looks for missing mailboxes, also after a restart:
  this device needs a usable credential and a matching local record for the
  mailbox the directory publishes. If not, it opens the mailbox again, reusing
  one it still holds and that the issuer reports open. It leaves the mailbox
  alone when another management device may be receiving, which is excluded only
  if the mailbox was this device's own or this device is the only authority.
  A damaged credential counts as unusable, and so does one the issuer refuses
  with 401 `invalid_capability`. Any other refusal, a sign-in problem, a timeout
  or a network error says nothing about the credential. A directory, credential or authority
  document that cannot be read now is unknown, and the check waits.
- replaces in this order: publish the new mailbox in the directory, then save the
  local record. The old mailbox keeps its credential and is served until it can
  be closed by the rule for replaced mailboxes below.
  A public mailbox whose credential the issuer refuses as invalid cannot be
  closed by this device; its credential is dropped and the mailbox stays open at
  the issuer. Invitation mailboxes are not treated this way.
- compares the published mailbox before it writes a new one. If another device
  published one in the meantime, that one stays; switching requests on then
  changes only the switch. The check for missing mailboxes compares with what it
  read when it chose the organization, and decides again if that changed.
- decides by the registered address when a device that registered one before it
  had a directory receives the directory. The device publishes its mailbox if the
  registry still names it, also in place of one another device published, or if
  the directory names none or one the rule above would open again. In these last
  two cases it publishes even when the registry names another device. Otherwise
  the published mailbox stays. The registry is read last, right before the write. If
  the registry or the directory cannot be read, the device keeps waiting.
- keeps serving its own mailbox after another device or this one replaced it,
  also after a restart, while it is an authority. It closes that mailbox only when a listing
  leaves nothing to answer, the registry does not name it, and the directory
  still names another one. It asks the registry only once the listing is empty,
  and at most every five minutes. If any of this cannot be read, the mailbox
  stays open. A mailbox it holds a credential for, but neither recorded nor
  finds published, is served and closed the same way, each on its own.
- asks the registry and the directory again right before it closes a public
  mailbox of an active organization. If either names the mailbox or cannot be
  read, it is not closed: it is served again and must be found empty again. A
  mailbox entry in the directory that is malformed counts as unreadable, and so does an
  organization this device does not list. An active organization that names no
  mailbox does not name another one, so the mailbox stays as well. The same
  holds when the close fails, or has not happened within two minutes of asking for the
  empty listing or before the daemon stopped. If the issuer says a replaced mailbox is
  closed or does not exist, the device drops its local records at once, whatever
  the registry names. After an ordinary replacement the old mailbox therefore
  stays until the new address is registered. Invitation mailboxes and those of a deleted organization
  close without this check. Deleting an organization closes every public mailbox
  the deleting device holds for it. If its credentials cannot be read at that
  moment, only the recorded one and the invitation mailbox are closed; another
  one then stays open.
- registers an address only for a mailbox it answers itself, because the address
  carries the key of the answering device.
- opens missing mailboxes one organization at a time. An organization refused
  because the account has no free mailbox is tried again after six to seven
  hours, without delaying the others for that long.

Known limits: comparing the published mailbox and writing a new one are not
atomic across devices; neither are reading the registry and writing the
directory. The directory and the registry can then name mailboxes of different
devices. Both mailboxes then keep answering. It ends when the device whose
mailbox the directory names writes its address again, at the latest when its
daemon next starts. A mailbox created just before a crash, whose credential
was not saved yet, stays open at the issuer and no device can close it; opening
another one needs room on the account. A request that reaches a replaced mailbox
after its last empty listing and before it closes is not answered. The
registry and the directory can also start to name a mailbox between the last
check and its close. If the directory does, the check for missing mailboxes
opens another one; if only the registry does, applicants get no answer until an
address is written again. A replaced
mailbox whose saved credential is unusable is neither served nor closed; if the
registry still names it, applicants get no answer until an address is written
again.

## Closing by the daemon

- An invitation mailbox is closed a day after its last invitation expired. The
  sweep runs when the daemon starts and then at most hourly.
- When the account has no free mailbox, one that has been idle for an hour is
  closed first and the create is repeated once.
- Setting `acceptRequests` to false does not close the organization's public
  mailbox; it only rejects non-member requests and hides `org.address`.
- An approval is checked again immediately before it is sent. A non-member is
  refused with `org_requests_closed` once requests are closed. A credential for
  an existing member, from either kind of mailbox, is sent only while the same
  seat is still proven; otherwise the request is refused, or deferred when the
  authority cannot answer.
- An approval whose credential has expired, or has less than 30 seconds left
  when it is about to be sent, is not sent. The
  daemon checks the request again from the start and issues a new credential
  under a new operation id. The request uses one approval of the daily quota,
  however often this happens. An invitation that is expired
  or has less than 30 seconds left is refused.
- A device that is waiting for its organization to sync answers `org.address`
  only from a readable directory that accepts requests. It answers
  `ORG_REQUESTS_CLOSED` when requests are closed and `AUTHORITY_UNREACHABLE`
  while the directory is not yet readable.
- `org.network` answers an optional `requestMailboxOpen` map, organization to
  boolean: true when the directory publishes a request mailbox. An organization
  that is unavailable or whose directory cannot say has no key, and an older
  daemon omits the map. A client shows that joining currently needs an
  invitation, as information and not as an error, only when the value is false.
- Deleting an organization closes its public and invitation mailboxes. If the
  issuer is offline the deletion still completes and the sweep retries.

## Account of an existing member device

A device that joined with an ordinary invitation has no account on record and
is missing from the direct message roster. After a start or a login it reads
the roster of each organization it is attached to. When the answer is
`MEMBER_UNKNOWN`, it posts a request to the public mailbox of the root
organization with a nonce that states the purpose: the first 16 bytes of
SHA-256 over `mobe-replica:account:<root id>:<device key>`, base64url without
padding.

- The authority verifies the proof like any other request. It records the
  account only when the proven key and username are those of an active device
  it admitted, the seat is still the one of that admission, and no other
  account is known for the seat. The root and every sub-organization the device
  joined are recorded together. The answer is for the root: a sub-organization
  whose admission does not match is skipped, not recorded.
- It issues no invitation, uses none of the daily quota, and changes no seat,
  role, device or earlier record. `acceptRequests` has no effect.
- The sealed approval contains `mobe-account:v1:recorded` in place of a
  credential. The device never joins with this reply: any other content counts
  as an authority that does not support the purpose.
- After an approval the device reads the roster again. An organization is done
  only when its roster lists the device; `MEMBER_UNKNOWN` counts as a refusal
  for that organization.
- A refusal ends the attempt until the next start or login. When the authority
  cannot tell, it leaves the request pending. The device tries unanswered and
  failed attempts again in the background with a growing delay of at most an
  hour, or later when the issuer asks for a longer wait. No failure is shown or
  affects the organization, and other mailbox requests are answered meanwhile.

## Compatibility

The daemon always sends `purpose`. The default for older clients applies both in
production and in the issuer version that follows its migration; no version is
planned that refuses a request without the field. An issuer from before the
field existed answers 400 to any purpose. Production has accepted it since
2026-12-22; it does not store the purpose until its migration, which closes
every existing mailbox once.
