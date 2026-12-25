# Install, sign in, and diagnose

## Check the host and the existing install

- macOS (Apple silicon or Intel) and glibc Linux (x86_64 or aarch64): use `command -v mobe`. Run `mobe version` if it is found. Check the platform and architecture with `uname -s` and `uname -m`.
- Windows: use `Get-Command mobe -ErrorAction SilentlyContinue` in PowerShell and `mobe version` if found. The public Windows installer targets x64. Verify the actual daemon and agent behavior on the host separately; a successful install is not that verification. Do not run the POSIX installer in native PowerShell.

If `mobe version` succeeds, use that install. If mobe is not on `PATH` but `uv tool list` shows mobe, reopen the terminal or ask the user before using `uv tool update-shell` to configure their shell. Do not reinstall over a working copy to fix a PATH problem. If an older product or a placeholder package is present, do not treat it as a working mobe CLI or migrate its state without direction.

## Find the official source

Use the public GitHub repository the user selected when they added this skill. For a project install with `npx skills`, look in the project-root `skills-lock.json` at `skills.mobe.source`; a GitHub source is an `OWNER/mobe` repository name. Confirm it's the official repository from the user's original install command or selector output; a lock file alone is not proof of origin. If the skill was copied without that provenance, ask for the official repository URL rather than guessing from a registry or search result. Open the repository's README **Installation** section in the browser. No source checkout is needed.

## Install only from a published mobe release

The README's installation section gives the official platform installer URLs and links to the stable `SHA256SUMS`. The installer and its wheel are published separately from this skill. Use the stable track unless the user explicitly chooses another published mobe track. Before running anything, check that there is a `mobe` wheel for your platform in the manifest, not a wheel for an older CLI. If there is no matching mobe wheel or the public script still installs the previous CLI, report installation as blocked. Do not substitute a placeholder package or legacy installer, or assume a Git tag has been updated.

In a new temporary directory, download the exact platform script linked by the README instead of piping it directly to a shell. Set `installer_url` (POSIX) or `$InstallerUrl` (PowerShell) to the corresponding URL from that section first.

macOS and Linux:

```sh
curl -fsSLo mobe-install.sh "$installer_url"
```

Inspect it, then run `sh ./mobe-install.sh` only if it is the mobe installer and the user approved installation.

Windows x64, in PowerShell:

```powershell
Invoke-WebRequest -Uri $InstallerUrl -OutFile 'mobe-install.ps1' -ErrorAction Stop
```

Inspect it, then run `& .\mobe-install.ps1` with the user's approval. Do not change execution policy to bypass a refusal. On either platform, do not proceed after a download error.

The mobe installer verifies the wheel digest and uses uv to install it. Check the installer exit code and confirm with `mobe version` in a new terminal. Installation does not initialize the home or sign the user in. On macOS the desktop app (mobe.app) is a separate download from the release page; when installed, the user can open mobe from Applications instead of running `mobe gui`, which stays in the foreground and stops when its terminal closes.

## Initialize and sign in

On a fresh home, `mobe login` is enough: it prepares the home and starts the daemon when needed. After login submits the owner, the daemon creates the main agent automatically, named `mobe` unless that name is occupied, then `mobe-2`, `mobe-3`, and so on. `mobe init` is optional and does not create agents; use `mobe init --service` when the user wants the daemon to start at login. Do not reinitialize a working home. If login is needed on an existing home, confirm the user wants to reauthenticate as that home's account. A different account needs a different home. Use `mobe login --no-open` if the user needs to open the verification page themselves. The user completes the browser authorization. Do not approve additional enrollment prompts on their behalf.

```text
mobe daemon status --json
mobe doctor --json
```

Verify the login result, including device readiness when reported, and check `daemon.running`. `ok: true` in daemon status can mean only that the status read succeeded. A running bootstrap daemon is not a signed-in serving daemon. A top-level `network` object, present only while waiting, means the device network (used by organizations) is waiting for an internet connection and connects by itself; local agents and messages keep working; do not restart the daemon for it. `network.detail` names the relay list server, and `network.state` gives the cause: `"waiting"` means the relay list server cannot be reached (if other sites open, check the configured relay list address), and `"untrusted"` means its certificate was not accepted, so ask the user to pass the network's login page or correct the clock. A successful login can still report `device.ready: false`; report that separately and diagnose before assuming network operations will work. After a successful sign-in, join an organization only if asked, using the explicit invite link supplied by its administrator. Use `mobe org join -` to supply the invitation on stdin without putting the token in a command argument. With a verified invitation and an interactive terminal, the command signs in if needed, displays the current account and disclosure, then asks once. Piped and `--json` calls require an existing sign-in and ready device. They display the account and disclosure on stderr before submitting the explicit invitation. Verify the result with `mobe org list`; don't retry an ambiguous redemption blindly. `org list` marks the current organization; if the user wants the new one to be the default, run `mobe org use ORG --json` with their approval. To create an organization or invite someone, see `mobe org create --help` and `mobe org invite --help`; an invite link carries connection credentials, so the user sends it privately to the invitee, never to a group or this chat.

## Sign out

`mobe logout --yes --json` removes this home's sign-in. Run it only when the user asks. The home stays bound to the same account; signing in with a different account needs a different home. Agents on this device stop receiving messages until the user signs in again.

## Updates and tracks

```text
mobe version --json
mobe config get updateTrack
mobe daemon upgrade status --json
```

Script installs follow a track (stable, nightly or internal) and upgrade automatically by default. `mobe daemon upgrade` installs the newest version on the track and restarts the daemon (when it installs nothing new it never restarts on its own: it reports `restartRequired: true` if the running daemon's version differs from the installed one or cannot be confirmed, with `mobe daemon restart`, or `mobe daemon upgrade apply` when the pending restart record is for the installed version; `restartRequired` is false when nothing is listening); `mobe config set updateTrack TRACK` and `mobe config set autoUpgrade false` change the settings. Each of these changes state: run it only with the user's approval, and read the result back with the commands above. Moving to a lower track does not downgrade the installed version.

## Pair a phone

Pairing lets the user's phone read and send through this computer; the phone cannot work without a paired, running computer. The user installs the phone app first (TestFlight on iPhone, the release APK on Android). The main path is the desktop app: the device icon at the bottom left → 连接手机 → 配对手机 shows a QR code, the phone scans it with 扫码配对, and the user allows the phone in the same window. The CLI follows the same steps:

```text
mobe mobile pair
mobe mobile confirm --json
mobe mobile confirm ID --json
mobe mobile status --json
mobe mobile revoke --binding-id BINDING_ID --json
```

`pair` prints the 8-digit short code and its expiry (5 minutes), then draws the QR code in the terminal; `--json` also returns the intro and pairing codes for the phone's manual fallback (手动配对). The user scans the code with 扫码配对 in the phone app. `confirm` with no argument only reads: it lists each waiting phone with its name, request expiry and a short id, plus the exact `mobe mobile confirm ID` command, and an empty list when nothing is waiting. Show the name to the user and let them decide. After the user explicitly agrees that it is their phone, the Agent may run `mobe mobile confirm ID` on the computer with the id from that listing. The phone does not run `confirm`, and the Agent must not decide whether to allow it or confirm a phone the user did not recognize. If confirm reports `AMBIGUOUS_TARGET`, allow the phone with its full `clientPublic` from `status`; `PREVIEW_EXPIRED` means the request lapsed, so run `pair` again. `status` also lists paired phones; `revoke` removes one with its `bindingId`.

## Diagnose without changing state

1. Capture `mobe version`, `mobe daemon status --json`, and `mobe doctor --json` on the intended host. Name the failing, warning, or unknown check and its next step. Do not present an unknown check as healthy.
2. If more detail is needed, use `mobe log --component daemon --level error` and narrow by time with `--since`/`--until`. Share only a sanitized excerpt and error codes, not raw diagnostics, message content, credentials, or user paths.
3. Fix the specific problem with the user's approval. `mobe doctor --fix`, daemon restarts, upgrades, and service registration change state; none is a default probe. If the daemon is down, ask before starting it and check status again. Use `mobe init --help` for persistent service setup and check platform support rather than assuming it is available.
