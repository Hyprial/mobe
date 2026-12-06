# Agents and models

Use a signed-in, serving mobe home. Confirm the host, agent name, harness, model provider, and exact model ID with the user. The harness runs the agent; the provider serves the model. The harness running this public skill does not have to be the harness selected for the new agent.

## Create or find the agent

```text
mobe agent list --json
mobe agent create --name NAME --provider PROVIDER --model MODEL_ID --preferred-harness HARNESS --json
```

Replace uppercase placeholders with real values before running; use a name not already in the list for `create`. Keep the returned `agent.uri` for messaging and reports. An agent record does not prove that a harness process is running.

## Give that agent model access

- **Native authentication:** if the selected harness already has compatible native login material, the user can explicitly import it for one agent. For example, run `mobe agent provider login codex --actor NAME` for a Codex agent. The argument to `provider login` is the harness, not the model vendor. Use `mobe agent provider login --help` for the supported inputs and scope. Don't set a global default, replace stored credentials, or copy files between homes to work around a refusal.
- **API key:** confirm that the selected provider and harness support the requested model and the key's environment variable. Check `mobe agent secret provider-write --help` and `mobe agent provider grant-key --help`. Save the user-approved key into one named entry with `mobe agent secret provider-write ENTRY --field apiKey` using a trusted **non-TTY stdin** source that supplies one line. Grant only to the intended agent:

  ```text
  mobe agent provider grant-key --actor NAME --entry-id ENTRY --field-name apiKey --environment-name KEY_ENV --grant-id GRANT --revision 1 --json
  mobe agent secret list NAME --json
  ```

  This is a new grant example; do not reuse `1` to replace an existing grant. Never put the key in argv, terminal history, chat, or committed files. Verify the grant metadata without reading the secret back.
- **Saved model connection:** check `mobe agent model --help` on the installed version. If supported, use the exact connection reference and the current revisions shown by the product, not a guessed connection, model or revision. Check `mobe agent model status NAME --json` to read back the configuration. A saved binding is not a running agent or a successful model request.

## Start, verify, or stop

```text
mobe agent start HARNESS --name NAME --headless
mobe agent list --json
mobe agent stop NAME --json
```

Run `stop` only when asked; it is not part of verifying a start. For a new start with a different provider or model, check `mobe agent start --help` and confirm the configuration change first. Verify that the chosen harness is available to mobe. For Pi workspace trust, use the installed command's help and get permission for the exact working directory before approving it. Report the actual run state from the list. If the user wants to verify the model end to end, send one authorized test request as the user using [Messages](messages.md) and look for an actual reply; registration, credential import, and startup alone do not prove model access.

## Reattach to an interactive session

Run `mobe agent cell show AGENT --json` to check which member needs attention. In `snapshot.members`, find the member by name. When its `terminal.status` is `blocked`, `statusKind` can identify a permission prompt, question, or authentication prompt. `statusSinceMs` gives the start of the reported state in Unix milliseconds. A missing or null status means the terminal state is unknown.

Run `mobe agent tui attach AGENT` on the same machine as the running member. For a named member, add `--member MEMBER`. The viewer needs a local TTY for both input and output. With redirected input or output, or with `--json`, the command returns `terminalState` and `attachCommand`. Run the returned `attachCommand` in a terminal on that machine to open the viewer.

Press `Ctrl+\` to detach the viewer. The Claude, Pi, or Codex member keeps running and you can attach again later. If the program exits, the session stays stopped until you explicitly resume it. Run the command for the original harness with its saved `sessionRef`, adding the same `--member MEMBER` if applicable. For Pi, confirm the working directory and its approval before resuming.

```text
mobe agent start claude --name AGENT --resume SESSION_REF
mobe agent start pi --name AGENT --resume SESSION_REF --cwd APPROVED_DIRECTORY -- --approve
mobe agent start codex --name AGENT --resume SESSION_REF
```

For Codex, use the retained thread ID exactly. Attach opens the member’s TUI, not its app-server. Do not pass `--remote` or disable approvals: mobe owns the connection and the member needs approvals for its tools.
