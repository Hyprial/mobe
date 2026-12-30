# E2E-013: the life of Claude, Pi and Codex Agents

E2E-006 proves that the three programs start and answer; E2E-012 looks at Codex
alone. This scenario follows the *Agent*: one lifecycle per program, another
program and another model for the same Agent, `kill -9`, a stop that must last,
and a real Lark conversation. Every program runs in a terminal of the isolated
daemon and reaches its model through an isolated Magpie.

## Jev binding

Run the supplemental check with a private daemon, disposable Magpie and synthetic TypeSafe upstream.
It counts binding probes and worker turns, including same-instance and rejected overrides.

```sh
uv run --no-sync python -B contract/e2e/run-bound-jev.py --magpie "$(command -v magpie)" --mobe .venv/bin/mobe
```

## Reply bridge (landed: PR #110)

The `harness_reply -> Lark native reply` bridge landed on `dev` with PR #110
(`fix/reply-bridge`); the authoritative observable contract is
`docs/reference/p3-mcp.md`, section "Correlated Lark reply bridge". This scenario
asserts both of its observables in the `lark.*` reply group:

- `lark.native-reply` — the pinned worker's `harness_reply` on the
  `adapter:lark:<adapter>` inbound is accepted into the durable outbox and
  bridged through the supervised adapter worker into a **native Lark
  reply** correlated to the original inbound `messageId`; the user receives
  it in the same DM.
- `lark.reply-terminal-state` — after the native send and reply-index
  commit are receipted, the sender-side terminal record reads
  **`fetched` with reason `ACK_RECEIVED`, held by the sender daemon**.
  The adapter worker is a supervised
  local transport endpoint, never a second Harness inbox.

Historical note (pre-#110 builds): `message.reply` refused `channel:*`
senders outright with `MESSAGE_REPLY_UNAVAILABLE`, and the pinned worker's
model would burn a long turn trying alternative routes. On `dev` with #110
that refusal remains only for malformed channel actors or adapters absent
from persistent configuration. `--skip-reply-bridge` classifies the reply
group `BLOCKED` and is only meaningful for checkouts predating #110.

## Agent attachment boundary

This release deliberately keeps `harness_reply` text-only: its MCP schema has
no attachment field. An agent that needs to send an attachment uses an
independent configured route (`mobe message send --image` or `mobe message send --file`) during
the turn, then calls `harness_reply` with text after both sends succeed. A
crafted `message.reply` carrying non-empty `resourcePaths` must fail loudly
with `MESSAGE_REPLY_RESOURCES_UNSUPPORTED` before pending-message lookup or
acknowledgement; the error states that the original pending message was not
acknowledged and no reply was queued. Silently discarding the resource and
sending only text is forbidden.

## Preconditions

- The real `claude`, `pi` and `codex` executables are on `PATH`. What needs a
  missing one is `BLOCKED`.
- `MOBE_E2E_MAGPIE` names the Magpie executable under test.
- [REAL ENV] `DEEPSEEK_API_KEY` holds a DeepSeek key for `deepseek-flash`.
  Without it the run is `BLOCKED`. No Claude or ChatGPT account is used.
- `--scripted-model` needs no key. What needs a model that understands its task
  is then `BLOCKED`: the skill, two messages while busy, the empty context after
  a change of program, and the Lark part.
- [REAL ENV] Lark leg only: `lark-cli` at `/opt/homebrew/bin/lark-cli` (or the
  path in `MOBE_E2E_LARK_CLI`) with a verified *user* identity, and the dedicated test App `mobe-e2e`
  (`cli_aaf9ea19d4b8dbe4`) with its local credential file
  `~/.mobe/secrets/lark-mobe-e2e.json` readable. The runner copies
  only this test-App credential into its disposable home and never prints a
  secret byte. The caller must have an existing p2p DM with the App's bot
  (resolved live by the bot's open_id; DM chat ids are never committed). **The production
  Apps — `hq-adjutant-feishu`, `mobe-kanban`, `mac-studio-feishu`,
  `allen-squire` — are a red line and are never touched.** No other consumer
  of the test App's event stream may be online during the run (the
  production daemon does not run this adapter; a second connected E2E-004
  gateway would steal events and surface here as a missing OnIt reaction).
- `MOBE_HOME`, `HARNESS_STATE_DIR` and the `HOME` of the daemon and the Agents
  are disposable. The production daemon socket is never used. A Lark gateway
  with made-up credentials is written for the binding check and never started.

## Steps

1. Check the programs, prepare one Git project per Agent and the channel
   configuration, start the isolated Magpie and the daemon.
2. For Claude, Pi and Codex: create the Agent, save program and model with
   `mobe agent model configure`, start it with `mobe agent start`, and read the
   program from the daemon. Compare the folder that `lsof` reports for that
   process, the presence in `mobe message targets` and the saved start settings.
   Send a message and wait for the reply.
3. [REAL ENV] Pi only: send a message that names a skill. The skill is in
   `.pi/skills` of Pi's project and holds a word made for this run.
4. [REAL ENV] Pi and Codex: the first message makes the program run
   `touch <file> && sleep 6` before it answers. When the file exists, send the
   second message.
5. Change the program of one Agent: create `e2e013-morph`, bind an adapter to
   its cell, start it on Claude and tell it a token. Stop it, save Pi as its
   program, start it again under the same name, and ask for the token.
6. Change the model of `e2e013-claude`: stop, save the second model name, start.
7. `kill -9` the program of `e2e013-pi`, wait until the daemon reports it as not
   running, then send a message.
8. [REAL ENV] Lark leg (test App `mobe-e2e`):
   1. `mobe adapter start mobe-e2e` — the real worker connects the
      WebSocket event stream and reports `online`.
   2. Bind `mobe-e2e` to the pi-embodied agent's cell
      (`mobe agent cell apply e2e013-pi …`) — inbound DMs route to
      the pi-embodied agent.
   3. Resolve the caller's p2p DM with the bot live by App name. Create a
      nonce-bearing PNG and text file under the disposable root, then assert
      that a crafted attachment-bearing `message.reply` from the pinned agent
      fails with `MESSAGE_REPLY_RESOURCES_UNSUPPORTED` before lookup/ack and
      queues no reply (`lark.harness-reply-attachment-rejected`).
   4. Send a user DM carrying the nonce, the two exact shell commands, and a
      demanded final reply marker via `lark-cli`. The pinned agent must, in
      this same turn and in order, run `mobe message send --image <png>` and `mobe message send
      --file <file>` to the configured test-App route, require both commands
      to exit zero, and only then call text-only `harness_reply` once.
   5. Assert custody: the user's message gains the `OnIt` reaction.
   6. Assert the pinned agent received the DM: the probe nonce appears in
      the pinned Agent's own Pi session file in the test home (content-matched). The inbound being queued under the agent's
      canonical URI is recorded as supplementary detail.
   7. As the independent user identity, observe an app-sent native `image`
      message created after the turn began, download it through the IM
      resource API, and compare it byte-for-byte with the generated PNG
      (`lark.agent-image-outbound`). The agent transcript must also carry the
      route result's `resourceDeliveries` and matching `nativeMessageId`.
   8. Likewise observe the nonce-named native `file` message, download it,
      and compare it byte-for-byte with the generated file
      (`lark.agent-file-outbound`). These checks prove user delivery and
      content identity, not merely a successful agent-side CLI exit.
   9. Assert the bridged reply per the PR #110 contract: the user receives
      the agent's reply as a native Lark message in the same DM (polled via
      `lark-cli`; when the listing exposes a parent id, it must equal the
      original inbound `messageId`), and the sender-side terminal record
      for the reply reads `fetched` with reason `ACK_RECEIVED`, held
      by the sender daemon (`mobe message status --from <pinned agent
      URI>`). With
      `--skip-reply-bridge` (pre-#110 checkouts only) this group reports
      `BLOCKED`, not `FAIL`.
9. Stop `e2e013-codex` with `mobe agent stop`, then stop and start the daemon.
10. `mobe agent stop --all`, stop the daemon, remove the disposable folders, and
    look for the App secret in every report line.

## Assertions

- `mobe agent create` makes the Agent with its preferred program before anything
  runs.
- Claude, Pi and Codex each start in a terminal, are reported as running, are
  `online` in `mobe message targets`, and run in the configured folder.
- Nickname, folder, arguments and the model connection are saved exactly.
- Each program answers a message in the same conversation with the demanded word.
- [REAL ENV] Pi applies the skill of its project: the reply has the word that
  only that file has.
- [REAL ENV] Two messages, the second sent while the program is busy: exactly two
  replies, in the order of the messages, and none after both are acknowledged.
- Another program for the same Agent: one record, the same address and creation
  time, and the same adapter binding. The start answer has `harnessHandover` with
  the previous program, its session and `contextCarriedOver: false`; the first
  start has none. `lastHarness` follows. The Agent answers on the new program.
- [REAL ENV] The token told to the first program is unknown to the second.
- Another model for the same program: no `harnessHandover`, the new model is
  saved, and the Agent answers.
- After `kill -9` the daemon reports the program as not running and keeps the
  Agent and its session. Nothing restarts it by itself. The next message starts
  it as a new process in the same session, and it is answered.
- [REAL ENV] Lark: the adapter for the dedicated test App reaches `online`,
  the inbound user DM gains the `OnIt` reaction, and the pinned agent
  demonstrably receives it (the probe nonce appears in the pinned worker's
  own session transcript).
- [REAL ENV] `lark.agent-image-outbound`: in the pinned agent's Lark turn,
  its `mobe message send --image` produces a user-visible native `image`; downloading
  that message as the user yields bytes identical to the disposable PNG, and
  the agent transcript carries matching route-delivery evidence.
- [REAL ENV] `lark.agent-file-outbound`: in the same turn, its `mobe message send
  --file` produces a user-visible native `file` with the nonce-bearing name;
  the user download is byte-identical to the disposable source and the agent
  transcript carries matching route-delivery evidence.
- [REAL ENV] `lark.harness-reply-attachment-rejected`: because
  `harness_reply` remains text-only, non-empty `resourcePaths` on
  `message.reply` is rejected loudly as
  `MESSAGE_REPLY_RESOURCES_UNSUPPORTED` before lookup/ack, with no reply
  queued. Attachments must use the independent route commands above; none
  may be silently discarded.
- [REAL ENV] The user receives the agent's reply as a native Lark message
  in the same DM, correlated to the original inbound message (PR #110
  contract).
- [REAL ENV] The bridged reply's sender-side terminal record reads
  `fetched` with reason `ACK_RECEIVED`, held by the sender daemon (the adapter worker is a supervised local
  transport endpoint, not a second inbox).
- `mobe agent stop` ends the process, removes the saved start settings and shows
  the Agent as offline. The Agent itself stays.
- After a daemon restart the other Agents run again and the stopped one does not.
- No App secret and no raw Lark identifier is in any report line.
- Every line and the summary is `PASS`, `FAIL` or `BLOCKED`. The exit code is
  0, 1 or 2.

Run:

```sh
uv run python contract/e2e/run-all-harness-lifecycle.py
uv run python contract/e2e/run-all-harness-lifecycle.py --scripted-model
# only on checkouts predating PR #110 (no reply bridge yet):
uv run python contract/e2e/run-all-harness-lifecycle.py --skip-reply-bridge
```
