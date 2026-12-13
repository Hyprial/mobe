# mobe-tailcat-mobile

Safe Rust ownership for the Tailcat mobile C ABI. The crate has no third-party
Rust dependencies and does not use PyO3 or Ractor.

The default build contains only typed status values and host tests. It does not
link a mobile library:

```sh
cargo test --manifest-path crates/Cargo.toml -p mobe-tailcat-mobile
```

The `native-abi` feature exposes `Config`, `Connection` and `Stream`. Connections
and streams own private integer handles, copy configuration strings for each
call, preserve EOF and typed errors, and close idempotently through `Drop`.
Public types expose no native pointer. The Go library performs all network I/O
and owns its goroutines.

Do not link this feature manually against an arbitrary system library. Use the
host build in `scripts/build/build-tailcat-mobile.sh`; it builds the matching Go
c-archive, supplies native linker arguments and creates the
`mobe-tailcat-mobile-abi-smoke` executable. That executable accepts fresh test
configuration through `WP5_SMOKE_*` variables and is invoked by the explicit Go
integration path described in `sidecar/mobe-tailcat/mobile/README.md`.

The public C declarations are in `include/mobe_tailcat_mobile.h`; Rust's private
foreign declarations must remain layout-compatible with them.
