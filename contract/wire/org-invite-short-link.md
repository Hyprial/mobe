# `mobe org invite` short-link field

The org invite JSON result keeps every existing daemon field and adds one
shell-owned field:

```json
{
  "ok": true,
  "link": "https://invite.example/join#v1...",
  "deepLink": "mobe://join#v1...",
  "command": "mobe org join '...'",
  "invite": "mobe-invite:v1:...",
  "expiresAt": "2026-10-04T00:00:00Z",
  "short": "https://hyprial.ai/j/<id>"
}
```

`short` is `null` when the short link could not be minted.  The long `link`
and all other fields are always present; the command still exits 0.

The shell posts the exact long-URL UTF-8 bytes as the plain-text body to
`https://hyprial.ai/j` with the current OIDC access token
(`Authorization: Bearer ...`).  The service owns the TTL.  Success is only
HTTP 201, and the response's `targetSha256` must equal
`sha256(long-url-bytes)`; the response `short` is accepted only then.
Redirects are never followed.  The whole operation has a 3-second budget.

## UID seat invitation authority

For a UID seat invitation, the v2 payload carries these additional fields in
`tailnet`, alongside the existing `authority` object:

- `orgBinding.org` equals the outer Org name. `orgBinding.inviteId` is the
  lowercase hexadecimal SHA-256 of the outer Org token's exact UTF-8 bytes.
  `tailnet.inviteId` remains the separate Tailnet invitation ID.
- `authorityKeyFingerprint` is `sha256:` followed by 64 lowercase hexadecimal
  digits of SHA-256 over the 32 raw bytes of `tailnet.authority.serverPublic`.
  The authority device ID comes from `tailnet.authority.deviceId`.

The long URL, deep link and short-link target carry the same invite payload.
Decoding a UID invitation requires both added fields and checks the Org digest
binding, device ID presence and the full public-key fingerprint. Invitations
without either field retain the legacy format and cannot redeem a UID seat.
The authority enforces the UID format from the issued invitation record.

A first join uses the explicit invitation as the authority trust root. An
existing local Tailnet pin must match the complete authority record exactly.
The first v1 `invite-redeem` frame sets `phase: "identify"` and carries only
`tailnetId` in `params`. The serving daemon returns `invite-redeem-peer` with
`data.tailnetId` and its actual `data.authorityDeviceId`. The sender checks
both values, the request ID, and the full fingerprint of the authenticated
server key before writing the proof frame on the same connection with the same
`op` and `requestId`. If the identification fails, times out, disconnects or
encounters an unsupported peer, the sender stops before writing any proof or
new pin. Each new connection repeats these checks.

The v7 local `invite-redeem` request and the v1 proof frame each limit
`idToken` to 65,536 UTF-8 bytes. The authority's private v7
`org-invite-redeem` callback carries the proof only in `data` for
`phase: "authorize"`. The `org-invite-redeem-result` reply carries the verified
`{issuer, uid}`. The `uid` is the verifier's exact `u.<sub>` value. The later
`phase: "commit"` callback carries that subject and the same invitation and
device binding. It returns `{committed: true}` after both seats commit. Each
callback has its own opaque `requestId`, echoed unchanged in its reply. A
refused callback returns `result: null`.

Python writes its local pin and completed migration receipt only after the
sidecar successfully returns the bound Tailnet and authority. Explicit join
may retry with a fresh authorized proof. Startup recovery has no proof and
cannot replay the UID invitation or establish its pin. The ID token is
transient and does not appear in any link, receipt or migration record.

## Degradation reason codes

On stderr (one line, and `short: null`), the shell may report:

| Code | Meaning |
|---|---|
| `SHORT_LINK_NOT_LOGGED_IN` | no usable login credential |
| `SHORT_LINK_TIMEOUT` | total 3s budget expired (credential/discovery/refresh/POST/read) |
| `SHORT_LINK_TOO_LARGE` | `/j` response body exceeded 4 KiB |
| `SHORT_LINK_TARGET_MISMATCH` | 201 `targetSha256` missing or not the long URL digest |
| `SHORT_LINK_REDIRECT_REFUSED` | `/j` returned 3xx or the final URL changed |
| `SHORT_LINK_FAILED (<Type>)` | any other contained failure; only the class name is exposed |

A short link is itself a credential: the human output keeps the
"私发，勿贴群" warning and never logs the access token or the raw transport
exception.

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
