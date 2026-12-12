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

Use a temporary push-only branch under `probe/offline-dmg-visual-*`. The helper refuses self-hosted runners. Use the following step on a fresh runner after checkout, uv setup and artifact download. Provide
`SAMPLE` as `old` or `seeded`, and set `SOURCE_SHA` and `DMG_SHA256` from trusted build evidence.
Set `PROBE_ENVIRONMENT` from the Actions runner environment context. The probe uses
passwordless sudo to apply an ephemeral packet filter only inside this disposable VM.
Never run it on a workstation or on a shared Mac. Download every input, install uv and
prepare Python before enabling the filter.

```sh
set -euo pipefail
test "$(uname -sm)" = "Darwin arm64"
cd scripts/verify/dmg_visual
mkdir "$RUNNER_TEMP/evidence"
uv python install 3.12
xcrun swiftc window.swift -o "$RUNNER_TEMP/window"
uv run --no-project --python 3.12 python -I -B probe.py "$SAMPLE" \
  --source-sha "$SOURCE_SHA" --dmg-sha256 "$DMG_SHA256"
```

Add an `if: always()` step with the same environment before uploading artifacts.
The runner releases its PF anchor in a finally block and also arms a bounded watchdog.
The final cleanup step handles an interruption.

```sh
if test -f "$RUNNER_TEMP/pf-state.json"; then
  uv run --offline --no-project --python 3.12 python -I -B scripts/verify/dmg_visual/offline.py restore
fi
```

1. Verify the DMG and installer, mount the image read-only, copy the app and detach.
   Stay on the original shipped executable. Keep a clean real runner HOME for launchd,
   redirect XDG, Python, tool and cache directories, and reject existing product state.
2. The probe verifies successful connectivity first, then uses `sudo -n pfctl` to activate
   a named anchor. It allows lo0 and blocks non-loopback egress for IPv4 and IPv6,
   including the daemon launched by launchd. Inspect the effective rules in the evidence.
   A live IPv6 external connection is unmeasured on hosts without an IPv6 route.
3. Before launch and after reopen, curl must fail to reach the external control, PyPI,
   wheel files, uv, Python and release download hosts. Test both ordinary DNS and
   previously resolved addresses. Require IPv4 and IPv6 loopback exchanges to succeed.
   Reject evidence if the filter dropped out early. Remove the anchor, disable PF
   when the job enabled it, then verify connectivity before artifact upload.
4. First launch must register the service itself. Do not pre-register it with a separate
   CLI run. Check the launchd PID against the receipt-selected CLI and service status.
   The CLI GUI between the two native launches must keep that same daemon.
5. The Swift helper selects an on-screen window by the launched process PID. Use
   `screencapture -x -o -l<window-id>` and record its owner and PNG digest.
   Inspect the screenshots even when Vision recognizes the page. Do not upload a
   desktop image, launch grant, raw CLI response, environment dump or account data.

Use `--online-control` only for a separate fresh job with the same pinned DMG when diagnosing
a failure. Keep the app and installer unmodified and report the different network policy.

### Why process sandboxing cannot test first launch

In the launchd control (run `49002449460`) a
one-shot job running `/usr/bin/true` loaded directly. Inside `sandbox-exec`, both an
outbound-denial profile and `(version 1)(allow default)` returned
`Bootstrap failed: 5: Input/output error`. The same-home diagnostic found a written but
unloaded plist and no running daemon. The launchd-spawned service would also be outside
the parent process sandbox. Use that sandbox only for isolated installer checks.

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
| Diagnostic | Inspect the startup transitions, filtered daemon and bootstrap records, same-home CLI status and launchd state. A diagnostic retry cannot establish first-launch success. |

Report capture denial as **BLOCKED** with the exact error string. A queued job without a runner
has no capture result. A blank PNG, an error page or a persistent “Installing” label on a seeded
launch fails the visual check even if the installer produced a receipt. A missing OCR match needs
image review. Confirm shutdown, service removal and restoration of the isolation setting. Separate
ad-hoc behavior from Developer ID, notarization, stapling and Gatekeeper results.

The first hosted comparison (`gh run view 48995807261`) used
`d8fff05003` as the old control and `453d36e7d2` and `8d0d2f26e5` as seeded builds. Its second
attempt captured the old install error. Both seeded installers wrote receipts but stopped at
service readiness. The window image and the bootstrap stage were both needed to identify that
failure.

## Daily layout checks

The daily workflow builds an instrumented test copy only. [WebdriverIO's Tauri service](https://webdriver.io/docs/wdio-tauri-service)
uses the [embedded driver](https://tauri.app/develop/tests/webdriver/) to capture the real
WKWebView. These images omit native window decorations. Keep them separate from window
captures of an unmodified DMG. The first launch uses the real installed CLI. The conversation
fixture uses the repository's Contract Mock success scenario and the connected-phone fixture
uses the existing mobile footer test bridge. Neither fixture proves a real account or phone.

The failing reference for the signed-out screen is
`visual-online-control/fresh.png` from run `49001880658` (artifact `16628711919`).
In this 1024 × 681 window the sidebar ended at x=300 and the first dark title pixels
were near x=302, y=31. The login button started at y=226 where the prompt background
ended. Those are image observations. The daily check measures CSS bounds. It requires
at least `--ui-space-4` between sidebar and title, a title top at or below 44 pixels
from the top of the native window including its chrome, and at least `--ui-space-2`
between the prompt and the login action. Record the raw bounds and actual viewport
alongside the image. A failed layout assertion must keep its screenshot.

Check the selected conversation at widths 1200 and 1440 in light and dark themes.
The agent avatar is 28 CSS pixels, its gap to the name is 8, the centers line up
within one pixel, the subject button is 44 pixels high, and native button appearance
is disabled. Inspect the title and selected-row pixels for unexpected white bands.
A white light-theme surface alone is legitimate. The pre-fix alignment measurements
are negative controls. They do not establish that an old packaged build painted a band.

For the connected phone shell, check 375 × 667, 390 × 844, 820 × 1024 and 821 × 1024,
then reduce each height by 260. The frame must start below the host bar. Account and
device buttons must be in bounds and hit-testable without scrolling. The earlier
390 × 844 failure had a frame bottom of 939 with account and device tops of 888 and 887.
Report a viewport mismatch if the runner clamps a requested size.

### Distinguish snapshot padding from a visible band

The daily driver measures the outer window and DOM viewport separately. Before pixel checks
and upload, it removes bottom rows only when the image height matches the viewport plus
the measured `chromeHeight`, scaled by PNG width divided by viewport width. It preserves
every viewport row, including the footer. A viewport-sized image passes through unchanged.
Each measured sample records `removedRows` in physical pixels and the SHA-256 of the saved
PNG. A capture taken after a driver failure without layout measurements stays raw.
Never trim a band based on its color or apply this crop to native window captures.

The [AppKit control](https://github.com/Hyprial/mobe/actions/runs/49018998096/artifacts/16637100006)
paired a WebDriver snapshot with native `screencapture` images of the same window immediately
before and after. Both native captures were pixel-identical. The WebDriver PNG matched
[the original snapshot](https://github.com/Hyprial/mobe/actions/runs/49016730942/artifacts/16634919268)
byte for byte. In `results.json`, `scan.before.native` and `scan.after.native` recorded the
same window and WKWebView frames, 1024 × 681, with the WebView at (0, 0). AppKit's
`contentLayoutRect` and the DOM viewport were both 1024 × 653.

| Capture | Rows in the 1024 × 681 image, counted from the top |
| --- | --- |
| Native window | Title bar 0–27, page 28–680. The sidebar reached the last row. |
| Raw WKWebView snapshot | Page 0–652, uniform padding 653–680. The native title bar was absent. |

The 1180 × 792 viewport showed the same 28 extra rows in its raw snapshot. Keep using
`titleTopInWindow` for the title check. If a band appears inside the measured viewport,
compare with a same-window native capture and report any visible regression.
