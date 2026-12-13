# User-key two-daemon E2E acceptance

Status: 2026-12-10. Independent evidence PR for the mobe user-key issuer
integration (D). Tracker: #354. This record contains no account credentials,
tokens, or private keys.

## Scope

Two real mobe daemons, one on macOS and one on a Linux host, sign in to the
staging issuer, bind their local Ed25519 user keys, survive a daemon restart,
and recover after one key is revoked:

1. both devices bind after login;
2. both remain bound across a daemon stop/start;
3. revoking the macOS key makes its next login `unbound` and retires the old
   key; the following login rotates to a new key and binds it;
4. the Linux daemon stays `bound` throughout;
5. expiry of the revocation and binding evidence fails closed; a later
   real-time binding succeeds.

The production path is the login composition merged in #596
(`52e9ca945` on `dev`). No system clock was changed.

## Environment

- Issuer: the staging issuer URL supplied as `MOBE_STAGING_ISSUER` (`MOBE_USER_KEY_ISSUER_ENABLED=true`).
- macOS daemon: `mobe 0.5.5.6`, isolated `HOME`, `MOBE_HOME`, and state dir.
- Linux daemon: Ubuntu 24.04 x86_64, isolated `mobe-test` home and state dir.
- Each daemon uses its own profile and device record; neither shares a
  credential or key with the other.
- Test account was a staging-only account; credentials are intentionally not
  recorded here.

## Procedure and observed results

### 1. Initial binding

| daemon | login `userKey` | keyId | deviceUid |
|---|---|---|---|
| macOS | `{state:bound, code:null}` | `ed25519:cbf749f58ba5d9d510ec5f81ae8c2367` | `9dbd2b80ce4548a9b626c45e6b2352ec` |
| Linux | `{state:bound, code:null}` | `ed25519:6e3aef60b43ba3a46ffb4cf416131ec0` | `ae36d560b27945e7b464f573a6eaa7ff` |

`key.json` on both sides reported `state=bound`; no `code` was present as an
error string.

### 2. Restart

Both daemons were stopped and started. Key files were unchanged and still
`state=bound`; no rebind was required.

### 3. Revocation and re-login

The macOS key was revoked through the issuer revoke endpoint; the ledger
recorded `seq=1796891214385`, `inserted=true`.

| step | observed `userKey` | key state |
|---|---|---|
| macOS login immediately after revoke | `{state:unbound, code:USER_KEY_UNBOUND}` | old key retired, key rotated |
| macOS next login | `{state:bound, code:null}` | new key `ed25519:4139c7efbcfc33a51a2df7df2b91dd0b`, same device |
| Linux after macOS revoke/re-login | unchanged | `bound`, key `ed25519:6e3aef60b43ba3a46ffb4cf416131ec0` |

The second macOS login's binding verified against the issuer JWKS and matched
owner, subject, device, and public key before `mark_bound`.

### 4. Expiry (no system clock change)

`ensure_login_binding(..., now=...)` is the production boundary and takes
`now` as a parameter. Using real staging-issued documents:

- `now = revocation.exp + 1` -> `unbound`; local key stayed `bound`, was not
  retired, and no binding/revocation state was written (fail closed);
- `now = binding.exp + 1` -> `unbound`; same fail-closed behavior;
- a subsequent call with the real `now` -> `bound` for the same key.

This covers the issuer-evidence expiry semantics. It does not cover a daemon
that keeps running while its own wall clock advances and later refreshes
automatically; that timing belongs to the C-layer trigger cadence and is not
claimed as tested here.

## Known boundaries

- The real-clock auto-refresh path (daemon alive across 24 h / 30 d) is
  **not tested**. It should be exercised with an isolated clock fake or a
  short-TTL fake issuer, not by changing a shared host's system clock.
- One exploratory account/sequence produced `unbound` on the second login;
  a fresh account and fresh homes reproduced the expected
  `unbound -> bound` sequence above. The exploratory result is not treated
  as a product failure, but it is recorded so the sequence is not silently
  dropped.
- This PR is evidence, not an automated CI gate. It requires two isolated
  daemons and a staging account, so it is run manually.

## Reproduction outline

1. Create two isolated mobe homes and profiles pointing at the staging issuer.
2. Start one daemon per home and log both devices in; assert both report
   `bound`.
3. Stop/start both daemons; assert both keys remain `bound`.
4. Revoke the first device's key with the staging account.
5. Log the first device in twice; assert `unbound` then `bound` with a new
   keyId.
6. Assert the second device still reports `bound`.
7. Run the expiry checks with `ensure_login_binding(now=exp+1)` and a fresh
   real-time call.
