# Tailcat mobile C ABI

`mobile` builds the pinned Tailcat client as a foreground, on-demand library. The
package is `main` only to support Go `c-archive` and `c-shared`; callers use the
exported C ABI, not Go pointers.

## Guarantees

- `Open` derives the per-server client key, checks the introduction-pinned target
  key and returns only after a live `Ping`. `Ping` alone does not authenticate the
  peer. `DialTCPPort` authenticates that pinned target by completing the
  WireGuard handshake; `ServerPublic` returns the pinned target, not a newly
  observed DERP source identity.
- Client and stream handles have different kinds and independently increasing
  per-kind generations. Handles are never reused. Operations on retired handles
  report `CLOSED`; unknown future handles report `INVALID_HANDLE`.
- One target server has at most one opening/open client. Rebuild is rejected
  until native close and stream teardown have completed.
- Read, write and dial require a deadline of at most five minutes. Close marks
  entries before native I/O, runs without the registry lock, interrupts blocked
  streams and is idempotent across concurrent callers.
- Text and write payloads are copied at the C boundary. Read buffers and output
  scalars are used only during the synchronous call. No C pointer is retained.
- The ABI returns stable status codes, byte counts and integer handles only. It
  never returns native errors, private keys or secret Tailcat addresses.
- Android installs its interface getter once per process. The ordinary-UID host
  supplies a Java `NetworkInterface` snapshot through JNI and the C ABI. Stable
  dual-stack `lo` is always first; usable IPv4/IPv6 addresses are additive. With
  no injected snapshot the getter explicitly degrades to loopback-only.

The C declarations consumed by Rust live in
`crates/mobe-tailcat-mobile/include/mobe_tailcat_mobile.h`.
`MobeTailcatDiagnosticRecord(path, stage)` synchronously appends one JSON object
containing `stage`, `clients`, `streams` and a sanitized current-process Go
`stack`. Goroutine identities, states, functions and source locations remain,
including the runtime's `...N frames elided...` lines and `(...)` inline markers;
call argument values are removed before serialization. A stack the sanitizer
cannot parse is not written and returns `TRANSPORT`, the same code as a failed
write; there is no distinct code for it. Supported Unix targets use no-follow,
descriptor-checked regular files; unsupported targets return `UNSUPPORTED`.

Each record is written with one `write` call while holding a descriptor lock, so
concurrent appenders do not interleave. Under that lock, an existing regular
file whose mode differs from `0600` (including sticky or setgid bits) is
tightened to `0600` and verified before `write`, so diagnostic bytes are never
written to a wider-permission file and a failed `fchmod` returns an error with
zero bytes written.

If `write` fails or returns short, any written bytes are truncated back to the
pre-write length, any previously tightened mode is best-effort restored to the
original mode, and the call reports an error without retrying. OS boundary:
`fchmod`, `write` and rollback are not a single atomic kernel operation, so a
process forcibly killed by a signal (for example `SIGKILL`) between `fchmod` or
a short `write` and rollback can leave tightened `0600` permissions or a torn
final line. Symlinks, directories and FIFOs are rejected without modification. A
new file created by a call that then fails is left empty. The caller owns the
private file path and the call creates no observer.
`MobeTailcatDiagnosticPing(client, timeout_ms)` executes a bounded live Ping.
Mobile runners record `open`, `dial`, `close_before` and `close_after` in the App
process itself.

## Verification

Run focused tests from `sidecar/mobe-tailcat` with an isolated Go environment:

```sh
go test -race -count=1 -v ./mobile/...
```

The real integration test starts an isolated Tailcat server and DERP/STUN relay,
performs an established exchange, stops only the relay, performs a bounded Ping,
checks bounded close and blocked-read exit, checks goroutine teardown, restarts
the relay and verifies a fresh client plus `CloseWrite`/EOF and DERP
packet-counter growth. This deliberately exercises the pinned forced-DERP close
path; a dependency candidate that hangs is a failure, not a reason to abandon
client goroutines or silently switch modes.

`TestRustABIDataPlane` runs only when `WP5_RUST_ABI_BIN` explicitly names the
independently linked Rust smoke executable. It performs wrong-key rejection, two
complete Rust→C→Go exchanges, idempotent close and stale-handle checks. Host Go
goroutine teardown is measured in the host Go process. When
`WP5_SMOKE_DIAGNOSTIC_DIR` selects an isolated directory, the Rust child itself
uses `MobeTailcatDiagnosticPing` and records `open`, `dial`, `close_before` and
`close_after` JSONL snapshots; the test checks registry counts and compares the
actual engine stacks before and after Close. Set `WP5_SMOKE_FORCE_DERP=1` for the
forced-DERP acceptance run. The default host test does not select this
executable; its skip is not an ABI verdict.

Build artifacts with the repository script:

```sh
MOBE_MOBILE_OUT=/tmp/mobe-mobile GO_BIN=go scripts/build/build-tailcat-mobile.sh host
MOBE_MOBILE_OUT=/tmp/mobe-mobile-ios GO_BIN=go scripts/build/build-tailcat-mobile.sh ios
ANDROID_NDK_ROOT=/path/to/ndk MOBE_MOBILE_OUT=/tmp/mobe-mobile-android GO_BIN=go \
  scripts/build/build-tailcat-mobile.sh android
```

The script validates the selected Go toolchain against `go.mod`, builds iOS
`iphoneos/arm64` and `iphonesimulator/arm64` C archives, Android `arm64-v8a` and
`x86_64` shared libraries, checks formats, and records raw/stripped sizes and
SHA-256 hashes. It never changes module dependencies.
