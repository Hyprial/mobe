# Check a packaged macOS window on a hosted Mac

Use a disposable GitHub-hosted `macos-15` arm64 job with a fresh GUI login. Run one DMG per job.
An SSH session on an unattended Mac can lack access to the display. A CLI version response alone
does not establish that the WebView painted the page.

## Select a build

Pin the full source commit and the SHA-256 of the DMG before starting the window job. Keep the
old installer and each seeded revision in distinct jobs, with separate evidence. A new build at
the same commit can have a different digest. Record the GitHub run ID, attempt, artifact IDs
and the checksums of the files you actually test.

Use the macOS arm64 candidate from the existing client packaging lane, or the matching
ad-hoc artifacts from a temporary push probe. Keep the checkout containing the verification
scripts separate from the pinned source checkout. Put **only** these files in
`$RUNNER_TEMP/in/` on the visual runner.

- One DMG, its adjacent `bootstrap-manifest.json` and `SHA256SUMS`.
- The unmodified `install.sh` from the selected full source commit. The probe verifies its hash
  and checks that the executable embeds those bytes.

Use the pinned checkout, setup-uv and artifact actions already used by the repository. Disable
checkout credential persistence and dependency caching. Allow only contents read access and,
for a different run, actions read access. Use the built-in artifact action to fetch by run ID
and artifact name. Do not use a signing runner or access a signing identity.

## Run the probe

Use the following step on a fresh runner after checkout, uv setup and artifact download. Provide
`SAMPLE` as `old` or `seeded`, and set `SOURCE_SHA` and `DMG_SHA256` from trusted build evidence.
Set `PROBE_ENVIRONMENT` from the Actions runner environment context. No login, desktop
automation privilege changes or system network settings are needed.

```sh
set -euo pipefail
test "$(uname -sm)" = "Darwin arm64"
cd scripts/verify/dmg_visual
mkdir "$RUNNER_TEMP/evidence"
xcrun swiftc window.swift -o "$RUNNER_TEMP/window"
uv run --no-project --python 3.12 python -I -B probe.py "$SAMPLE" \
  --source-sha "$SOURCE_SHA" --dmg-sha256 "$DMG_SHA256"
```

Run an additional network-allowed control only when diagnosing a failure, on another fresh
runner, with the same SHA pair and `--online-control`. This removes the app process sandbox.
The separate daemon isolation setting stays enabled so discovery cannot reach other machines.

1. The external TCP control must succeed. Both the sandboxed process and its descendant must
   receive EPERM or EACCES on the same external connection and exchange data over loopback.
2. The probe verifies the DMG, attaches it read-only, copies the app and detaches the image.
   It launches the actual executable through `sandbox-exec` with `egress.sb`. The child installer
   inherits the block. Using LaunchServices to open the app can lose the inherited sandbox.
3. Keep the hosted account's real HOME for launchd ownership checks. Require an empty product
   home and redirect XDG, uv, Python and tool state into a private directory. The runner
   controls the exact per-user service, checks its PID against the CLI and checks effective
   isolation separately. LaunchAgent processes do not inherit the app's process sandbox.
4. The Swift helper selects an on-screen window owned by the process PID. The probe runs
   `screencapture -x -o -l<window-id>`, records the owner and digest and classifies the captured
   PNG with Vision. Inspect the PNGs as well. Never upload a whole desktop, a private launch
   URL, the raw CLI response, environment dumps or account data.

## Keep the evidence even on failure

Upload `$RUNNER_TEMP/evidence/evidence.json` and `$RUNNER_TEMP/evidence/*.png` with
`if: always()` to a separate artifact for each sample. Download them with
`gh run download <run-id> --name <artifact-name> --dir <empty-directory>`.
Check the image SHA-256 against the JSON. Keep the run and artifact paths in the handoff.
Delete the temporary probe branch once the evidence has been collected.

| Case | Required evidence |
| --- | --- |
| Old control | `old.png` visibly shows the install error. The installer returned nonzero and there is no receipt, interpreter or service. |
| Seeded install | `fresh.png` shows the actual product page. Require a verified wheel receipt, the selected interpreter, consumed GUI handoff, healthy loopback host and service readiness. |
| Reopen | The standalone CLI GUI and `reopen.png` use the same daemon PID and the unchanged receipt. |
| Diagnostic | Inspect the startup transitions, filtered daemon and bootstrap records, same-home CLI status, launchd state and service detail from the retry. A successful diagnostic retry never turns a failed first launch into a pass. |

Report capture denial as **BLOCKED** with the exact error string. A queued job without a runner
has no capture result. A blank PNG, an error page or a persistent “Installing” label on a seeded
launch fails the visual check even if the installer produced a receipt. A missing OCR match needs
image review. Confirm shutdown, service removal and restoration of the isolation setting. Separate
ad-hoc behavior from Developer ID, notarization, stapling and Gatekeeper results.

The [first hosted comparison](https://github.com/Hyprial/mobe/actions/runs/48995807261) used
`d8fff05003` as the old control and `453d36e7d2` and `8d0d2f26e5` as seeded builds. Its second
attempt captured the old install error. Both seeded installers wrote receipts but stopped at
service readiness. The window image and the bootstrap stage were both needed to identify that
failure.
