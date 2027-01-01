# Agents and models

Use a signed-in, serving mobe home. Confirm the host, agent name, harness, model provider, and exact model ID with the user. The harness runs the agent; the provider serves the model. The harness running this public skill does not have to be the harness selected for the new agent.

Two kinds of model access exist. A **device model account** is a provider account or key signed in on this device; every agent on the device can use it. A **per-agent native login** copies one harness's own login into a single agent. Prefer the device model account.

## Sign in a device model account

```text
mobe provider list --json
mobe provider login PROVIDER --subscription
mobe provider login PROVIDER --stdin --json
mobe provider disable PROVIDER --key-id KEY_REF --dry-run --json
mobe provider logout PROVIDER --key-id KEY_REF --dry-run --json
```

`list` shows the configured providers and the references used by `logout`. With `--subscription`, mobe shows a link and a code; the user completes the sign-in in the browser. With `--stdin`, the user pipes one key line from a non-interactive source; never put a key in argv, chat or terminal history. For a subscription account, use `--account-id ACCOUNT_REF` with `logout` instead of `--key-id`. The provider names come from the device, not from this skill; use the names `list` and `login --help` show. `mobe provider` is not `mobe agent provider` (below).

## Check local Agent impact before changing access

Use the exact target from `list`. To disable an entire provider, replace `--key-id KEY_REF` with `--provider-wide`. For subscription logout use `--account-id ACCOUNT_REF`. Never broaden the target when disabling one subscription is unsupported.

Run the matching dry run first. Explain `affected` and `possible` separately, including members and models. Flag the last enabled entry and any incomplete results. If the main Agent appears, warn that it may stop answering and the user may need to switch its model manually. Stop on a refusal. Ask for explicit consent before making a change. Keep the action, target and exact `impactVersion` from that preview.

```text
mobe provider disable PROVIDER --key-id KEY_REF --impact-version VERSION --yes --json
mobe provider logout PROVIDER --key-id KEY_REF --impact-version VERSION --yes --json
mobe provider enable PROVIDER --key-id KEY_REF --yes --json
```

Enable only after describing the scope and obtaining consent. Enabling has no preview. For `PREVIEW_STALE`, preview again and ask again. Never retry a write without its version. On `SUBMIT_OUTCOME_UNKNOWN`, verify current state before taking further action. Report newly unavailable models or an unknown follow-up separately from the write outcome.

## Create or find the agent

```text
mobe agent list --json
mobe agent create --name NAME --preferred-harness HARNESS --json
```

Replace uppercase placeholders with real values before running; use a name not already in the list for `create`. `--preferred-harness` records the agent's default harness. `mobe agent start` still needs the harness named, unless `--tier` chooses the harness (then `--model` is required); without either it is refused. `create` also accepts `--provider` and `--model`, but those only record a preference; the model the agent actually uses is the one saved with `mobe agent model configure`. A Claude, Codex or Pi start may name a Magpie model with `--model`: the daemon saves it through `agent.model configure` when the member has none, and refuses to replace a different saved model (use `mobe agent model configure` to change it). Keep the returned `agent.uri` for messaging and reports. An agent record does not prove that a harness process is running.

Each signed-in device has one **main agent** (主 Agent), named `mobe` unless the user renamed it. mobe creates it after sign-in, without a harness. `mobe agent list --json` marks it as the one row with `"main": true`, and `mobe agent list --main --json` shows only that row. Identify it by that marker, not by its name. It can be renamed, stopped and reset, but not deleted (`MAIN_AGENT_UNDELETABLE`).

Moving an agent to another device is temporarily unavailable: `mobe agent teleport` refuses every agent with `TELEPORT_RUNTIME_UNSUPPORTED` and changes nothing. If a device was upgraded in the middle of a move, run `mobe agent list` on both devices. If only one has the agent, keep that one. If both have it, start it on one device, check that its conversation and files are complete, and only then delete the other. If you are not sure, delete neither and never run both at the same time.

## Manage listing in an organization

Run these commands on the host that holds the Agent. Use the organization name or the `spaceId` shown by `ls`. Use the `spaceId` if names are shared.

```text
mobe agent org ls AGENT --json
mobe agent org remove AGENT ORG --json
mobe agent org add AGENT ORG --json
```

An Agent is listed by default in each organization the owner joins. `remove` hides it from the organization list and new-chat directory once other members' devices sync. Existing chats and messages sent to the full address still work. `add` puts it back. Both commands report the local save, and a repeated request reports `changed: false`.

## Choose the model

Read the current revisions, then save the exact model:

```text
mobe agent model status NAME --json
mobe agent model configure NAME --harness HARNESS --model MODEL_ID --binding-revision B --cell-revision C --operation-id ID --json
```

Use the binding revision (`0` for the first configuration) and the cell revision that `status` returns, and a new unique operation ID. An agent has one model setting. To use a saved model connection, add `--connection REF --config-revision N` with the values the product shows. If the result is unknown, read `status` again and retry with the same operation ID and exactly the same input. Configuring does not start the agent, and a saved binding is not a successful model request.

## Per-agent native login or key grant

Use these only when the user asks for them or the device model account does not cover the harness:

- **Native login:** `mobe agent provider login HARNESS --actor NAME` copies the selected harness's existing local login into one agent. The argument is the harness, not the model vendor. Use `mobe agent provider login --help` for the supported inputs and scope. Don't set a global default, replace stored credentials, or copy files between homes to work around a refusal.
- **Existing key entry:** an agent runs in a terminal and gets no stored key there. A granted model key refuses the start unless the agent has a Magpie model; a granted service key is only named in the start result (`warnings`). Grant a saved field only when the user asks for it.

  ```text
  mobe agent secret grant NAME --source user-provider --entry-id ENTRY --field-name apiKey --environment-name KEY_ENV --grant-id GRANT --revision 1 --json
  mobe agent secret ls NAME --json
  ```

  This is a new grant example; do not reuse `1` to replace an existing grant. Verify the grant metadata without reading the secret back.

## Start, verify, stop, or restart

```text
mobe agent start HARNESS --name NAME --detach
mobe agent list --json
mobe agent stop NAME --json
```

The agent runs in a background terminal. In a real terminal `start` opens its screen; add `--detach` (or `--json`) to stay out. Run `stop` only when asked; it is not part of verifying a start. There is no restart command: after changing the harness or model, stop the agent and start it again, with the user's approval. Check `mobe agent start --help` before starting with a different configuration. Verify that the chosen harness is available to mobe. For Pi workspace trust, use the installed command's help and get permission for the exact working directory before approving it. Report the actual run state from the list. If the user wants to verify the model end to end, send one authorized test request as the user using [Messages](messages.md) and look for an actual reply; registration, credential import, and startup alone do not prove model access.

## Rename, reset or delete

```text
mobe agent rename NAME NEW_DISPLAY_NAME --json
mobe agent reset NAME
mobe agent destroy NAME --yes --json
```

`rename` changes only the display name; the agent's ID, address and history stay.

`reset` returns an agent to the state of a freshly created main agent: it stops the agent and clears its harness choices, model bindings, launch settings, harness arguments and working directory. Its address, name, avatar, memory, conversations, groups and main-agent marker stay; pick a harness again afterwards. It works on every agent and is how the main agent, which cannot be deleted, goes back to no harness. The command shows what is cleared and kept and asks before it acts; a non-interactive run needs `--yes`, which you pass only after the user has confirmed that agent.

`destroy` permanently deletes the agent and cannot be undone: describe what will be lost and get the user's explicit confirmation for that agent first. The main agent refuses with `MAIN_AGENT_UNDELETABLE`; reset or stop it instead. While a deletion is in progress the agent is listed with the status `正在删除`. If a deletion stops, the agent keeps that status: run `destroy` again, show the user the new preview and get their confirmation again to continue. If it keeps being refused with `LIFECYCLE_OPERATION_UNSETTLED`, first make sure the agent's program has really ended, then ask the user to restart the daemon and confirm the deletion again. Never restart the daemon for this while that program still runs: its folder could be removed under it.

An agent session on the same host may run `reset` and `destroy` too, but only after telling the user exactly what will run and getting their yes in the conversation. The main agent can then run them itself. An ordinary member agent often cannot: its managed Claude session denies `mobe agent destroy`, and its Codex sandbox blocks the daemon connection. When a command is denied, give the user the exact command to run in their own terminal, or point them to the matching place in the mobe app.

## Reattach to a running member

Run `mobe agent cell show AGENT --json` to check which harness in the agent needs attention. In `snapshot.members`, find it by name (the default harness or an additional harness). When its `terminal.status` is `blocked`, `statusKind` can identify a permission prompt, question, or authentication prompt. `statusSinceMs` gives the start of the reported state in Unix milliseconds. A missing or null status means the terminal state is unknown, and never that the harness is ready. With a null status, `statusKind` can say why: `trust` means it is expected to wait for the user to decide whether to trust the folder, `starting` means it was started a moment ago, and `silent` means it has not reached its input box and may be waiting for the user. `trust` also appears with `blocked`. For `trust` and `silent`, give the user the attach command below; never answer the trust question for them.

Run `mobe agent tui attach AGENT` on the same machine as the running member. For an additional harness, add `--member NAME` with that harness's name. The viewer needs a local TTY for both input and output. With redirected input or output, or with `--json`, the command returns `terminalState` and `attachCommand`. Run the returned `attachCommand` in a terminal on that machine to open the viewer.

A new agy member stops at agy's own first setup (color scheme, then its terms of service with a data-collection choice) and, without a saved sign-in, at its sign-in. This happens once per member, also when a model was chosen for it. `terminal.status` is `blocked` with `statusKind` `question` or `auth`, and messages wait until it is done. Give the user the exact `mobe agent tui attach` command and ask them to finish the setup there. Never accept the terms or choose data collection for them.

Press `Ctrl+\` to detach the viewer. The Claude, Pi, Codex, or agy member keeps running and you can attach again later. If the program exits by itself, the next message for that member starts it again; a member that the user stopped is not started by a message. To start it yourself, run the command for the original harness with its saved `sessionRef`, adding the same `--member NAME` if applicable. For Pi, confirm the working directory before resuming: Pi continues a session only in the directory it was recorded for. Naming a directory does not approve it: Pi starts there without the directory's own settings, extensions, and skills. To load them, start with an explicit `--cwd DIRECTORY` and `-- --approve`, after the user has agreed.

```text
mobe agent start claude --name AGENT --resume SESSION_REF --detach
mobe agent start pi --name AGENT --resume SESSION_REF --cwd DIRECTORY --detach
mobe agent start codex --name AGENT --resume SESSION_REF --detach
```

For Codex, use the retained thread ID exactly. Attach opens the member’s TUI, not its app-server. Do not pass `--remote` or disable approvals: mobe owns the connection and the member needs approvals for its tools.
