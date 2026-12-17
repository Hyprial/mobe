# E2E-005: isolated uv install, upgrade, and uninstall flow

Status: executable; fully automated in a disposable local environment.

This scenario exercises the supported script-channel `uv` install, upgrade,
refusal, and uninstall path against a disposable loopback HTTP channel
(`MOBE_DL_BASE`). It installs with the repository's `install.sh`, upgrades over
the track `SHA256SUMS` manifest, verifies the schema-1 `install.json` receipt
and bundled `mobe-tailcat`, exercises refusal guards, and uninstalls without
creating local services or touching ambient tools, caches, configuration,
production sources, or home state.

## Preconditions

- `uv`, `git`, `curl`, `sh`, `sha256sum` or `shasum`, and Python 3.12 are
  available, and `install.sh` exists at the repository root.
- `MOBE_TAILCAT_BINARY` points to an executable `mobe-tailcat` binary (missing
  exits `2` with `RESULT BLOCKED`).
- Use the [native Rust toolchain](../../docs/guides/e2e-rust-runtime.md), Node and npm
  for the wheel build. Allow dependency downloads into isolated caches.

## Steps

1. Create temporary `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, `UV_CACHE_DIR`, `HOME`,
   `XDG_CONFIG_HOME`, `TMPDIR`, and use the current Python 3.12 binary directory. Set
   `UV_NO_CONFIG=1`, test-node daemon identity, and shared loopback `NO_PROXY`
   entries; strip ambient `MOBE_*`/`HARNESS_*`/`PYTHONPATH`/`XDG_*` leaks; and
   run `refuse_unisolatable_daemon`.
2. Hand the wheel build hook `MOBE_TAILCAT_PREBUILT` (from `MOBE_TAILCAT_BINARY`)
   and build two disposable wheels from a local clone (`0.4.0.dev0` and `0.4.0`).
3. Serve `/wheel/<track>/SHA256SUMS` and wheel bytes from a disposable loopback
   HTTP channel (`MOBE_DL_BASE`), publish `0.4.0.dev0` on `stable`, and run
   `sh install.sh` with `MOBE_TRACK=stable` (using the resolved local `uv` on
   `PATH`).
4. Verify the installed `mobe` executable, schema-1 `install.json` receipt,
   bundled `mobe-tailcat` (`locate_tailcat_sidecar` and `verify_tailcat_sidecar`
   inside the tool environment with no `secrets/login.json` written), and
   `mobe version --json` (`0.4.0.dev0`, `installKind=script`, `track=stable`).
5. Confirm retired Git-tag CLI flags exit `2`.
6. Offer `0.4.0` on `stable` with a wrong SHA-256 and verify that the upgrade
   fails without changing the installed version or receipt. Publish the correct
   digest, run `mobe daemon upgrade --json`, verify the
   upgraded `0.4.0` version and rewritten `install.json` receipt, then re-run
   `mobe daemon upgrade --json` to verify the current-digest no-op.
7. Publish `0.4.0.dev0` on `nightly`, switch `updateTrack` to `nightly` via
   `mobe config set updateTrack`, and verify downgrade is declined
   (`declinedDowngrade=true`) without changing `0.4.0`.
8. Offer the installed version with a wrong SHA-256 on `nightly`. Verify a
   normal upgrade skips it without rewriting the receipt. Explicitly request
   `--force` and verify `UPGRADE_CHECK_FAILED` (`SHA-256 mismatch`) leaves the
   installation and receipt untouched. Switch to unpublished `internal` (HTTP 404) and verify `UPGRADE_CHECK_FAILED`
   without fallback.
9. Run `uv tool uninstall mobe` and verify both executable and tool directories
   are removed.

## Assertions

- Isolation: temporary `uv` and home directories, `UV_NO_CONFIG=1`, loopback
  `MOBE_DL_BASE`, and no local service registration keep ambient state and
  production sources unchanged.
- `install.sh` installs `0.4.0.dev0`, verifies SHA-256, and writes a valid
  schema-1 `install.json` receipt with `tool_dir`.
- Bundled `mobe-tailcat` resolves inside `mobe/_bin/`, is executable, verifies
  cleanly, and writes no `secrets/login.json`.
- `mobe version --json` reports `installKind=script`, `track=stable`, expected
  `packageVersion`/`localVersion`, and loopback `persistentUpdateSource`.
- Retired Git-tag upgrade flags exit `2`.
- `mobe daemon upgrade --json` upgrades `0.4.0.dev0` to `0.4.0`, rewrites
  `install.json`, and returns a no-op (`upgraded=false`) for the same digest
  or the same full version unless explicitly forced.
- Older track declines downgrade (`declinedDowngrade=true`), tampered SHA-256
  fails `UPGRADE_CHECK_FAILED`, and missing track manifest (HTTP 404) fails
  `UPGRADE_CHECK_FAILED` without fallback.
- `uv tool uninstall mobe` removes the executable and tool environment.
