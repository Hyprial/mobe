# macOS DMG offline first install

> **状态**　[macOS 原生壳与 CLI 共用脚本安装](../reference/decisions.md#d-macos)。macOS 内置运行环境方案已被脚本安装取代。

The arm64 DMG supplies a local source for the shared script installer on first launch (KP-433).
The app checks the user installation receipt before looking at its resources. It follows a valid
receipt, reports repair for an unusable one, and rechecks absence under the existing first-install
lock. The shell never publishes a receipt or persists a separate installation decision.

## Release inputs

Use the macOS-specific Tauri overlay to stage an arm64 uv binary, a stripped CPython 3.12 tree,
the exact build's mobe wheel and its locked runtime dependency wheels. Keep input names, versions,
target, commit and hashes. Exclude development extras, harness SDKs and source distributions. Leave
mobile and the other desktop overlays unchanged. Intel needs its own pins, signing and hardware
acceptance in a follow-up.

Stage wheel contents expanded under a directory per wheel. This exposes extensions, the engine and
the sidecar to the same signing inventory as uv and Python. Continue rejecting archives hiding native
code. Sign nested code first. Generate a deterministic wheel with an updated RECORD from each final
tree and record the digest of the bytes that uv will consume. Seal the exact file inventory before
signing the app. Bind its digest, target, source commit, stable track and installer hash in the
bootstrap manifest. Verify this relationship on the staged bundle and the mounted and copied DMG.
Keep original distribution digests distinct from the installed wheel digests.

## Installation and acceptance

On first install, check the app signature and resource hashes before executing bundled code.
Rebuild the wheels in private scratch and use the bundled uv offline with an explicit, persistent
interpreter, a local wheel directory, no index, no builds and no Python downloads. Missing or
damaged resources stop installation. Publish the existing schema-1 receipt only after checking
the wheel, installed version, tool root and interpreter. The installed CLI initializes the selected
home and service and runs the GUI. The shared installation must survive replacing or removing the
app and remain eligible for normal online upgrades.

Test with empty caches and no uv or Python on PATH. Verify denial of outbound connections for the
installer and descendants while allowing loopback. Compare the old and seeded installers under the
same conditions. Measure the service, handoff and visible window separately, including a second
launch and explicit home. Restore connectivity for a separate upgrade check. Ad-hoc evidence
does not establish Apple notarization, stapling or Gatekeeper acceptance. The protected formal job
requires owner approval, an available signing runner with its toolchain and graphical login, and
separate authorization for certificate and notary use.
