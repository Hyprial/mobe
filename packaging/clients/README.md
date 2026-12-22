# mobe macOS package and shared script installation

The macOS arm64 app embeds the exact repository `install.sh`. Its signed
resources include uv, a stripped CPython 3.12 installation and the complete
runtime wheel set for offline first launch. The app only uses this seed to
create the shared user installation. Harness SDKs are excluded.

The app and CLI use the same installation and the same default `~/.mobe`. An
explicit, non-empty `MOBE_HOME` still selects an isolated home. A valid
script-installed mobe wins regardless of the DMG's own version: the app never
compares those versions to trigger a reinstall, downgrade or upgrade.

This offline installation contract is currently macOS-specific. Linux and Windows keep
their existing packaging entry points and runtime staging until their own
shared-install follow-ups:

- `scripts/build/package-linux-shell.sh` and `smoke_linux_bundle.py`;
- `scripts/build/package-windows-shell.ps1` and `smoke_windows_bundle.py`;
- `runtime-lock.json`, `stage_runtime.py` and the runtime-verification parts of
  `verify_runtime.py` remain in use by those platforms. For the macOS smoke,
  `verify_runtime.py` supplies only its shared isolation and process helpers.

## Desktop dependency layout

Windows and the macOS offline seed run `compact_runtime.py` with Python 3.12
after verifying the input wheels. The Lark SDK stays available offline. A
relative `lark_oapi.pth` lets the interpreter load source and adjacent
unchecked-hash bytecode directly from `lark_oapi.zip`. A new native or data
file under the SDK stops staging for review. The distribution metadata and
license files remain on disk. Stored ZIP entries leave compression to
the outer NSIS installer or DMG. The seed import audit reads archived sources
and the mounted DMG smoke imports the SDK in the offline installation.

Windows staging also removes an explicit list of upstream test and example
directories. It shortens duplicate Go module names in installed license
filenames and updates the notice index, METADATA and RECORD. License text
and the input wheel stay unchanged. The Windows NSIS hooks keep live status
and progress without adding a details row for every resource.

## Replacing an existing desktop install

On Windows the NSIS installer moves a recognized previous runtime to an
unused `mobe-previous-N` directory under the install directory before writing
the new runtime. This keeps stale GUI assets and unpacked SDKs out of the
new Python environment. After installation the bundled interpreter compares
the displaced files with their old manifest and removes unchanged managed
files. Inspect the backup for modified, unknown or locked files. If cleanup
cannot validate the old manifest it leaves the backup in place. The hooks
do not touch the user's mobe home. Packaging tests an overlay install with
an extra asset before the runtime and desktop checks.

On macOS choose Replace when copying `mobe.app` from the DMG. Merging the
contents can leave files outside the signed resource set. Replacing the
app changes its offline seed. A valid shared CLI installation continues to
take precedence as described above.

## Verification status

The commands below are operator procedures, not claims of completed real-world
acceptance. As of 2026-12-11:

- real fresh-install/init/GUI/reopen, CLI coexistence, no-downgrade, failure
  recovery, auto-upgrade and cleanup acceptance on a real DMG are **UNMEASURED**;
- real Developer ID signing/notarization/stapling end-to-end for the seeded app
  is **BLOCKED** under release-signing Gap 4;
- legal PR #627 is merged into `dev`, including its generated
  `packaging/legal/dmg/` tree and offline verifier. Packaging does not generate
  legal notices and must not silently substitute another tree.

Unit and fake-application smoke passes do not change those verdicts.

## Packaging files

| File | macOS role |
| --- | --- |
| `scripts/build/package-macos-shell.sh` | Single candidate/local/formal packaging entry point; verifies the embedded installer source, stages legal resources, builds and smokes the seeded app |
| `scripts/build/macos-package/signed-collect.sh` | Fail-closed staged, signed-handoff and final collection helpers |
| `scripts/build/client_packaging_manifest.py` | Emits normalized `manifest.json`; macOS requires `bootstrap-manifest.json` and keeps the established signing fields and DMG-only `artifacts` |
| `packaging/clients/tauri.bundle.json` | Shared Linux/Windows overlay that adds only `runtime/`; the macOS script does not select it |
| `packaging/clients/tauri.macos.bundle.json` | macOS-only overlay for `licenses/` and `offline-seed/` under `Contents/Resources/` |
| `packaging/clients/smoke_bundle.py` | Black-box launch/stop smoke using an isolated shared script install selected by its receipt |
| `packaging/clients/verify_runtime.py` | Isolation, daemon and process-cleanup helpers shared with the smoke; non-macOS runtime verification remains separate |
| `packaging/clients/sign_bundle.py`, `packaging/clients/signing/` | Developer ID signing, notarization, stapling and final-artifact verification |

The bootstrap manifest records `sourceCommit`, the packaging track (`stable`,
`nightly` or `internal`), `installerSha256`, `target` and `seedSha256`. The
same track is in `offline-seed/inputs.json` and the sealed
`offline-seed/manifest.json`; packaging and signing refuse a bootstrap manifest
whose track differs from the seed's. The last digest covers the exact SHA256SUMS file
inside the app. It binds the expanded files and input provenance to the final
wheel digests. The receipt records the wheel bytes consumed by uv after the
nested signing step regenerated RECORD. The original downloaded or built input
hashes remain in `offline-seed/inputs.json`.

## Package by hand

The only formal packaging/signing entry is `.github/workflows/package-clients.yml`:
its `workflow_dispatch`-only `signing=formal`, `platforms=macos` path selects
`desktop-macos-signed` on GitHub-hosted macOS arm64 (`macos-15`), guarded by
protected `dev` and the owner-approved `release-signing` environment.
`.github/workflows/release-desktop.yml` attaches the verified signed DMG,
`manifest-macos-arm64.json`, `clients-manifest.json` and `SHA256SUMS` to a formal
version Release. It verifies the successful formal run and requires its unexpired
run-attempt bundle artifact to equal all four prerelease objects byte-for-byte,
so a later same-commit run cannot substitute bytes for the earlier run.
`clients_run_id` resumes an existing run without another notary submission while
that artifact remains retained. The release workflow does not package, sign,
unlock a keychain or hold signing credentials.

The commands below are local diagnostic and recovery paths, not the formal
publication path. A manual signed build must not be uploaded as a substitute for
the verified formal-run evidence. `scripts/build/package-macos-shell.sh` is the
single local packaging entry point; these instructions do not replace formal
CI's keychain boundaries or approvals.

Prerequisites are macOS 13 or newer on arm64, Xcode Command Line Tools, uv
0.11.7, Rust/Cargo 1.93.1, Node 24 with npm, Git and a GIL-enabled Python 3.12
selected through uv. The bundle declares `bundle.macOS.minimumSystemVersion`
`13.0`, matching the `macosx_13_0_arm64` wheel-platform floor retained in
`runtime-lock.json`. Build tools include Go for the sidecar, `codesign`,
`lipo` and `hdiutil`. Building the seed requires access to pinned tools,
the wheel build inputs and locked runtime dependencies. Legal staging is offline.
The macOS, Linux and Windows desktop bundles and installer filenames use the
numeric version in `VERSION`. The wheel and release manifest carry the build
suffix for non-stable releases.

Node 24 comes from `PATH`, or from `NODE24_BIN_CANDIDATES` (by default the
keg-only Homebrew `node@24` directory). The script does not download Node or
accept another major. `--tauri-cli-dir` may reuse exactly tauri-cli 2.12.2;
without it the pinned tool is installed into a fresh temporary directory that
is removed at exit.

For either manual form, use a clean mainline checkout, pass the full source SHA
and provide an empty or new `--out`. The operator chooses the commit: it must
be on `origin/dev`, or on `origin/main` for a release. The script never contacts
the remote to prove ancestry, so each command checks it explicitly. For a
release, replace the first line with
`git fetch origin && git merge-base --is-ancestor <source-sha> origin/main || exit 1`.
Run each block as a script (`bash -e`, or paste it into one); in an interactive
shell `exit 1` closes the shell. Set `MOBE_BUILD_SOURCE_REMOTE` to the public
repository remote accepted by the build hook; the packaging script deliberately
does not set it. Both smokes need a logged-in window server and no other
`mobe-desktop` running.

Ad hoc (an internal candidate; no Developer ID, no notarization):

```sh
git fetch origin && git merge-base --is-ancestor <source-sha> origin/dev || exit 1
git checkout --detach <source-sha>
MOBE_BUILD_SOURCE_REMOTE=https://github.com/Hyprial/mobe.git \
  bash scripts/build/package-macos-shell.sh \
  --source-sha <source-sha> --out "$PWD/dist/shell-macos-adhoc"
```

Without `--developer-id`, this produces an ad-hoc candidate only. It reads no
signing secret, does not notarize and does not publish. A quarantined ad-hoc
DMG can be refused by Gatekeeper; this is not a signed-release substitute.

Developer ID (signed, notarized and stapled) manual recovery additionally needs
one valid Developer ID Application identity and its notary profile in an
operator-provided unlocked keychain. This is separate from the temporary
keychain in formal CI. Use `--identity <sha1>` from
`security find-identity -v -p codesigning`, or `--discover-identity` when
exactly one such identity is installed:

```sh
git fetch origin && git merge-base --is-ancestor <source-sha> origin/dev || exit 1
git checkout --detach <source-sha>
MOBE_BUILD_SOURCE_REMOTE=https://github.com/Hyprial/mobe.git \
  bash scripts/build/package-macos-shell.sh --developer-id \
  --discover-identity --notary-profile <profile> \
  --source-sha <source-sha> --out "$PWD/dist/shell-macos-signed"
```

Formal mode refuses `--skip-smoke`, has no ad-hoc fallback and collects only
artifacts whose hashes match final verification. Each complete run spends two
notary submissions, for the app and DMG. Each waits up to `sign_bundle.py`'s
default 30 minutes; `--notary-timeout-minutes` can lengthen that wait, and one
wait of 62 minutes has been observed. These commands deliberately use the
default. A failed or timed-out run records spent submission IDs in
`NOT-SIGNED.txt` and `sign-bundle.json`; query those IDs rather than blindly
resubmitting.

Useful options:

| Option | Meaning |
| --- | --- |
| `--out <dir>` | Output directory. The default is `dist/shell-macos`; another directory must be absent or empty. |
| `--source-sha <40-hex>` | Require a clean tree, including no untracked files, at exactly this commit. |
| `--skip-smoke` | Report both smokes as `SKIPPED`, never as passed; rejected for formal signing. |
| `--build-only` | Build and verify the app and stage an unsigned handoff without signing or smokes. |
| `--tauri-cli-dir <dir>` | Reuse an exactly pinned tauri-cli installation. |

Exit status is 0 only when every required stage passed, 1 for a failed build or
verification stage and 2 for refused usage/input. A dirty local build without
`--source-sha` is marked dirty in `BUILD-INFO.txt` and is not a release result.

### Stages and outputs

The ordinary candidate stages are:

```text
source host node toolchain tauri_cli stage verify_staged build_app
verify_bundle smoke_sigterm smoke_kill9 collect
```

`stage` consumes the same-run wheel artifact in the candidate workflow.
For local builds and the credential-free build-only phase of the protected formal job,
it builds the stable wheel from the checkout. The stage verifies versions and
source commit, expands wheels and signs each native file ad hoc. It records the
seed inventory and stages the existing `packaging/legal/dmg/` tree byte for byte.
`verify_staged` checks this tree and the inventory. `build_app` compiles the
installer into the launcher. `verify_bundle` checks the signature, archive
policy, inventory and read-only mounted image. Formal signing replaces nested
signatures and recomputes evidence before signing the outer application.

A successful output directory contains:

- `mobe_<shell-version>_aarch64.dmg` (or `mobe_<shell-version>_aarch64-signed.dmg`
  for formal output);
- `bootstrap-manifest.json`, `SHA256SUMS` and `BUILD-INFO.txt`;
- the unchanged evidence names `verify-staged.json`, `verify-bundle.json`,
  `smoke-sigterm.json` and `smoke-kill9.json`, plus signing evidence when used;
- normalized `manifest.json` after `client_packaging_manifest.py emit-macos`.

The staged formal flow additionally uses `stage-manifest.txt` and
`signed-handoff.txt`. Failed builds write `NOT-BUILT.txt`; unfinished or failed
signed runs write `NOT-SIGNED.txt`. An interrupted signed work/final copy is
marked `UNFINISHED.txt`. None of those markers can be treated as a passing
artifact: only an `--out` without `NOT-SIGNED.txt` or `NOT-BUILT.txt` counts.

To emit the normalized release manifest:

```sh
uv run --no-project --python 3.12 python \
  scripts/build/client_packaging_manifest.py emit-macos --mode candidate <out-dir>
```

Use `--mode formal` only for a complete signed result. The normalized signing
record remains `mode`, `method`, `teamId`, `notarized`, `stapled`,
`notaryProfile`, `notarySubmissions`, `notarySubmissionIds` and `distributable`; `artifacts` contains
only the DMG.

## Launch, install and initialization contract

`MOBE_SHELL_LAUNCHER` remains the highest-priority development/test override
(OD-11) and bypasses bootstrap. Otherwise,
`${XDG_CONFIG_HOME:-~/.config}/mobe/install.json` is the sole installation
authority. The shell reads it. The shared installer and script-kind upgrader
write it.

1. **Valid receipt.** Use the interpreter from the schema-1 wheel receipt,
   even if the installed version differs from the DMG.
2. **Missing receipt.** Run the embedded `install.sh` as `/bin/sh -s -- --local-seed <resources>/offline-seed`
   even if uv, managed Python, caches or leftover tool files already exist. The
   shell removes any `MOBE_TRACK` from the installer environment; the installer
   writes the track that the verified seed manifest names, so an internal or
   nightly app keeps its track (#1598). The app supplies no force option. The script itself uses
   `uv tool install --force` for the verified wheel, as it does on the CLI.
   After the installer exits successfully, re-read and validate the receipt.
   A failed install or failed post-install validation produces `RETRY_INSTALL`.
3. **Repair.** An invalid or unreadable receipt at launch, or a missing or
   unusable interpreter, produces `BOOTSTRAP_REPAIR`. The shell leaves the
   receipt and any existing mobe home in place for repair.

With a valid receipt, including one just written by the installer, every
launch runs idempotent `init --service --json` for the selected home before
starting the GUI. The shell requires exit 0 and a JSON response with
`service.ok` exactly `true`. If init fails or times out, the app reports
`RETRY_INIT`. Retry startup from the status page with the valid installation.
When init exits 0 with top-level success and explicitly reports
`service.ok=false` and `reason=service-install-failed`, the status page
reports `SERVICE_INSTALL_FAILED`. The user can also choose to start once
without registering autostart. This runs a new `init --no-service --json`
and requires exit 0 and top-level success. The next ordinary launch again
requests service registration. No other failure enables this option.

When the GUI reports `GUI_RUNTIME_BUSY`, keep the existing session running.
Use that session or stop the foreground `mobe gui` and select Retry startup.
The shell never takes over another session or exposes its launch URL.

When the GUI host exits while the app is open, the shell starts it once more by
itself and loads the new session. If that start fails, or the host exits again
within 5 minutes, the status page shows the code and Reopen mobe; the shell
does not loop. A click is always honoured but does not re-arm the automatic
start inside those 5 minutes. A session lost while the host still runs is
reopened only on a click, and a logout never starts anything
([d-shell-relaunch](../../docs/reference/decisions.md#d-shell-relaunch)).
The shell saves no readiness state. It ignores any old `shell-bootstrap.json`
and leaves it on disk without migration.

An empty, private `shell-bootstrap.lock` beside the receipt serializes first
installation across apps sharing that user receipt. The app takes it only if
the receipt is missing, rechecks the receipt under the lock, and releases it
before init. The installer does not inherit the lock descriptor. The empty
file holds no state and cannot veto a valid receipt. The app waits up to the
install timeout for the lock and reports `BOOTSTRAP_LOCK` if the wait expires.
Install and init have separate time bounds. When stopping a running bootstrap process,
the app sends SIGTERM to the group immediately and keeps the remaining
termination and reap budgets. See
[KP-432](../../docs/reference/known-problems.md#kp-432-macos-薄壳被-sigkill-时-bootstrap-进程组仍会残留)
for the SIGKILL limitation.

The UI reports fixed stage and error codes. `bootstrap.log` records bounded,
redacted stage failures in the app log directory, where `launcher.log`
receives GUI stderr. Both files use mode 0600 on Unix.

### Interpreter resolution

For a new receipt, `install.tool_dir` is the absolute uv **root** containing
`mobe/`. The launch prefix is exactly:

```text
<tool_dir>/mobe/bin/python -I -m mobe.cli
```

The GUI arguments remain:

```text
gui --no-open --json --port 0 --stdin-stop
```

For an older valid receipt without `tool_dir`, compatibility lookup is limited
to this order:

1. explicit absolute `UV_TOOL_DIR`;
2. `${XDG_DATA_HOME}/uv/tools`;
3. `~/.local/share/uv/tools`.

There is no fallback to `python`, `python3`, `python3.12`, a `mobe` found on
`PATH`, or a bundled interpreter. Normal uv interpreter symlinks are allowed.
The installer writes `tool_dir` after verifying the wheel, version and
interpreter. Script-kind upgrades check the installed interpreter in the uv
tool root before writing `tool_dir` to the updated receipt.

The app passes the selected home to install, init and GUI. With no explicit
`MOBE_HOME`, that home is the CLI default `<user-home>/.mobe`, and an inherited
`HARNESS_STATE_DIR` is removed. With explicit `MOBE_HOME`, the explicit isolation
is retained rather than replaced by the default home.

### First-run network and upgrades

The app verifies the local seed and reconstructs the wheel set in private
scratch. The bundled uv installs with a persistent interpreter and local wheels
only. An incomplete or corrupt seed fails the launch without an online retry.
`MOBE_DL_BASE` remains an input for the online CLI script. It cannot select
the local seed. The service and GUI still use the interpreter named by the
shared installation receipt.

The daemon's existing script-kind auto-upgrade replaces the uv tool environment
used by later GUI and daemon launches. A newer or older DMG does not itself
replace or downgrade that environment.

On macOS, the shell checks for `pending.json` in
`~/Library/Application Support/com.hyprial.mobe/app-update/` before normal
startup. With no pending file it continues without further update work. When
a prepared bundle matches the installation receipt, the shell verifies a
copy beside the installed app and replaces the app under the installer's lock.
The shell requires at least 15 seconds to remain in the update budget before
it exchanges the bundles. If opening the replacement fails, the shell restores
the previous bundle and continues startup. After a successful open, the shell
removes the recorded backup and matching staging directory once the replacement
loads its GUI session. If an earlier swap record remains, a later verified
update can retire it under the lock. The shell only deletes a backup when it
matches the recorded identity. The shell neither downloads bundles nor writes
the installation receipt.

## Launch smokes

The packaging script runs the same smoke entry point twice:

```sh
uv run --no-project --python 3.12 python packaging/clients/smoke_bundle.py \
  --app "$PWD/clients/native/src-tauri/target/release/bundle/macos/mobe.app" \
  --root-parent "$(mktemp -d /private/tmp/hsm.XXXXXX)" \
  --stop sigterm --second-start \
  --evidence "$PWD/smoke-sigterm.json"

uv run --no-project --python 3.12 python packaging/clients/smoke_bundle.py \
  --app "$PWD/clients/native/src-tauri/target/release/bundle/macos/mobe.app" \
  --root-parent "$(mktemp -d /private/tmp/hsm.XXXXXX)" \
  --stop kill9 --app-home \
  --evidence "$PWD/smoke-kill9.json"
```

Use a short, physical root parent for the macOS socket limit. The app itself
must also be at a physical path with no symlink ancestors. On macOS `/tmp` is a
symlink to `/private/tmp`: a measured local Tauri launch through `/tmp/...`
failed in `StartingBinary` before the launcher child started, while the same
app through `/private/tmp/...` launched. Do not enable Tauri's dangerous
symlink-relaunch feature to hide a test-path error.

The smoke starts the app binary directly with isolated HOME/XDG/uv/tool state,
never through LaunchServices. `--app-home` leaves `MOBE_HOME` unset to exercise
the shared `<isolated-HOME>/.mobe` default; otherwise the smoke uses its
explicit isolated home. The smoke sets `MOBE_SHELL_NO_SERVICE=1` and
`MOBE_SERVICE_AUTOINSTALL=0` because launchd registration requires the OS
account's home. Bootstrap still initializes the selected home and starts its
daemon. The smoke checks launch handoff consumption, exactly one GUI
child and one home daemon, second-start/single-instance behavior, SIGTERM or
SIGKILL cleanup, daemon survival/reattachment where applicable and absence of
a bundled runtime. It stops the isolated home's daemon through the selected
installed interpreter and confirms process exit.

Fake-application tests cover launches with a preseeded receipt, legacy
receipts, init retry and fresh-install failure without public tools. A real
smoke with fresh isolated state exercises the first-install path from the app.
An independent process-level egress block is needed to establish offline behavior. `--skip-smoke`, a missing window server or an unrun real DMG is not a GUI
acceptance pass.

## Developer ID signing and the three-stage formal flow

The default remains ad hoc. A local single-invocation formal run requires a
clean `--source-sha`, one valid Developer ID Application identity and an
existing notarytool credential profile in an unlocked keychain:

With `MOBE_BUILD_SOURCE_REMOTE` set as documented above:

```sh
bash scripts/build/package-macos-shell.sh --developer-id \
  --discover-identity --notary-profile <profile> \
  --source-sha <source-sha> --out "$PWD/dist/shell-macos-signed"
```

`--identity <40-hex>` can replace discovery. Formal mode refuses
`--skip-smoke`, has no ad-hoc fallback and collects only artifacts whose hashes
match final verification. App and DMG are signed, notarized and stapled; the
bootstrap manifest is checked against the same source `install.sh` throughout.
The evidence names remain `sign-preflight.json`, `sign-bundle.json` and
`verify-signed.json`. Two notary submissions are spent per complete run; a
failed/timed-out run records submission IDs so the operator can query them
rather than blindly resubmit.

The established formal CI interface keeps the signing keychain locked for all
building, verification, smokes and app launches:

```sh
# 1. Keychain locked: unsigned staged app and bootstrap metadata.
bash scripts/build/package-macos-shell.sh \
  --build-only --source-sha <source-sha> --out <staged-dir>

# 2. Keychain unlocked only for preflight/sign; no pre-notarization app launch.
bash scripts/build/package-macos-shell.sh \
  --developer-id --from-staged <staged-dir> --skip-prenotarize-launch \
  --discover-identity --notary-profile <profile> \
  --source-sha <source-sha> --out <signed-handoff-dir>

# 3. Lock the keychain again, then verify, smoke and collect.
bash scripts/build/package-macos-shell.sh \
  --smoke-signed <signed-handoff-dir> \
  --source-sha <source-sha> --out <final-out-dir>
```

Stage 2 creates an explicitly unverified handoff, not a release. Stage 3 runs
`verify_signed --extract-to`, applies a browser-download-style quarantine to
the app copied out of the final DMG, runs both smokes on that copy and collects
only matching hashes. Directly executing the binary still does not exercise
Finder first-launch dialogs or app translocation.

Formal CI is restricted to the `workflow_dispatch`-only `signing=formal`,
`platforms=macos` path in `.github/workflows/package-clients.yml`, on protected
`dev` with owner approval through `release-signing`. On hosted macOS arm64, the
job builds the unsigned app first. A single step then imports the Developer ID
Application identity and App Store Connect Team API key into a new keychain
under `RUNNER_TEMP`, adds it to the search list, and stores `mobe-notary` there.
Only stage 2 uses that keychain. An `if: always()` step restores the search
list and deletes the keychain before verification, launch smokes, and upload.
The Developer ID, notarization and Team ID checks are unchanged. Repository
policy tests guard against accidental expansion, not deliberate misuse; the
external environment approval, deployment branch restriction and `dev`
protection are the controls described in KP-100.

The formal manifest records the Developer ID method, expected Team ID, accepted
app and DMG notary submissions, staple status and `distributable: yes`, with the
bootstrap digest checked against the same source installer throughout. The
combined prerelease contains exactly the signed DMG,
`manifest-macos-arm64.json`, `clients-manifest.json` and `SHA256SUMS`; raw
signing evidence remains in Actions artifacts rather than becoming Release
assets. The formal release binding and resume behavior are documented under
"Package by hand".

Real signing, owner approval, Apple notarization, signed launch smokes and
formal attachment on the hosted path are **UNKNOWN** until an approved run
measures them. `BUILD-INFO.txt` says internal verification only until an
operator confirms the recorded source commit exists on the public remote;
the build does not contact GitHub to prove it.

See [Configure macOS signing secrets](../../docs/guides/macos-signing-secrets.md)
for the owner setup. Keep all five values in `release-signing` environment
secrets, not in repository secrets or files. The repository's
`import-app-dev-id.sh` and `setup-macos-signing-identity.sh` helpers are for
manual use only and are never run by the workflow.

## App data and selective cleanup

| Location | Owner/meaning | Follows redirected `HOME`? |
| --- | --- | --- |
| `/Applications/mobe.app` or the copied test app | Native shell only | — |
| `~/.mobe` | Shared app/CLI home, identity, messages and daemon state | yes |
| `~/Library/Application Support/com.hyprial.mobe` | Daemon socket on macOS | yes |
| `${XDG_CONFIG_HOME:-~/.config}/mobe/install.json` | Sole shared script-install authority and tool locator | yes |
| `${XDG_CONFIG_HOME:-~/.config}/mobe/shell-bootstrap.lock` | Empty private advisory lock held by the app during first installation only | yes |
| `${XDG_CONFIG_HOME:-~/.config}/mobe/shell-bootstrap.json` (legacy) | Ignored by the app and left in place | yes |
| uv tool directory and console entry point, normally `~/.local/share/uv/tools/mobe` and `~/.local/bin/mobe` | Shared installed mobe used by both app and CLI | yes, when their uv/HOME inputs are redirected |
| `~/Library/Logs/com.hyprial.mobe/launcher.log`, `bootstrap.log` | Shell logs, 0600 on Unix | yes |
| `~/Library/WebKit/com.hyprial.mobe`, `~/Library/Caches/com.hyprial.mobe`, `~/Library/HTTPStorages/com.hyprial.mobe.binarycookies` | WKWebView data (KP-096) | **no**: these use the real account's `~/Library` |

### Removing only the app

Quit mobe and remove the app copy. Do **not** stop the shared production daemon
or service, delete `~/.mobe`, remove the shared uv tool environment/console
script, or delete the shared install receipt as a side effect of removing the
app. Those belong to the CLI installation too. Native-shell replacement or
removal is not mobe uninstallation.

### Cleaning an isolated test run

Cleanup is selective and evidence-based:

1. Stop only app processes started by this test, using owned process handles or
   exact verified identities; never use a broad process-name kill.
2. Stop only the isolated home's own daemon. Select the test receipt's absolute
   interpreter, set `MOBE_HOME` to the isolated home, run `daemon stop --json`
   and confirm the recorded test daemon exited. Do not signal a pid merely
   because a stale record names it.
3. If init created a per-user service for the test, verify its label, unit/plist
   path, program/interpreter and home against the isolated installation before
   unloading/removing exactly that unit. Never remove a default-home or other
   pre-existing service as app cleanup.
4. Remove only test-created isolated home/state/config/log/uv entries after
   checking their exact paths and ownership. A shared or pre-existing CLI tool
   environment and production user state are not disposable test fixtures.
5. WKWebView ignores redirected `HOME`. Enumerate the three real-account
   `~/Library` entries above by exact name and creation/birth time; delete one
   only when the before/after record proves this test created it. Do not remove
   a whole WebKit/cache directory or an entry that predated the test.
6. Remove the test app copy and isolated root only after their process/service
   checks pass. Record anything left behind as BLOCKED rather than claiming
   cleanup passed.

The packaging script lists possible WebKit/log entries but does not delete
them. `smoke_bundle.py` cleans its own isolated root and processes; it does not
have authority to infer ownership of unrelated account state.
