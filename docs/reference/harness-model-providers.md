# Harness model providers

Create a member with its harness, mode and an enabled logical model from the gateway catalog. These examples use separate names so each command creates a fresh agent. Replace `group/work` with an ID from your directory.

```sh
mobe agent start pi --name pi-worker --headless --model group/work
mobe agent start claude --name claude-worker --headless --model group/work
mobe agent start codex --name codex-worker --headless --model group/work
mobe agent start jev --name decider --model typesafe/jev-latest
```

An existing member starts with its saved binding. Use `mobe agent model status` to read the binding and cell revisions before changing the selection with `mobe agent model configure`. Jev requires headless mode and a model from an enabled TypeSafe instance. Its request can select another enabled model in that same instance. See the [migration guide](../guides/migration-provider-magpie.md).

## Reasoning effort

Use the official `--effort` option before `--` for Codex or Claude, with either
interactive or headless launches, including `--resume`:

```sh
mobe agent start codex --name codex-worker --headless --effort max
mobe agent start codex --name codex-worker --headless --resume <thread-id> --effort max
mobe agent start claude --name claude-worker --headless --effort low
```

| Harness | Accepted effort values |
| --- | --- |
| Codex | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra` |
| Claude | `low`, `medium`, `high`, `xhigh`, `max` |

Model/client support varies: accepting a level here does not promise that the
selected endpoint supports it. Codex's current protocol represents effort as a
nonempty string; the flag validates the known levels above. Pi, DSH and Jev reject
this flag.

The flag is encoded in existing launch `args`: Codex uses
`["-c", "model_reasoning_effort=\"max\""]`, Claude uses `["--effort", "low"]`.
Managed desired state retains it for restart; saved per-harness `harnessArgs`
can use the same native form. There is no new credential or environment source.
Inspect and change persistent groups with `mobe agent args show|validate|set|clear`.
These phase-1 writes are local-operator-only daemon requests, are not exposed
over HTTP, and never modify a process that is already running. Use
`mobe agent start ... --ignore-stored-args` to exclude stored groups from
one start without changing the stored map. The complete operator and migration
procedure is in [Manage persistent harness arguments](../guides/agent-harness-args.md).
P2 launches still use only their approved complete child environment.
An interactive launch's option is session-scoped; specify it again on a later
manual `start`/`--resume` when desired.

Codex applies explicit effort to the app-server and to thread start/resume;
Claude applies it to `CLAUDE_CODE_EFFORT_LEVEL` as well as its native arguments,
so provider defaults cannot mask an explicit selection. Combining the public
flag with a native effort argument after `--` is rejected. Existing native
argument lists retain last-option-wins precedence.

References: [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-reference),
[Claude effort](https://code.claude.com/docs/en/model-config#adjust-effort-level).

## Session resume

`mobe agent start --resume <session-id>` is strict: a missing native session is
an error and never becomes a fresh conversation. Interactive Codex resumes the
exact app-server thread and verifies readable history before registering it;
interactive Pi opens the exact native session and refuses create-if-missing.
Both require an existing agent and defer registry changes until a guarded
Agent-plus-Session commit succeeds.

```sh
mobe agent start codex --name worker --resume <thread-id> --cwd /moved/project
mobe agent start pi --name worker --resume <session-id> --cwd /project
```

## Interactive Codex launch

Native OpenAI Codex starts require an agent-owned credential before either Codex
process is launched. Seed it explicitly:

```sh
mobe agent provider login codex --actor worker
```

A missing, empty, non-regular, or non-0600 `auth.json` returns
`CODEX_CREDENTIAL_MISSING`. Its JSON `data.reason` and remediation are specific:

- `missing`: run `mobe agent provider login codex --actor <name>`;
- `empty`: run the same command with `--force`;
- `permissions`: run the reported `chmod 600 <path>` command;
- `not-regular`: manually replace the reported path with a non-empty 0600 regular
  file; provider login cannot replace a directory, symlink, or other special file;
- `shared-target`: restore the reported external target or change/remove
  `config.sharedCredentials.codex`; provider login only seeds the canonical agent
  credential and therefore cannot repair an external target;
- `inaccessible`: repair access manually and restore a non-empty 0600 regular file.

The agent-home authority runs this classification before runtime materialization.
After a shared target is repaired, the designated `auth.json` link is allowed by
the Codex native inventory so the next real start advances past credential setup.
mobe also disables Codex's startup update check by default so the update prompt
cannot block thread discovery; a later user-supplied
`-c check_for_update_on_startup=true` still overrides that default.

`mobe agent start codex --tmux` retains a failed pane only long enough to
capture its last output and then removes the session. A successful detached pane
does **not** have a durable inbox carrier and cannot receive Harness Network
messages; the CLI reports `CODEX_TMUX_INBOX_UNAVAILABLE`. For a persistent,
message-capable TUI, open your own tmux window and run the foreground launcher
inside it:

```sh
tmux new-session -s worker
mobe agent start codex --name worker --cwd /project
```

If startup reports `account/read failed` together with
`workspace routing discovery timed out`, check `HTTPS_PROXY` and the other proxy
variables in the runtime profile. Agent-home P2 filtering preserves approved
proxy variables; do not remove them from the daemon or worker environment.

## Interactive to headless switch

A member's binding selects interactive or headless mode. Stop the active session before changing modes. Read the current binding and cell revisions with `mobe agent model status`, then use `mobe agent model configure` to select the target mode and model. A fresh start uses that configuration. Resuming a saved session also requires its binding and native history to match.

| Harness | Interactive | Headless |
| --- | --- | --- |
| Claude | Supported by the native channel launcher. | Supported by the Agent SDK. |
| Pi | Supported by exact native session lookup. | Supported by the RPC worker. |
| Codex | Supported by exact `thread/resume` plus `thread/read`. | Supported by the app-server worker. |
| DSH | No interactive TUI connector. | Not supported: each launch mints a fresh worker MCP identity that cannot attach an existing DSH session. |
| Jev | No interactive runtime. | Not supported: requests are stateless. The bound TypeSafe instance supplies the default model and permitted overrides. |

## DeepSeek through a logical binding

Configure the upstream account in Magpie, select its enabled model or group at creation, and start the member with its saved binding. Upstream credentials stay with the gateway.

## Historical harness translations

The following table records the earlier vendor-specific launch path. Current logical bindings use Magpie.

| Harness | Translation |
| --- | --- |
| Pi | Native `--provider` and `--model` arguments. |
| DSH | `session.selectModel` after creating or resuming the worker session; public `deepseek` maps to DSH's `deepseek-official` route and the host-global default is not changed. |
| Claude | DeepSeek Anthropic endpoint and model environment (`ANTHROPIC_BASE_URL`, token, default model aliases, subagent model, and the context window below). |
| Codex | Responses custom-provider config overrides using `env_key = "DEEPSEEK_API_KEY"`; the key itself is never placed in config or argv. |

The earlier Codex integration accepted `deepseek-flash` for the `codex/deepseek` combination. The gateway catalog determines which model IDs a logical binding can select today.

## Historical Claude context window and compaction

Claude Code sizes its proactive auto-compaction from a context window it
derives from the model id. `deepseek-flash` is not an id it can resolve, so
MOBE states the two numbers at launch. Without them (2026-10-17 runtime
incident, six managed workers) a session grew to ~1,017,000 input tokens plus
a 32,000-token output reservation and was rejected at the vendor's 1,048,576
limit with no compact boundary anywhere in the transcript.

| Variable | Launch value | Meaning |
| --- | --- | --- |
| `CLAUDE_CODE_MAX_CONTEXT_TOKENS` | `1048576` | the window the model actually has |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | `200000` | where auto-compaction runs, inside that window |

This applies to every Claude launch shape — the daemon-managed Agent SDK
worker (a fresh session and a resume alike) and the interactive CLI — for
`--provider deepseek`. Auto-compact itself is left at
its default (enabled in current Claude Code): MOBE does not set
`autoCompactEnabled`, because doing so would override a user who turned it
off.

The Claude number is the vendor's observed rejection limit (2²⁰) rather than
the round `1_000_000` in pi's registered catalog entry for the same model
(`pi_model_definitions`): the two serve different consumers and are
deliberately not unified — pi prices and sizes its own sessions, while this
value must match what the endpoint actually enforces for Claude Code.

To choose your own numbers, export either name in the daemon environment (or
in the launch environment for a CLI launch). A value that is already present
wins over the default, and a blank one counts as unset — the same rule as
`MOBE_ANTHROPIC_BASE_URL` / `MOBE_OPENAI_BASE_URL`. Both names are in
the child-environment vocabulary, so an exported value reaches
daemon-managed workers instead of being dropped during composition.

Only models with a known context window receive these defaults. Native Anthropic
launches use the context window selected by the harness.

The October member gateway has been retired. For an agent that previously used
`--provider mobe`, configure the model in Magpie and select its exact logical ID
in the agent's model binding.

## Model routing proposal (not implemented)

The former `start --tier` flag selected a static harness, vendor and model at launch. Current clients can bind a gateway group by its qualified ID. The proposed
[`start --router` integration](../design/design-model-router-integration-2026-10-09.md)
describes agent-owned profiles, session preservation, and reuse of the existing
Jev harness with bounded, non-retrying requests. Its flags and configuration are
design proposals, not supported commands in the current release.

References:

- [DeepSeek Claude Code integration](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/claude_code/)
- [DeepSeek Codex integration](https://api-docs.deepseek.com/quick_start/agent_integrations/codex/)
- [Codex configuration reference](https://developers.openai.com/codex/config-reference/)
