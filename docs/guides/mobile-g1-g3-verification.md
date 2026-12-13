# Mobile G1–G3 verification plan

**Status — NOT_RUN.** Run the packaged Android app on an emulator and the packaged iOS app on a simulator. Use one clean candidate commit for both apps, both PC daemons, both Tailcat sidecars and the shared GUI. No physical devices in this run. Record a separate outcome per platform and case.

The PC owns the account, group membership, history, durable inbox and write receipts. The mobile app uses the bundled GUI, native bridge and Tailcat. Neither browser tests nor a successful launch establishes a packaged send. The design gates are in `docs/design/tauri-mobile-client-core-2026-12-06.md` §6, G1–G3.

## Freeze one candidate

1. Choose the first integrated SHA containing the shell, bound-owner and chat fixes. Record the full SHA, clean status, tool versions, platform manifests, hashes of both packages, a sorted file/hash manifest of the shared GUI and hashes of both PC binaries. Compare the GUI files actually bundled on each platform. A source change starts a new round. Set and record per-step deadlines before testing, including the close timeout. A hang at the deadline fails that case.
2. Use disposable CI runners, two isolated, locally signed-in test homes A and B on supported Unix PCs, separate sidecars, temporary app installations and a lab relay. Keep the same owner but different device keys, targetHost values, agents and conversation markers. Never point these tests at a production home, real contacts or a shared relay. Keep raw pairing material out of terminal logs, screenshots and reports.
3. Use the pinned toolchains and build environment in `.github/workflows/mobile-guard.yml`, including the Android SDK, NDK and JDK, and full Xcode with the arm64 simulator runtime. Build the GUI once and transfer its verified dist artifact to each packaging runner. Set WORK to a private, empty absolute path outside the checkout on each runner. These are future CI steps.

```sh
git rev-parse HEAD
git status --porcelain
npm --prefix gui ci
npm --prefix gui run build
MOBE_SKIP_GUI_BUILD=1 MOBE_ANDROID_OUT="$WORK/android" bash scripts/build/package-android-apk.sh x86_64
MOBE_SKIP_GUI_BUILD=1 MOBE_IOS_OUT="$WORK/ios" bash scripts/build/package-ios-app.sh simulator
```

4. Install only on dedicated virtual targets. Use the x86_64 APK for a Linux KVM emulator or the corresponding arm64 build for an arm64 emulator. Select an explicit emulator serial and booted simulator UDID. Confirm `app.mobe.mobile`, a live process, the shell-state IPC marker and no startup crash. Stop on wrong architecture, missing native libraries or mismatched hashes.

```sh
adb -s "$EMU" install "$WORK/android/mobe-mobile-x86_64.apk"
adb -s "$EMU" shell am start -W -n app.mobe.mobile/.MainActivity
xcrun simctl install "$SIM" "$WORK/ios/Mobe.app"
xcrun simctl launch "$SIM" app.mobe.mobile
```

5. On each PC, verify `mobe daemon status --json`, account binding, forwarding readiness and distinct target identities. Create a local test agent and seed a direct conversation with its canonical URI. Use `mobe message group create --title G1-A --member "$AGENT" --json` and an initial group post on A, then repeat with a distinct title and content on B. Record the direct document ID, legacy send ID, group ID and last stable message IDs. Check both `mobe message conversation list --json` and `mobe message history --conversation "$ID" --json`. Controlled host setup is illustrated in `scripts/verify/verify_mobile_live_e2e.py`. Its host-only result is separate evidence.

## G1 — Pair and exchange text in the foreground

Repeat with a fresh binding for each app. Use disposable identifiers in place of secrets. Keep a redacted request trace keyed by app installation, PC, generation and operation correlation ID.

| Case | Exercise | Required observations |
| --- | --- | --- |
| G1.1 | On A run `mobe mobile pair --json` privately. Import introCode, enter the eight digits, name the installation and submit. Withhold confirmation. | The phone stays pending. `mobe mobile status --json` shows the matching pending installation and client public key. No business RPC or readable history before approval. |
| G1.2 | Match the pending client and confirm on A using `mobe mobile confirm "$CLIENT_PUBLIC" --json`. Repeat with a fresh pairing payload on the other platform. Try an expired code and reuse a consumed code. | The poll completes only after confirmation. One active binding, correct connected host, fresh session and readable device status. Invalid attempts create no usable session. Text import and camera scanning have separate results. |
| G1.3 | Inspect the negotiated catalog, then open a listed direct conversation. Compare history with the PC, enter a unique marker, tap Send once and reopen. | Seven admitted methods, only message.send and conversations.post verified as writes. History uses the document ID. Send uses the listed peer and legacy ID. Exactly one PC effect, matching receipt and one outgoing row survive refresh. Peer receipt is a separate observation. No targets or message.query calls. |
| G1.4 | Open the seeded group, inspect its member panel, post one marker and reread on the PC. Test a nonmember separately. | List requests direct and group heads. Get, history and post refer to the same group ID. The bound owner resolves to the existing member. One matching entry, no duplicates, no group creation or member changes. Recheck the member panel with a PC whose home has a confirmed account binding. Refused operations produce no effect. |
| G1.5 | After the PC commits a direct send, suppress just its response with the isolated lab fault injector. Reconnect to A. Repeat for a group post. | Direct shows unknown until message.send.key_lookup on A resolves the original key to the original message. One send, one effect. Reconcile a group post against group history only. Never automatically replay either write. Missing fault injection or proof of commit is BLOCKED. |
| G1.6 | Force-stop the app, keep its data, unlock and relaunch. Select A from known PCs. | Reconnect with the same confirmed binding and a fresh session, without re-entering the code. Verify Keychain on iOS and AndroidKeyStore plus sealed storage on Android with platform diagnostics. Report vault verification separately if only reconnect can be observed. No plaintext secrets in ordinary state, WebView storage or logs. |
| G1.7 | In both themes use wrapped host bars, safe areas and a visible keyboard. At 375, 390, 820 and 821 CSS px where available, tap account → settings → Back, device, a recent, composer and Send. | Record viewport, inset and frame bounds before scrolling, tap outcomes, focus and selected state. Footer stays above the bottom inset. Back and composer remain reachable. The sidebar switches at 820/821. Record unavailable sizes separately from Chromium coverage. |

For G1.3–4, compare pre/post PC history by stable message ID and operation key correlation. Distinguish accepted, unknown and refused. A cleared draft alone proves nothing. The text milestone excludes attachments. Confirm the catalog omits attachment access. Mark the broader authorized attachment journey BLOCKED until supported. Record QR camera capture as BLOCKED if the build only accepts pasted JSON or a code.

## G2 — Switch, catch up and revoke

| Case | Exercise | Required observations |
| --- | --- | --- |
| G2.1 | Pair B with its own PC confirmation. Delay A history and a committed send response. Switch to B, release both responses, then return to A. | The active host, generation, recents, drafts, cursors and pending operations remain isolated. No stale A content or receipt on B. Only A resolves the original key. |
| G2.2 | Freeze the app after recording the last seen ID. Add direct and group entries on A, including enough for multiple pages. Resume, then repeat after a cold restart and a stale cursor. | Compare ordered ID sets with PC history. Warm catch-up uses the last applied cursor and mode=after. An unusable cursor or absent snapshot triggers a fresh read. No gaps or duplication. Record manual reconnect, unread counts and in-app notification behavior separately. No system push is expected. |
| G2.3 | Stop A while connected. Attempt a read and a write, leave B online, restart A and reconnect. Repeat with an isolated replacement home or rotated host identity. | Record time to a visible failure, whether dispatch is unknown and whether a stale session is retired. B stays usable. No silent replay or success while offline. A restart permits catch-up. A changed identity requires new authorization. |
| G2.4 | On A run `mobe mobile revoke --binding-id "$BINDING" --json` while connected. Exercise the existing stream, reconnect, relaunch and try again. Race revocation against one controlled post in another run. | Old stream and stored binding lose access, protected UI clears, other installations and B remain usable. Re-pairing requires PC approval. Order commit and revocation with PC evidence. A pre-revocation commit may exist once. An operation admitted after revocation must never commit. |
| G2.5 | With a controlled compatibility fixture, separately vary major version in both directions, catalog digest and one write revision. Keep version-skew evidence outside the same-SHA success run. | Incompatible major versions refuse the session. Compatible reads stay available. An unverified or incompatible write is disabled and cannot create a PC effect. A matched authorized control succeeds. |

### Bridge error migration

For G2.3, record the exact `code` and `dispatch` on the bridge and in the GUI. A local client transport failure uses `HOST_BRIDGE_TRANSPORT_ERROR` with `not-dispatched`. A lost write response with unknown outcome uses `IPC_TIMEOUT` with `unknown`. Check that the original call is issued once and that reconnect obtains a fresh session. See the [mobile bridge contract](../../contract/mobile-bridge/README.md) for the recovery rules and the old-shell alias.

Upgrade with the full Android or iOS package so the native bridge and GUI move together. For a controlled old-shell fixture, use `TRANSPORT_ERROR` with `not-dispatched` and verify the new GUI retires the connection and reads `shellState`. Keep that fixture evidence separate from the packaged G2.3 run.

## G3 — Network rehearsal and physical limits

1. Start with a reachable LAN session. Interrupt only the lab network, change the emulator or simulator route, suspend, resume and reconnect. Repeat the offline-PC and revoke cases. Measure time to failure, reconnect and first complete catch-up. Record the actual interface path. A host route change cannot prove cellular handoff.
2. Start the test relay from `sidecar/mobe-tailcat/cmd/mobe-tailcat-labrelay` with `-bind` and `-advertise-host` set to a lab address reachable from the two virtual targets and PCs. Keep its stdin open. Use its emitted `derp` object for the PC sidecar configuration and verify the packaged clients can reach that relay. Record a blocker if the packaged client cannot select the lab relay. Do not assume the packaged client forces DERP. In the lab isolate direct peer paths while preserving relay connectivity. With no unrelated traffic, record relay receive/send counters before and after a fresh connect, history read and uniquely marked send. Require bidirectional counter growth, an identified relay path and a matching PC receipt.
3. Keep direct paths unavailable and stop only the test relay. A pending read must fail or close within the recorded test deadline and a new session must fail. Restore the relay, reconnect and prove catch-up with no duplicate write. If the route or counters cannot be attributed to this run, record BLOCKED. If the session still works with both direct paths and this relay unavailable, the claimed relay-only test fails. A transport timeout alone is insufficient.
4. Where available, use mobile-process diagnostics for bounded close, pending reads and before/after client, stream and goroutine counts. Report that check BLOCKED without app-process evidence. Record latency samples and topology. Physical Wi-Fi/cellular handoff, battery drain and real WAN performance remain NOT_RUN. Simulator success cannot close the physical G3 gate.

## Evidence and cleanup

Create one row per case and platform. Use PASS only when all required positive and negative observations were measured, FAIL for a contradiction, BLOCKED for a missing prerequisite and NOT_RUN for untouched cases. Record UNKNOWN for unobserved values. Keep separate verdicts for the text milestone and the broader design gates.

| SHA and artifact hashes | OS, runtime, viewport | Case and PC | Preconditions and fault | Visible result | PC ID and effect count | Elapsed time | Redacted evidence | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pending | Android emulator | each case | pending | UNKNOWN | UNKNOWN | UNKNOWN | pending | NOT_RUN |
| pending | iOS simulator | each case | pending | UNKNOWN | UNKNOWN | UNKNOWN | pending | NOT_RUN |

Save sanitized screenshots and timing traces with simple local labels for each installation, host and operation. Keep addresses, tokens, pairing data, private keys and message content out of reports. Revoke each test binding, verify status, stop the test instances and relay, restore lab routes and remove only the disposable homes and virtual app data created for the run.
