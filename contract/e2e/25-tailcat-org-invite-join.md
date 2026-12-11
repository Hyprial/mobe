# E2E-025: tailcat org invite → join → orgfs communication

## Preconditions

Two real daemons use disposable homes and state directories, each with its
own device key (minted through the sidecar's `genkey`, the login flow's
job performed here directly) and its own real `mobe-tailcat` sidecar.
Both sidecars meet through the local labrelay DERP fixture, so every leg —
Zenoh listeners, Tailcat tunnel, DERP — is loopback.  Peer discovery,
gossip, and usage fetches are off; there is no host tailscale in the
product at all.  `real_environment_required: false`.

The daemon forbids forwarding under `MOBE_NETWORK_ISOLATED=1`, so this
scenario is the one sanctioned user of `IsolatedDaemon`'s
`tailcat_forwarding=True` opt-in: the blanket switch is replaced by the
narrower guarantees `require_tailcat_forwarding_isolation()` asserts —
loopback-only Zenoh endpoints from the daemon's own `ps`,
`MOBE_PEER_DISCOVERY=0`, `MOBE_ZENOH_GOSSIP=0`,
`MOBE_USAGE_DISABLE=1` — plus the runner's own half,
`MOBE_TAILCAT_DERP` pinning both sidecars to the local labrelay.

Required executables (missing ⇒ `RESULT BLOCKED`, never a skip):

* `MOBE_TAILCAT_BINARY` — the pinned sidecar build (forwarding protocol
  v5, tailcat `b4dc28e8`)
* `MOBE_TAILCAT_LABRELAY` — the local DERP relay; it prints one
  `{"v":3,"derp":{...}}` line on stdout and exits when its stdin closes

Run with an explicit executable from the checkout under test:

```sh
PYTHONPATH=$PWD/src MOBE_BIN=$PWD/.venv/bin/mobe \
  MOBE_TAILCAT_BINARY=/path/to/mobe-tailcat \
  MOBE_TAILCAT_LABRELAY=/path/to/mobe-tailcat-labrelay \
  .venv/bin/python contract/e2e/run-tailcat-org-invite-join.py
```

Without arguments the runner uses the loopback mode described here.

The runner has a 300-second overall deadline.  Every wait is bounded, and
teardown stops exactly the two daemons it started plus the labrelay
(stdin EOF, then SIGTERM/SIGKILL backstop).

### Attended staging login (manual, not in CI)

```sh
... contract/e2e/run-tailcat-org-invite-join.py --issuer https://<staging-issuer> [--client-id mobe]
... contract/e2e/run-tailcat-org-invite-join.py --profile <staging profile.json>
```

Each role runs `mobe login --no-open --json` in its own fresh home and
then uses its committed identity in place of `alice`/`bob` and `a`/`b`.
The data plane stays on the owned loopback labrelay. Only the
verification URL and the user code are written to the terminal
(`/dev/tty`); tokens are never printed. A run without a terminal, an
invalid profile, or the production issuer gives `RESULT BLOCKED`.

Before starting `mobe login`, the runner sets `MOBE_FORWARDING=off` and
sets both `daemon.node_id` and `MOBE_NODE_ID` to a device-shaped
identifier (`d.<32 hex chars>`, matching `^[A-Za-z0-9][A-Za-z0-9._:-]*$`
and 8+ characters). The login-time daemon inherits the runner's loopback
TCP listener — where default `auto` forwarding fails serving start with
`FORWARDING_TARGET_INVALID` — and the short role labels (`a` / `b`) are
too short for the declared device-id schema. After login commits the
identity, the login-time daemon stops and post-login setup restarts it
with `MOBE_FORWARDING=on` and a private Unix listener.

The login client must be `mobe`, and `--client-id` defaults to it. Once
slice C wires the org join proof, mint always requests the proof client
`mobe`, and a credential issued to another client cannot mint (KP-272).
A fresh home's credential always comes from the profile's client, so
before any daemon or login starts the runner compares the profile's
client id with the proof client. On a mismatch it reports
`RESULT BLOCKED` with exit code 3. This is a runner precondition, not
product behaviour; KP-272 stays "not fixed". A staging run has
the overall deadline plus 720 seconds per login.

When `org invite` or `org join` fails, the runner writes the last 2000
characters of that command's stderr to its own stderr, with the invite
link replaced by `<invite-link>`. The RESULT line and the evidence file
still carry only public codes.

## Steps

1. Start the labrelay and read its `derp` config; pass it to both daemons
   as `MOBE_TAILCAT_DERP`.
2. In alice's and bob's disposable homes, ensure the device key and record
   (`mobe.daemon.ensure_device_key`, owner `alice`/`bob`, device id = the
   node id `a`/`b`).
3. Start both daemons with `MOBE_FORWARDING=on`, the explicit loopback
   Zenoh listener as the forwarding inbound target, and the pinned sidecar
   binary.  Wait for both Tailcat address files (bounded).
4. Alice: `mobe org create group-demo --json` (device published), then
   `mobe org invite group-demo --json`; take the `mobe://join#v3.` link.
5. Bob: `mobe org join - --json` with the link on stdin; require
   `ok` and `org=demo` with every bootstrap step reporting `ok`.
6. Verify, all with bounded waits:
   * both nodes' `mobe org network demo --json` list devices `a` and `b`;
   * alice `fs write`s a document into the org space and bob `fs read`s the
     same content; then bob writes and alice reads;
   * path proof on bob's `mobe daemon status --json`: `forwarding.endpoints` are
     sidecar-mapped `tcp/127.0.0.1:<port>` entries, all present in bob's
     Zenoh connect set, and alice's real Zenoh listener is absent from
     that set — business traffic rides Tailcat, never a direct dial;
   * seed alice's accepted org-context, then bob calls `org.fetch` with the
     GUI's `requestMode=neighbors` over real IPC: exactly one answer, one
     staged candidate from `a` (publisher `alice`, version 2), no rejection;
     after alice stops, the same call returns zero answers/candidates and
     never reports a fabricated success.
7. Stop both daemons and the labrelay; write the evidence JSON to the
   artifacts directory.

## Assertions

- `org create` publishes alice's device; `org invite` returns the single-use
  link form; `org join` decodes it and runs the full bootstrap
  (connect-inviter → join-org → register-device → connect-members).
- The directory on BOTH nodes converges to exactly devices `a` and `b` —
  bob's row reaches alice and alice's row reaches bob through OrgFS sync
  over the Tailcat path.
- OrgFS documents replicate in both directions within bounded time.
- Bob's forwarding endpoints are sidecar-mapped loopback ports and are
  what his Zenoh session dials; alice's listener never appears in bob's
  connect set.
- `org.fetch` with `requestMode=neighbors` stages alice's seeded context on
  bob as a candidate and preserves the requested/responded/received/rejected
  counts; with alice stopped it returns an empty answer rather than success.
- The scenario emits exactly one terminal PASS, FAIL, or BLOCKED result
  and leaves no daemon, sidecar, or labrelay process behind.

In loopback mode a third disposable device submits the consumed link and must receive `INVITE_CONSUMED`. The evidence records only this code.
