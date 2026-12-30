# Provider-key daemon methods (IPC, r3)

## Gateway service startup

Only local operators can call `user.provider.list`, `user.provider.catalog` and `user.provider.models`. These methods accept an optional `connectOnly` field. Its only valid value is the JSON literal `true`. A value of `false`, a different type, an unknown field or use on any other method (including `user.provider.login.status`) fails parameter validation before dispatch. The same rules apply over IPC and HTTP.

| Method | Example of an automatic read |
| --- | --- |
| `user.provider.list` | `{"provider":"example","connectOnly":true}` |
| `user.provider.catalog` | `{"includeDirectory":true,"connectOnly":true}` |
| `user.provider.models` | `{"harness":"codex","connectOnly":true}` |

With `connectOnly: true`, a read uses the current gateway. An offline gateway returns `SERVICE_UNAVAILABLE` with `data.reason` set to `gateway-offline` before any service lock, service status command, installation, start or wait for startup. Losing the connection during the read also leaves the service stopped. A separate GUI inspection may query service status. The daemon still checks the loopback address, private receipt, process identity and version before sending management credentials. An identity failure returns `gateway-identity`. A verified running gateway can still initialize its management key and private record. The option applies to one request and never grants permission to another caller.

Omission preserves the existing service behavior for CLI and older clients. The GUI sends the field on automatic reads. Explicit approval allows one list or model request to omit it. The directory request always includes it. Directory failure preserves the current list and disables editing. A rejected list does not trigger a directory request.

For an older daemon, only a matching HTTP 400 error receipt with `INVALID_ARGUMENT` and `dispatch: "not-dispatched"` on a restricted read offers manual compatibility. With new approval, the GUI can send one list-only or model request with the original filter or harness and omit the field. A list-only result leaves the directory unavailable. The GUI never retries automatically or falls back for directory reads, unknown dispatch, timeouts, a mismatched method or a catalog digest mismatch. See [service consent](../../docs/design/magpie-service-consent.md).

## Model account requests

`user.provider.models` requires `harness` for a local operator and returns `{models}` without accounts, key references or configuration. For Claude Code (`claude`), Codex and Pi the daemon intersects the current gateway's visible IDs with enabled, ready, exposed chat models and listed groups. It preserves the complete ID including any group prefix. Jev only receives instance-qualified entries from the decision catalog. Reading the list performs no upstream inference. The action of selecting a model edits the member draft. Publication still uses `agent.model.configure` and revalidates the selection. A successful empty list and an unavailable gateway are distinct outcomes. A malformed provider, model or group row is skipped instead of failing the whole read, and the result then carries `partial: true`; a directory that is not an object with a provider list, or that reports a file error, still fails.

When any `user.provider.*` account request fails for a reason without its own error code, the daemon answers `SERVICE_UNAVAILABLE` with `data.reason` set to one of: `gateway-timeout`, `gateway-response`, `gateway-offline`, `gateway-identity`, `gateway-discovery`, `gateway-address`, `directory-invalid`, `directory-file-error`, `authorization-rejected`, `management-unavailable`, `service-missing`, `service-unavailable`, `service-manager-unavailable`, `private-state-invalid`, `private-state-unavailable` or `unknown`. A reason added later is answered as `unknown` until it is listed. Every failed account request also writes one `provider.request.failed` warning to the daemon log with the action, the answered code, the reason and the gateway HTTP status only; parameters, secrets and upstream text are never logged or returned. A partial model list writes `provider.models.partial` with the harness and the number of returned entries. Authenticated management reads wait at most 6 seconds, writes 15 seconds and unauthenticated probes 2 seconds.

`user.provider.update` is a local operator write with no automatic retries. The optional directory includes an opaque `revision` on ordinary entries, plus `canEditModels` and, when editable, `selected` model IDs. Send the exact provider ID and the snapshot's `expectedRevision` with either `action=remove` and `confirm=true` or `action=save` and `settings` containing the exposure mode, selected models, ordered fallback references and `unlisted` flag. Selection mode requires a nonempty list. Other modes require an empty one. New fallbacks must resolve to an enabled model or a current routing group.

Optional `settings.windows` entries each specify the ID of a listed model and a positive integer `tokens` limit. The daemon merges these overrides with the current gateway values and preserves unmentioned limits. Context size describes the window advertised to clients. It does not establish upstream capacity.

Optional `settings.preferences` entries target distinct, listed model IDs. Each entry contains `id` and one or more changes. Use `name` to set a display name or an empty string to restore the original. Set `images` to a boolean or send `resetImages: true` to restore the vendor setting. The two image options are mutually exclusive. An `output` value is a positive token limit. Other models' output limits remain in place. The effective output can be capped by the context window.

For a directory model, `defaultName` is the name before an override and `imageOverride` indicates a user choice. The `efforts` array lists selectable reasoning levels, while `selectedEfforts` reports the current selection. When `unknownEfforts` is true, the vendor has not supplied a list. Send only levels present in the directory in a preference's `efforts`. An empty selection suppresses the reasoning field for known levels or clears the manual choice for unknown ones. These changes travel in one Magpie save with the model selection and fallback order. The daemon checks both the reply and a fresh read before reporting success. The member picker still receives only read-only model choices.

Removal applies to the entire entry. Magpie hides subscription entries and retains their sign-ins. Key-backed entries are removed with their keys. The daemon rejects managed and ambiguous targets, outdated observations and unsafe edits. It takes the local grant lock, verifies the current snapshot before writing, and checks the management response and a second read. The revision guards the visible state only. Magpie itself and other homes can edit concurrently. A lost response or conflicting readback means the result is unknown. Refresh before deciding whether to submit a new change. Editing an existing entry cannot redirect a credential to a different endpoint.

For a new custom entry only, use `action=create`, a new lowercase provider ID, and `custom` with `label`, `protocol`, `baseUrl` and `models`. Supported protocols are chat, responses, anthropic, gemini and decide. Use an HTTPS URL or an HTTP loopback IP with no user information, query string or fragment. An optional top-level write-only `secret` goes directly to Magpie. Creation cannot overwrite an existing entry. No credentials or endpoint URL are returned by the operation. All three actions return the confirmed provider ID and action.

`user.provider.list` accepts an optional `provider` filter and returns the gateway's provider IDs, account and key references, and their enabled state. Each row may also include `icon`, a Magpie built-in icon name matching `^[a-z0-9][a-z0-9-]{0,63}$`. The daemon omits missing, generic and malformed names, custom file references and source URLs. Clients resolve names against bundled assets only and fall back to the provider initial when an icon is unavailable. The name has no effect on identity or permissions.

`user.provider.catalog` allows a local operator on a serving daemon to read the directory. It accepts `{}` or the optional fields described here and returns `{choices, capabilities}`. Both lists are required. Their rows are closed objects with all fields required. An optional boolean `includeDirectory` requests display metadata from the same management read. Omission or false keeps the original response.

With `includeDirectory: true`, the additional `directory` contains ordered `providers`, admitted `presets` and, when available, routing `groups`. Join these to existing rows by exact provider ID. Display names, host labels, model IDs local to each provider, exposure flags, ordered fallback references and group IDs come from Magpie. The daemon omits unavailable lists or limits. An empty array means a known empty list. Positive `context` and `output` limits are measured in tokens. The optional `mode` reports all, selected, best in family, free only or usage only. `ready` reports gateway configuration readiness without testing upstream connectivity. Action authority remains exclusively in the capabilities and method admission. The daemon does not persist this directory or forward raw endpoints, key material, request headers, sign-in state payloads or proxy settings.

Routing groups retain the exact gateway ID, including `group/` for configured groups and `auto/` for automatically discovered groups.

- `choices` lists confirmed presets (`kind: "api-key"`) and sign-in targets (`kind: "subscription"`) as `{provider, label, kind}` using the exact `provider` identifier accepted by `user.provider.login`, without vendor endpoints, raw metadata or remote images.
- `capabilities` lists each configured provider as `{provider, canImportKey, canAddAccount, canSetEnabled, keys: [{keyId, canRemove, canSetEnabled}], accounts: [{accountId, canRemove, canSetEnabled}]}`. Provider and key switching does not depend on the Magpie version. Individual subscription accounts report `canSetEnabled: false`. Rows managed by a service grant and rows with ambiguous ownership disable all actions.

Use `user.provider.login` with `kind=api-key` and a write-only `secret` to add a key, or `kind=subscription` to begin sign-in. `user.provider.login.status` reads progress by `operationId`. `user.provider.login.callback` accepts a write-only callback URL; for a Claude sign-in it answers `MODEL_CONFIGURATION_CONFLICT` and sends nothing to Magpie, so that sign-in is finished on the computer running Magpie. When Magpie does not name the program of a sign-in, it answers `TARGET_NOT_FOUND` and sends nothing either. `user.provider.login.cancel` acknowledges a cancellation request, including one for an absent operation. Use `user.provider.logout` with `provider` and exactly one of `keyId` or `accountId`. The daemon confirms removal by reading the gateway again. `user.provider.rotate` has retired.

An unreadable or corrupt grant ledger makes ownership uncertain. In that case `user.provider.catalog`, `user.provider.login`, `user.provider.logout` and `user.provider.setEnabled` return `PROVIDER_STORE_UNAVAILABLE` with `data.reason = "grant-ledger-unreadable"`, even if the gateway directory is empty. No mutation is attempted. The error carries neither the path nor the ledger contents. Restore readable local state before retrying. A missing ledger on first use is valid.

The serving daemon exposes `user.provider.setEnabled` to a local operator over IPC or HTTP. It accepts exactly one of two request shapes.

| Scope | Required fields |
| --- | --- |
| `provider` | `provider`, `scope`, `enabled` |
| `key` | `provider`, `scope`, `keyId`, `enabled` |

An already matching target needs no write. Otherwise the daemon checks the reply and independently reads back the target on the same gateway. Success returns the same fields with the observed boolean. Missing targets return `TARGET_NOT_FOUND`. If the Magpie entry lacks the field to change, nothing is sent and the daemon returns `UNSUPPORTED_CAPABILITY`. It returns the same code if Magpie has no such interface. `user.provider.update` follows both rules. Refusal to disable or remove the last active key returns `MODEL_CONFIGURATION_CONFLICT`. After an uncertain write (`SUBMIT_OUTCOME_UNKNOWN`), refresh the directory before taking any further action. Clients never retry this mutation automatically.

Attempting to import a key, begin sign-in, toggle enabled state or remove a key/account on a grant-managed or ambiguously owned row is refused with `MODEL_CONFIGURATION_CONFLICT` (mapped from `ModelProviderError("managed_provider")`) without mutating the gateway or returning write-only inputs. Existing CLI and older clients receive `MODEL_CONFIGURATION_CONFLICT` on those writes. Callers should avoid automatic retries and re-read `user.provider.list` and `user.provider.catalog` to observe current ownership and allowed actions.

API key login adds the key to an existing provider or creates the requested Magpie preset with its first key. An unknown ID returns `TARGET_NOT_FOUND`. For create-only login, set the optional `new` boolean to `true`. If the ID exists, the daemon returns `MODEL_CONFIGURATION_CONFLICT` before sending the key. Subscription login does not accept `new`.

`user.provider.login.status` accepts an optional `waitSeconds` (0 to 900, local IPC only; the HTTP projection refuses it). With a positive value the daemon parks the read and answers on the first of three conditions: the flow reaches a terminal state (`done`, `failed` or `canceled`); `verificationUrl` or `userCode` differs from the read at the start of this wait, which includes a flow that starts `installing` and then gets its URL; or the wait runs out, which returns the flow as it is. A client that disconnects ends the wait. The IPC server keeps the request open for `waitSeconds` + 15 seconds. Without `waitSeconds`, or with 0, the method reads once.

The daemon holds one lock across the catalog check and save. Magpie's UI, CLI and another home can write concurrently outside that lock and create a `-2` copy. If the returned directory cannot confirm a single addition at the requested ID, the daemon reports `SUBMIT_OUTCOME_UNKNOWN`. Inspect the directory before retrying. There is no minimum Magpie version: the reply and a fresh read must both show the new entry. The Linux integration check runs against `0.1.7042`.

The current schemas and examples are in `contract/daemon-request/openapi.json`.
The daemon returns `METHOD_NOT_FOUND` for `agent.provider.allow`, `agent.provider.revoke`,
`agent.provider.status`, `agent.provider.logout` and `agent.secret.provider-write`.
The previous declarations are recorded in `docs/design/provider-key-contract-freeze-2026-11-03.md`.
Existing grants and saved keys still participate in worker launch. Record and envelope
formats are in `contract/identity/provider-keys.md`.

### Read the impact of a model account change

`user.provider.impact` is a local-operator read over IPC or HTTP. It only uses the running gateway and an existing verified admin authorization. It never creates or repairs that authorization. Supply a provider and one explicit target. Disable accepts provider scope or key scope with keyId. Logout accepts key scope with keyId or account scope with accountId. The request does not accept connectOnly or a secret.

The result echoes the target and distinguishes change, refusal, lastEnabled and completeness. Only disabling the entire provider can put a currently selectable binding in affected. Key or account changes can only put it in possible. The preview includes the current owner's saved local Agent members. A missing choice or unresolved route makes the result incomplete. An empty incomplete result cannot establish that the change is harmless. Another home and other programs using this gateway are outside this inventory.

impactVersion identifies the snapshot for comparison. This read does not authorize a mutation. For logout and disabling only, pass the exact impactVersion to the matching write. Enabling with a version fails with INVALID_ARGUMENT. A mismatch or a vanished target fails with PREVIEW_STALE before any write. Repeat the preview and obtain new consent. Do not retry without the version. Legacy unversioned calls keep their prior behavior.

The local mutation lock covers comparison, mutation and confirmation using one management session. External gateway writers do not share this lock. A replacement with identical visible configuration may be indistinguishable. A confirmed versioned write returns either unavailable (only newly unselectable member choices) or impactAfter set to unknown if the directory could not be fully checked. SUBMIT_OUTCOME_UNKNOWN means the write itself is uncertain. Do not automatically repeat it. No automatic logout or switch follows a read. A missing authorization or unavailable gateway fails with SERVICE_UNAVAILABLE. An unreadable grant ledger fails with PROVIDER_STORE_UNAVAILABLE.

## Authority gate (freeze §8.7)

The freeze names the switch `provider_keys.authority`; that is its logical name. It is
persisted in `H/settings.json` as the camelCase section `providerKeys` with key
`authority` (like `forwarding`):

```json
{"providerKeys": {"authority": "owner-keys"}}
```

One reader, `mobe.core.edge.adapters.provider.provider_key_management.storage.gate.authority`, serves managed-worker launch injection and the legacy `agent.secret.*` adapter. It is read
on every use, never cached, and has no environment override and no writer.

| `settings.json` | Authority |
| --- | --- |
| no home, no file, no `providerKeys` section, or no `authority` key | `legacy` |
| `authority` exactly `"legacy"` or `"owner-keys"` | that value |
| unreadable or non-JSON file, non-object top level or section, any other value | refused, `PROVIDER_STORE_UNAVAILABLE` |
| a top-level `provider_keys`, `provider_keys.authority` or `providerKeys.authority` key (the logical name spelled literally) | refused, `PROVIDER_STORE_UNAVAILABLE` |

On a refused gate, launch reports `AGENT_SECRET_RESOLUTION_FAILED`, and the
legacy `agent.secret.*` adapter applies its §8.5 mapping.

The paired page catalog follows the page methods under the paired-app decision (#2429). A verified, negotiated paired page acts for its user. Ordinary remote peers do not acquire local operator authority. The legacy phone catalog is unchanged.
