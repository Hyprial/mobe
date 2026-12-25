# E2E-033: service grants over real OrgFS and Tailcat sidecars

## Preconditions

- [REAL ENV] Use a POSIX host and three disposable accounts on a [controlled HTTPS issuer](25-tailcat-org-invite-join.md#controlled-issuer-shared-by-invitation-runners).
- Build `mobe-tailcat` and `mobe-tailcat-labrelay` from the checkout under
  test. Point `MOBE_TAILCAT_BINARY` and `MOBE_TAILCAT_LABRELAY` at those
  executables. The runner uses the checkout's mobe or the explicit `MOBE_BIN`.
- Set `MOBE_E2E_MAGPIE` for the model-gateway branch.

```sh
uv run --no-sync python contract/e2e/run-service-grant.py
```

For just sign-in, invitation redemption, and directory convergence, add
`--invitation-only`. Its result is labeled `E2E-033-invitation`.

The runner signs in through the shared device-flow fixture in three private
homes. Committed subjects, owners and device IDs must be pairwise distinct.
The data plane uses private Unix sockets, loopback TCP, and the owned labrelay.
Missing prerequisites are BLOCKED. Failed commands or assertions are FAIL.

Alice's backend is a real loopback TCP echo server. A private Unix bridge
reads the PROXY v2 TLV `0xE0` and forwards the stream to that server. The source
provider uses a random fixture value under `API_KEY`. The recipient reads `KEY`
at the public `entryId` through `read_user_provider_value` and compares the
value in memory. Evidence records outcomes, selected entry metadata and fixture
record digests. Login codes and invitation links stay out of the evidence.

## Steps

1. Log in as Alice (A), Bob (B), and Carol (C), then start their daemons. Alice
   creates the organization. The runner issues a fresh v4 link for each recipient
   with `mobe org invite <org> --verify-account`, then passes it to
   `mobe org join -` over stdin and checks all four bootstrap steps. Require three replicated device
   rows on every node with matching owner and device records and an encryption
   public-key pair.
2. Expose Alice's echo port with PROXY v2. Share a dedicated OrgFS service catalog
   with Bob and Carol and configure the protected manual service routes. Require
   both mappings to accept and then close the connection before any grant,
   without reaching the TCP backend. Remove only Bob's manual override.
3. Create Alice's source provider entry and grant the port to Bob's exact
   `<owner>/<deviceId>` as `echo-bob` with `--credential e2e-gateway:API_KEY`.
4. Independently wait for Bob's effective received grant and its derived guide.
   Select the unique received row by org, committed grantor, and full `grantId`.
   Require `serviceName=echo-bob` and `connected=false`, with no `echo-bob`
   mapping in `org service list` before connecting. Require `keyStored=true`,
   a public `entryId`, and one stored grant provider containing the same value
   under `KEY`. Record Alice's `service.grant.key_unavailable` events.
5. Connect Bob and hold a real echo stream. Require Carol's manual mapping to
   remain denied. Compare the observed PROXY peer key with Bob's persisted
   roster `clientPublicByServer[aliceServerPublic]`. If early Key unavailable
   events exist, require a 31-second quiescent window after admission and verify
   that the earlier events remain in the log.
6. Rotate Alice's source value and renew the grant. Require the same `grantId`,
   the same `entryId` with the updated `KEY`, one provider entry, the same local
   mapping port, and a successful echo on the original stream.
7. Revoke Bob's grant. Measure held stream closure, fresh connection denial,
   provider removal, service-list removal, and `service.grant.withdrawn`
   separately.
8. Grant `@members`. Require Carol to receive the exact effective row and echo
   through her manual mapping. Revoke it and require the next connection to close.
9. Add another effective members grant, unexpose the port, and require every
   grant document for the port to have `revokedAtMs` and the exposure to be absent.
10. Re-expose and issue a fresh credentialed grant to Bob. Record the stored
    `KEY` and provider metadata checks, then stop and restart only Bob's daemon.
    Require the same effective received grant with `keyStored=true` and the same
    `entryId`, matching fixture record digests, the expected service, and no
    duplicate provider rows.

## Assertions

- Three distinct committed devices publish usable encryption public-key pairs
  through real OrgFS replication. Three distinct committed user subjects and
  owners verify the distinct test account assignment.
- The exposure denies both manual recipients before the backend. A direct
  device grant admits Bob while Carol remains denied.
- Bob's exact received row identifies the stored `KEY` with correct value, and
  the derived service is visible before connecting. The observed inbound peer
  key matches Bob's roster key for Alice.
- Renewal preserves the grant, entry and held connection. Revocation closes
  held and fresh streams and withdraws Bob's Key and service. The `@members`
  grant independently admits and then denies Carol.
- Unexpose revokes all grants for the port. Bob's restart preserves the derived
  service, received `entryId` and fixture record digests without duplicates.
- The runner records phase outcomes and publishes one final verdict with its
  evidence and matching exit status after checking daemon and labrelay shutdown.
  An unconfirmed shutdown yields FAIL and retains the private run root. A
  confirmed nonzero labrelay exit yields FAIL and permits root cleanup.

## Model-gateway branch (steps 11–17)

The same run continues with a model-gateway grant after step 10. Point
`MOBE_E2E_MAGPIE` at the Magpie executable under test. The runner never looks
Magpie up on `PATH`. If the variable is missing or not executable, steps 11–17
are BLOCKED with that reason and steps 1–10 still run. No real model key is
used: the upstream is a synthetic OpenAI-compatible loopback server whose random
key is protected in the evidence.

Each role's Magpie runs under that role's own `HOME` and `XDG_CONFIG_HOME`,
which is the daemon's home. It has a pinned loopback `MAGPIE_ADDR`, and
statistics, account discovery and handover are off before its first start.
The upstream's provider name must not be in `magpie presets`. Before each prompt
the runner sends, it reads the sending Magpie's stored providers, and for Bob
also Alice's: every expected id once and no other, no preset, no redirect field,
and loopback addresses on this run's ports. Only Bob's provider may be missing,
and only after its grant was revoked or has expired. A provider whose management
listing differs from the grant in name, address, key or preset also counts as a
refusal. After one refusal that gateway sends nothing more. The fixture's header
lists what this check does not cover.
The runner's Magpie processes also get a refusing loopback proxy, and a send is
refused once it has noted a host other than `models.dev` or `usemagpie.ai`. The
proxy is an extra that covers only those processes.
Before any daemon starts, a guard named `magpie` is placed first on every role's
`PATH`. It passes only `gateway-key` and refuses everything else with exit 97,
so a recipient daemon that finds its gateway offline cannot install or start a
service in the host's user service manager. Only Alice and Bob run a Magpie.

11. Start the synthetic upstream and Alice's and Bob's isolated Magpies. Record
    the version. Add the upstream to Alice's Magpie and require a local turn.
    Record the answer Alice's Magpie gives to a request behind a PROXY v2 header.
12. Expose Alice's Magpie with `--target tcp:127.0.0.1:<port> --proxy-protocol
    none --kind model-gateway`. Require the exposure to list the kind. Grant it
    to Bob's exact device as `model-bob` over `http`, with no credential.
13. Require Bob's received row to be effective with `keyStored=false`, no
    `entryId` and `service.kind=model-gateway`. Carol has no row. Connect
    `model-bob`. Require Bob's Magpie to list
    `<providerId>/mobe-e2e-local/e2e-model`. `providerId` is derived independently
    from (org, grantor, grantId). Read the provider with Bob's daemon-owned
    management key: its name is its id, `chat` is the mapping's loopback `/v1`,
    and it has no key and no preset. Require a `ready` gateway state event and
    a 0600 ledger that records the origin.
14. A turn through Bob's Magpie returns the upstream's answer. The upstream saw
    `e2e-model` with Alice's key. A short stream completes. Renewing the grant
    keeps the same `grantId` and exactly one managed provider, and the next turn
    still works. The upstream key appears in no file under any role's mobe home
    or daemon state, nor anywhere under Bob's root.
15. Stop Bob's daemon. Bob's provider stays in Magpie while the daemon is down;
    the daemon does not withdraw it at stop. After restart, record whether the
    mapping came back without `connect`, then require exactly one provider whose
    `chat` follows the current mapping port, and a working turn.
16. Hold a slow stream and revoke. Require separately: a fresh turn refused, the
    provider withdrawn, the model unlisted, a `removed` state event, the ledger
    row dropped, and the mapping removed. The phase records what happened to the
    held stream and when, but does not judge it (UNKNOWN, KP-223). The general
    `echo-restart` service from step 10 must still echo.
17. Grant again with `--expires-at-ms` about 90 seconds ahead, as
    `model-expiry`. Require a turn before expiry. After expiry, the provider is
    withdrawn, the state is `removed`, and turns are refused.

The model exposure must use `--proxy-protocol none`. `org service expose`
defaults to PROXY v2, and Magpie 0.1.4777 answers 400 to a connection that
starts with a PROXY v2 header (KP-223). Step 11 records that answer.

### Smoke without login

`run-service-grant-model-smoke.py` runs before any real run. It needs no login,
org or sidecar. It starts two isolated Magpies and the synthetic upstream,
stands in for Bob's mapping with a loopback forwarder, and calls the recipient
adapter the daemon composes in a child process with Bob's role environment.
It checks apply, the provider shape, a turn through Alice, a stream, the 0600
ledger, the absence of the upstream key on Bob, and withdrawal. It exits 0, 1
or 3 for PASS, FAIL or BLOCKED. Unless `--keep` is given, it removes its private
root.

```sh
MOBE_E2E_MAGPIE=/path/to/magpie TMPDIR=/path/to/private/tmp \
  uv run --python 3.12 python contract/e2e/run-service-grant-model-smoke.py
```

### Running the full branch

Set up the controlled issuer and build both sidecar binaries from the checkout
under test. Run the smoke first, then:

```sh
MOBE_TAILCAT_BINARY=... MOBE_TAILCAT_LABRELAY=... MOBE_E2E_MAGPIE=/path/to/magpie \
  uv run --no-sync python contract/e2e/run-service-grant.py
```

The overall post-login deadline is 1500 seconds. Each role's Magpie log is
written to `magpie-serve.log` in that role's private root, which is removed
with the root after a confirmed shutdown.

The evidence JSON is written under `e2e-artifacts/` or the configured
`MOBE_E2E_ARTIFACTS` directory. The runner describes a single-host loopback
service scenario with controlled account login. Separate hosts and non-local
DERP are outside this runner's topology.
