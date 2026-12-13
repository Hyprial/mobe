# Mobile bridge errors

The native mobile bridge serializes `BridgeError` for the bundled WebView. An error can be returned by a bridge command or carried in the `error` field of the disconnected `shellState`.

| Source | `code` | `dispatch` | Behavior |
| --- | --- | --- | --- |
| The mobile client returns a local `ClientError::Transport` | `HOST_BRIDGE_TRANSPORT_ERROR` | `not-dispatched` | The bridge maps the client error to a `BridgeError`. A failed `invoke` with this pair retires the GUI backend connection and refreshes `shellState`. |
| A successful invocation leaves its session closed | `HOST_BRIDGE_TRANSPORT_ERROR` | `not-dispatched` | The controller retires the session generation and records the error in disconnected `shellState`. The command returns the successful result. |
| A write loses its response and the outcome is unknown | `IPC_TIMEOUT` | `unknown` | The GUI retires the connection and refreshes `shellState`. Reconciliation follows the existing write path. |
| The PC daemon returns a wire error | Daemon `code` | Daemon `dispatch` | The bridge carries through `code`, `dispatch`, `message` and `data`. The daemon request catalog defines method error declarations. |

The GUI returns the original error code to the caller and issues the invocation once. The local transport recovery rule matches `HOST_BRIDGE_TRANSPORT_ERROR` with `not-dispatched`. An unrecognized code follows the normal error path for its dispatch state. A missing or unrecognized `dispatch` normalizes to `not-dispatched`. The `unknown` dispatch state independently triggers recovery so the caller can reconcile the result.

Android and iOS packages ship the bridge and the GUI from the same release checkout. The installed WebView loads bundled `index.html`. Update the app as a unit. For local packaging with a prebuilt `gui/dist`, build those assets from the same source commit as the bridge.

See the [mobile verification plan](../../docs/guides/mobile-g1-g3-verification.md) for package and host-session checks, and [daemon mobile request access](../daemon-request/README.md#mobile-g1-conversation-access) for the PC-side contract.
