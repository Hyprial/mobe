# Third-party notices

Owner ruling 2026-12-11 (t1rd, release-gap 5): ship license and NOTICE texts for
what the artifacts actually contain.

- **wheel**: Go sidecar (`sidecar/mobe-tailcat`), Rust native engine
  (`crates/Cargo.lock`), GUI production npm packages, bundled fonts and
  vendored UI code.
- **DMG**: the desktop shell's Rust crates
  (`clients/native/Cargo.lock`, `clients/native/src-tauri/Cargo.lock`).  The
  shell's static page (`clients/native/src-tauri/ui/index.html`) uses
  `system-ui` and bundles no assets; if that changes, tag the affected
  components `dmg` in `vendored.json` / `default_artifacts`.
- **DMG seed**: keep the mobe and dependency wheel license trees in the expanded
  distributions, alongside the CPython and uv notices from the pinned inputs.
  The generated shell notices still describe the shell dependencies only.
- **Out of scope**: `hc` and `magpie` are not bundled.

## Layout

```
manifest.json                 # lockfile SHA-256s + every component, with its artifacts tags
vendored.json                 # hand-maintained inventory of fonts / vendored UI code
overrides.json                # crates with no packaged license text: upstream URL at a pinned commit
about.toml                    # cargo-about accepted-license priority list
wheel/third-party-notices.md  # generated index for the wheel
wheel/third-party/...         # generated upstream license/NOTICE texts
dmg/third-party-notices.md    # generated index for the desktop shell
dmg/third-party/...           # generated upstream license/NOTICE texts
```

## Regenerate (networked development machine)

```sh
cargo install cargo-about --version 0.9.3        # or the pinned prebuilt binary
go install github.com/google/go-licenses/v2@v2.0.1
npm ci --prefix gui                              # license-checker reads node_modules
uv run --no-project --python 3.12 python scripts/ci/third_party_notices.py
```

The generator runs cargo-about `--format json --locked`, `go-licenses
save`/`report` plus `go list -m`, and `npx license-checker@25.0.1
--production --json`, then rewrites both trees and `manifest.json` and finishes
with the offline check.  It never edits a lockfile.

Two failures are meant to stop you, not to be worked around:

- **cargo-about cannot satisfy a license expression.**  A new license family
  entered the dependency tree.  Review it, then extend `accepted` in
  `about.toml`; for an OR expression the first accepted license is the one
  whose text is reproduced.
- **A component has no license text.**  The upstream package ships no license
  file.  Review it upstream; do not invent text.  For a crate whose published
  `.crate` simply omits the files, record the upstream repository's own license
  files at a pinned commit in `overrides.json` (currently
  `libappindicator-sys` and `objc2-io-surface`); the generator downloads those
  exact URLs.  Crates cargo-about skips but that have a local registry copy
  (for example target-specific crates) are covered automatically from that
  copy.

## Tree depth is a packaging contract

Hatchling's `license-files` glob does not recurse with `**` (verified against
hatchling itself), so every text lives at exactly
`third-party/<ecosystem>/<component>/<file>` — slashes in Go module paths and
scoped npm names become `__`.  `pyproject.toml` names that depth explicitly
and the repository gate rejects any deeper file, so a text can never silently
miss the wheel.

## CI (offline)

- Repository gate: `uv run --no-project --python 3.12 python scripts/ci/check_third_party_notices.py`
  re-hashes every lockfile input, compares the component sets, enforces the
  Apache-2.0 NOTICE rule (`present` with a NOTICE file, or the explicit
  `absent-upstream`), and checks every referenced text exists and is non-empty.
- Artifact gate: `uv run --no-project --python 3.12 python scripts/verify/verify_third_party_notices.py --wheel dist/mobe-*.whl`
  and `--staging clients/native/src-tauri/licenses --artifact dmg` prove the
  bundle actually ships.  The wheel check is a subset check (mobe's own LICENSE
  may sit alongside); the staging check is byte-exact in both directions and
  rejects symlinks, matching the t2bd stage contract.

## Desktop interface (t2bd, 2026-12-11)

`package-macos-shell.sh` copies `packaging/legal/dmg/` to
`clients/native/src-tauri/licenses/` offline and checks it is non-empty, free
of symlinks and identical to the source; `tauri.macos.bundle.json` maps only
`"licenses/": "licenses/"`, producing `Contents/Resources/licenses/` in the
app bundle.  This line owns the generated trees and both gates; the desktop
line owns the stage, the bundle mapping and its own tests.
