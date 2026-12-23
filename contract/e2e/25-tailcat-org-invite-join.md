# E2E-025: tailcat org invite → join → orgfs communication

## Preconditions

Two real daemons sign in with disposable accounts and use the real `mobe-tailcat`
sidecar. The data plane uses private Unix backends and an owned loopback labrelay.
The runner checks the forwarding topology with peer discovery, gossip, and usage
fetches disabled. A third signed-in device checks single use.

### Controlled issuer shared by invitation runners

Start an approved test issuer outside the runners. Configure these inputs in the
process environment. Keep the files outside the checkout.

| Variable | Value |
| --- | --- |
| `MOBE_E2E_ISSUER` | Controlled HTTPS origin with device login, account registry, and the invitation mailbox |
| `MOBE_E2E_CA_FILE` | Path to the PEM CA bundle that validates the issuer |
| `MOBE_E2E_ACCOUNTS_FILE` | Path to private JSON with `origin` set to the issuer and `accounts` containing distinct `email` and `password` fields for each throwaway `tester-1` through `tester-5` account |

Use three accounts for E2E-025, E2E-028, E2E-033 and the local proxy check,
or four for Docker E2E-001. The runners use the `mobe` device-flow client.
They check the issuer before starting the test topology. Missing inputs or an
unreachable or untrusted issuer report `RESULT BLOCKED`. The built-in production
issuer is refused. For separately approved staging runs, use existing dedicated
test accounts from the authorized secrets, without creating accounts there.
Keep passwords, device codes, and invite links out of argv and evidence.

Point `MOBE_TAILCAT_BINARY` and `MOBE_TAILCAT_LABRELAY` at the executables from
the checkout under test. The relay prints one `{"v":3,"derp":{...}}` readiness line
and exits when stdin closes.

```sh
MOBE_BIN="$PWD/.venv/bin/mobe" uv run --no-sync python contract/e2e/run-tailcat-org-invite-join.py
```

The runner has a 300-second scenario budget plus the bounded login windows.
An invite or join refusal emits a fixed diagnostic with an allowlisted public
code when available.

## Steps

1. Start the labrelay and read its `derp` config; pass it to both daemons
   as `MOBE_TAILCAT_DERP`.
2. Sign in to the controlled issuer in Alice's and Bob's disposable homes.
3. Start both daemons with forwarding, private Unix backends, and the pinned
   sidecar. Wait for both Tailcat address files.
4. Alice creates the organization, then issues a `mobe://join#v4.` link with
   `mobe org invite <org> --verify-account --json`. Issuing leaves both rosters unchanged.
5. Bob runs `mobe org join - --json` with the link on stdin. Require success,
   the organization key and space ID returned by create, and all four bootstrap steps.
6. Verify, all with bounded waits:
   * `mobe org network <org> --json` lists both committed device IDs on each node;
   * alice `fs write`s a document into the org space and bob `fs read`s the
     same content; then bob writes and alice reads;
   * Bob's daemon status lists sidecar-mapped private Unix sockets in
     `forwarding.endpoints`. Bob’s Zenoh connect set includes those sockets
     and excludes Alice's Zenoh listener;
   * seed alice's accepted org-context, then bob calls `org.fetch` with the
     GUI's `requestMode=neighbors` over real IPC: exactly one answer, one
     staged candidate from Alice’s device (version 2), no rejection;
     after alice stops, the same call returns zero answers/candidates and
     never reports a fabricated success.
7. Re-submit the consumed link on stdin from a third signed-in device and
   require `INVITE_CONSUMED`. The evidence records only this code for the replay.
8. Stop the owned daemons and labrelay. Save the evidence JSON in the artifacts directory.

## Assertions

- `org create` publishes alice's device; `org invite` returns the single-use
  link form; `org join` decodes it and runs the full bootstrap
  (connect-inviter → join-org → register-device → connect-members).
- The directory on BOTH nodes converges to exactly the two joined devices —
  bob's row reaches alice and alice's row reaches bob through OrgFS sync
  over the Tailcat path.
- OrgFS documents replicate in both directions within bounded time.
- Bob's Zenoh session dials sidecar-mapped private Unix sockets. Alice's
  listener is absent from Bob's connect set.
- `org.fetch` with `requestMode=neighbors` stages alice's seeded context on
  bob as a candidate and preserves the requested/responded/received/rejected
  counts; with alice stopped it returns an empty answer rather than success.
- `real_environment_required: false` describes the isolated topology. Sign-in
  still uses the external controlled issuer.
