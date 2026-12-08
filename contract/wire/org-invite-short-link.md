# `org.invite` short-link fields

The daemon owns the invite short link (step 5 L1, KP-275).  Every
`org.invite` answer, over IPC and HTTP alike, carries two required fields
next to the long-link forms:

```json
{
  "link": "https://invite.example/join#v1...",
  "deepLink": "mobe://join#v1...",
  "command": "mobe org join '...'",
  "invite": "mobe-invite:v1:...",
  "expiresAt": "2026-10-04T00:00:00Z",
  "short": "https://hyprial.ai/j/<id>",
  "shortLinkReason": null
}
```

- `short` is an https URL, or `null` when no short link was minted.
- `shortLinkReason` is `null` when `short` is set, otherwise one fixed code
  from the table below.
- The long `link` and every other field are always present.  A missing short
  link never turns the invite into an error.

`mobe org invite --json` passes the daemon answer through unchanged
(`{"ok": true, ...}`), so both fields appear there too.  When
`shortLinkReason` is set, the CLI also writes one stderr progress line,
`org.invite.short_link_unavailable`, whose `reason` is that code.  This
applies to every code, `SHORT_LINK_NOT_LOGGED_IN` included.  The human output
puts the short link first and the long link below it.

## How the daemon mints it

1. After the org actor has created the invite, the daemon spends the stored
   login's refresh token once.  It uses the same single flight, identity lock
   and refresh intent as the org-join mint (KP-270, KP-271).
2. It posts the exact long-URL UTF-8 bytes as a plain-text body to the
   short-link endpoint, with the fresh access token as
   `Authorization: Bearer ...`.

The endpoint is `https://hyprial.ai/j`.  The daemon's own
`MOBE_SHORTLINK_ENDPOINT` overrides it.

The access token never leaves the daemon's credential package, and the CLI
no longer reads the login or contacts any service.  The proxy and the CA
bundle are the daemon's issuer transport.  The client id is the profile's.

**Budgets.**  The answer waits at most 3 seconds (the display budget).  The
refresh itself has its own 30-second budget and keeps running in the daemon
after the display budget is gone, so a rotated token is still saved.  The
POST is sent only while the display budget lasts.

**Accepting the answer.**  Only HTTP 201 counts, and redirects are never
followed.  The body is read in chunks against the deadline and may be at most
4 KiB.  It must be a JSON object, with two conditions:

- `short` must be an https URL;
- `targetSha256` must equal `sha256(long-url-bytes)`.

The service owns the TTL.

Whether the `/j` service checks the access token's audience (`aud`/client id)
is UNKNOWN: its implementation is not available locally.  The token comes
from the same client as before the move.

## `shortLinkReason` codes

| Code | Meaning |
|---|---|
| `SHORT_LINK_NOT_LOGGED_IN` | no login on this daemon, an unreadable credential, or no short-link service assembled; nothing was sent |
| `SHORT_LINK_RELOGIN_REQUIRED` | the issuer refused the refresh, or an earlier or this refresh was interrupted after it was sent; run `mobe login` |
| `SHORT_LINK_TIMEOUT` | the 3-second display budget ran out (refresh, POST or read) |
| `SHORT_LINK_TOO_LARGE` | the `/j` answer exceeded 4 KiB |
| `SHORT_LINK_TARGET_MISMATCH` | the 201 `targetSha256` is missing or is not the long-URL digest |
| `SHORT_LINK_REDIRECT_REFUSED` | `/j` answered 3xx |
| `SHORT_LINK_REFUSED` | `/j` answered a status other than 201 |
| `SHORT_LINK_UNREACHABLE` | `/j` could not be reached |
| `SHORT_LINK_INVALID_ANSWER` | the 201 body is not a JSON object with an https `short` |
| `SHORT_LINK_IDENTITY_BUSY` | the identity lock stayed busy; nothing was sent |
| `SHORT_LINK_ISSUER_UNAVAILABLE` | discovery or the issuer failed before the refresh was sent |
| `SHORT_LINK_ISSUER_MISMATCH` | the stored login belongs to another issuer; nothing was sent |
| `SHORT_LINK_IDENTITY_CHANGED` | a login or logout committed while the refresh ran; nothing was written back |
| `SHORT_LINK_FAILED` | any other contained failure (no class name or message is exposed) |

A short link is itself a credential.  The human output keeps the
"私发，勿贴群" warning, and no access token, response body or exception text
reaches a reason, a log or the answer.

## Joining with an explicit invitation

Send the invitation directly to the recipient. They join with
`mobe org join <link>` (or pass the link through stdin with `mobe org join -`).
To rejoin after leaving, use an explicit invitation. A successful join clears
the local leave record.

`org.join` is a MethodSpec bound to the join service. Its parameters and result are `{link}` and
`{org, spaceId, steps}`. It is mutating, local/bound-agent only, not HTTP
exposed, and does not permit automatic retries. Shipped OrgFS lower-kebab
and sidecar uppercase error codes keep their spelling. OrgFS details remain
a map of primitive values or primitive arrays; unknown codes still fail the
registry check.
