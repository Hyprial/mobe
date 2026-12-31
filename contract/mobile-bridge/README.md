# Mobile bridge errors

The native mobile bridge serializes `BridgeError` for the bundled WebView. An error can be returned by a bridge command or carried in the `error` field of the disconnected `shellState`.

| Source | `code` | `dispatch` | Behavior |
| --- | --- | --- | --- |
| The mobile client returns a local `ClientError::Transport` | `HOST_BRIDGE_TRANSPORT_ERROR` | `not-dispatched` | The bridge maps the client error to a `BridgeError`. A failed `invoke` with this pair retires the GUI backend connection and refreshes `shellState`. |
| A successful invocation leaves its session closed | `HOST_BRIDGE_TRANSPORT_ERROR` | `not-dispatched` | The controller retires the session generation and records the error in disconnected `shellState`. The command returns the successful result. |
| A write loses its response and the outcome is unknown | `IPC_TIMEOUT` | `unknown` | The GUI retires the connection and refreshes `shellState`. Reconciliation follows the existing write path. |
| The PC daemon returns a wire error | Daemon `code` | Daemon `dispatch` | The bridge carries through `code`, `dispatch`, `message` and `data`. The daemon request catalog defines method error declarations. |
| The stream catalog pin disagrees with the active session | `CATALOG_MISMATCH` | `not-dispatched` | Stream startup fails closed without opening SSE delivery, and the GUI refreshes `shellState`. |
| Suspend or teardown interrupts an in-flight `mobile_stream_open` | `STREAM_CANCELLED` | `not-dispatched` | The newly dialed stream is closed immediately without being registered so stale handles never survive suspend. |
| Mobile SSE stream quota is exhausted | `DAEMON_UNAVAILABLE` | `not-dispatched` | Enforces one active stream per binding/generation and bounded in-flight opens while reserving capacity for unary writes. |

The GUI returns the original error code to the caller and issues the invocation once. The local transport recovery rule matches `HOST_BRIDGE_TRANSPORT_ERROR` with `not-dispatched`. An unrecognized code follows the normal error path for its dispatch state. A missing or unrecognized `dispatch` normalizes to `not-dispatched`. The `unknown` dispatch state independently triggers recovery so the caller can reconcile the result.

## Pairing and draft scope (`bindingScope`)

After a successful handshake with a verified pairing, both the default phone controller and the single-host controller include a nonempty, opaque `bindingScope` string at the top level of the `connected` snapshot. All other states omit the key. Older bridges and snapshots without a verified binding can omit it even when connected.

The phone keeps separate scopes in memory for each target. Reconnecting to the same target with the same owner and pairing reuses the scope even when `descriptor.generation` changes. A confirmed re-pairing, revocation, missing or replaced credential, owner change or controller restart invalidates the previous scope.

Use the scope only for equality checks. It contains no credential material, grants no authority and never goes on the daemon wire. Keep it in memory. Before restoring an unsent draft, match the target, owner and scope and revalidate the organization, conversation and membership. Skip restoration if any required identity is missing, including on older bridges that omit `bindingScope`.

Both controllers check the active binding before dialing a subscription, registering the stream or deleting a credential after revocation. Before dialing, the default phone checks the introduction first. A temporary vault read failure during subscription setup on the phone returns `VAULT_ERROR` and preserves the scope. If the daemon has already revoked the current binding and the vault read fails, the phone reports the revocation, retires the connection and streams and invalidates the scope. It leaves the unverified credential untouched. A missing or replaced credential retires the old connection and streams with `PAIRING_REQUIRED` and `not-dispatched`. The previous scope stays invalid even if the original credential is restored before reconnection. A late stream response for a retired generation cannot register a stream or remove the new credential.

When `pair-status` returns `PREVIEW_EXPIRED`, the bridge exits the wait and exposes the wire error in `unpaired.lastError`. Only `data.reason = pairing-rejected` identifies an explicit rejection. A transport timeout keeps the request in `pairing_pending`. The user can leave the wait through `disconnectHost`, which returns `disconnected` and stops local polling.

## Account name (`ownerName`)

`hello-ok.ownerScope` is an opaque account id. Clients use it as a key and never show it.

- A client that lists `"owner-name"` in the `hello` `capabilities` receives an optional `ownerName` string in `hello-ok`: the username the PC account page shows. The daemon omits it when it knows no username or only the account id.
- `owner-name` adds no method. It is not echoed in `hello-ok.capabilities` and does not change `revision` or `catalogDigest`.
- Apps that do not list it receive the same `hello-ok` as before. This matters because installed apps reject a `hello-ok` that carries an unknown field.
- A daemon that negotiates capabilities but does not know `owner-name` ignores it. An older daemon, such as 0.5.6.2, rejects any `hello` that carries `capabilities`; the app then repeats the `hello` without them. In both cases the app connects and shows 「我」.

A local per-method compatibility refusal uses `METHOD_INCOMPATIBLE` with `not-dispatched`. It does not retire unrelated methods.

## Per-method compatibility and negotiated metadata

The unary session and every subscription connection request the optional `method-metadata-v1` capability together with `server-stream`. Both must request it: the catalog a daemon returns, and so `catalogDigest`, may depend on it, and a subscription whose digest differs from the session's is refused. A daemon that does not return this capability keeps the existing v1 descriptor behavior. Metadata fields are used only when the capability is negotiated; older daemons can leave them absent and older clients do not request them. A method that carries one of these fields without negotiation is disabled; the other methods are not affected.

- Negotiated methods may carry `confirmation`, `preview`, `previewOf`, and `timeoutSeconds`. Confirmation and preview-pairing fields participate in `revision` and `catalogDigest`; `timeoutSeconds` does not. After negotiation, the legacy unary identity-field blocklist is not applied to business params; daemon method declarations own that validation. Without negotiation, the existing blocklist behavior is unchanged.
- A descriptor revision inconsistency disables only the affected write or stream. An unpaired read remains callable and records a diagnostic. Preview metadata must match the daemon's declared object shape and confirmation profile; malformed or unrecognized confirmation metadata disables the affected writes and every member of the preview/execute group, while an unpaired read remains usable. One preview may serve multiple execute methods, and incompatibility on any side disables the whole group.
- A daemon `VERSION_MISMATCH` for a specific read disables that read (and its preview/execute partner, if any) without disabling unrelated reads or writes. The same rule already applied to writes.
- `not-ready`, an unverified write, and `incompatible` are distinct states. Temporary unavailability does not produce a version-skew notice.
- A positive finite `timeoutSeconds` value is capped at 120 seconds and the client adds at most 10 seconds of transport margin. Invalid, non-numeric, non-positive, or missing values use the configured request default (15 seconds by default). A bad value does not reject the catalog. A JSON number outside the representable range, such as `1e400`, makes the whole response unparseable and is outside this fallback rule.
- These checks validate descriptor self-consistency and runtime mismatch responses. They do not compare a daemon schema with a separate compile-time client schema.

Every write has a transport `operationKey` in its envelope. After any reconnect, the session uses the same active descriptor to insert a business `params.idempotencyKey` only when that field is declared in the method's `paramsSchema`; otherwise business params are sent unchanged. An unknown write result is never automatically resent. Once a write has been sent, a failure to save its outcome locally is also reported as `unknown`, never as `not-dispatched`. Reconciliation remains limited to the declared lookup path; unsupported lookups leave the write unknown rather than marking it retryable.

## Server-stream subscriptions (`daemon.subscribe`)

Foreground mobile clients may negotiate the optional `"server-stream"` capability in the `hello` handshake.

- Legacy clients that omit `capabilities` receive the 8-method unary `LEGACY_MOBILE_WHITELIST` without `capabilities` or method `mode` fields; the stream capability does not change their `revision` and `catalogDigest` values. Admitting `targets` (2026-12-20) added one unary method, so the legacy digest changed once.
- Clients advertising `capabilities: ["server-stream"]` receive `capabilities: ["server-stream"]` in `hello-ok` together with read-only `daemon.subscribe` (`mode: "server-stream"`). Both `revision` and `catalogDigest` bind non-unary `mode`.
- Unary `request` frames reject `daemon.subscribe` (`METHOD_NOT_FOUND` without negotiation, `INVALID_ARGUMENT` after negotiation).
- A `stream-request` may include the method `revision` from the negotiated catalog. The listener rejects a non-string value with `INVALID_ARGUMENT` and a stale revision with `VERSION_MISMATCH` before opening a subscription.
- Each subscription opens an isolated Tailcat connection with its own `hello` handshake and sends one `type: "stream-request"` frame. After the PC confirms `type: "stream-open"` (`mediaType: "text/event-stream"`), the connection carries only raw UTF-8 SSE bytes (`event:` / `data:` frames capped at 4 KiB and `: ping` heartbeats) and never accepts another command.
- A mobile stream carries `agents` or `groups` notices only when the session negotiated `method-metadata-v1` and the request asks for them with `agents: true` or `groups: true`. For every other phone the daemon ignores both parameters and the sequence stays contiguous.
- The native bridge exposes pull-based `mobile_stream_open`, `mobile_stream_read`, `mobile_stream_close`, and `mobile_suspend` commands so SSE reads never block serial write RPCs and at most one chunk is in flight.
- Switching PC, disconnecting, suspending/backgrounding, or revoking authorization immediately cancels active streams and closes their underlying connections. Background APNs/FCM wakes may only trigger foreground revalidation, resubscription, and history catch-up; payloads never carry message bodies or conversation IDs.

## Pairing rejection

During the original code's lifetime, only a `pair-status` request matching the rejected code,
target computer and authenticated phone receives `PREVIEW_EXPIRED` with
`data.reason = pairing-rejected`. The bridge returns to the unpaired screen. The phone may
then scan a new code. Other invalidated codes retain `pairing-expired`. A transport failure
leaves the decision unknown. A rejected code cannot obtain a bearer or consume attempts
against the next request. The daemon keeps the forwarding entry available until the last
live receipt expires, unless another request or active pairing still needs it.

## Methods of a paired phone (daemon side)

A paired phone that negotiates `method-metadata-v1` is its user: it has the methods, parameter rules and result rules of the desktop page. This capability and `server-stream` are negotiated separately; a session without `server-stream` lists no stream method.

- The daemon builds `methods` from the page's method table and checks every call against the same table. A method added to the page needs no entry for the phone. Methods that are not exposed to the page answer `METHOD_NOT_FOUND`.
- `verifiedWrites` lists every write that is callable at the time of the `hello`.
- The daemon verifies the pairing again for every request, supplies the user itself, and refuses a request that names one. Revoking the pairing refuses the next request and ends live updates at their next check. A change to another phone's pairing has no effect.
- A preview, its confirmation and a sign-in belong to the pairing that started them, across reconnects. Another phone, or a desktop window, cannot continue them. A new pairing of the same phone starts without them.
- Every write carries `revision` and `operationKey`. Only a method that declares `idempotencyKey` needs the parameter, and then it must equal `operationKey`. A `revision` sent with a read is checked too.
- Every method carries `timeoutSeconds`, 90 when it declares none. A call may take that long. After that the answer is `IPC_TIMEOUT` with `dispatch: "unknown"`, and the call may still be carried out.
- `dispatch` is `not-dispatched` only when the method did not run. For a write, `DAEMON_ERROR`, `SUBMIT_OUTCOME_UNKNOWN` and a result outside its schema are `unknown`.
- A numeric bound beyond 2^53-1 is left out of the published schema, because the canonical JSON of the digests cannot hold it. The daemon still applies it. `revision` and `catalogDigest` cover the schema as published.

[Shared samples](../fixtures/mobile-catalog/README.md) hold the digests of every method and the exact answers of an older phone.

Android and iOS packages ship the bridge and the GUI from the same release checkout. The installed WebView loads bundled `index.html`. Update the app as a unit. For local packaging with a prebuilt `gui/dist`, build those assets from the same source commit as the bridge.

See the [mobile verification plan](../../docs/guides/mobile-g1-g3-verification.md) for package and host-session checks, and [daemon mobile request access](../daemon-request/README.md#mobile-g1-conversation-access) for the PC-side contract.
