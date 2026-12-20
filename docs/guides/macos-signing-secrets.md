# Configure macOS signing secrets

Formal stable macOS packaging uses the approval-gated `release-signing`
environment on GitHub-hosted macOS arm64. Formal internal and nightly packaging
uses the non-gated, dev-only `macos-auto-signing` environment with the same
secret names and a separate Developer ID identity (see
[signing-credentials.md](signing-credentials.md)); admit picks the environment
from the track and signs only the commit the track tag names. The owner supplies a Developer ID Application
identity and an App Store Connect Team API key. No credential belongs in the
checkout, a repository-level secret, a terminal transcript, or a PR.

## 1. Export the Developer ID Application identity

1. On the Mac holding the identity, open **Keychain Access**. Select its keychain
   and **My Certificates**. Find the valid **Developer ID Application**
   certificate for the project's Apple Developer team, not **Developer ID Installer**
   or **Apple Distribution**. Expand the certificate and confirm that its private
   key is present. A certificate alone cannot sign.
2. Select the identity with its private key. Choose **File → Export Items** and
   export as **Personal Information Exchange (.p12)** to a private directory
   outside the checkout. Use a strong, single-line export password and retain
   it in a password manager. This is the `.p12` password, not the Mac's login
   or keychain password.
3. From that private directory, copy the base64 encoding of the exported file
   directly to the clipboard (replace the example filename if needed):

   ```sh
   base64 -i cert.p12 | pbcopy
   ```

   Paste it into `MACOS_DEVELOPER_ID_P12_BASE64` in step 3 below. Base64 is
   not encryption; do not print, paste into chat, or save the encoded material
   in a file.

## 2. Create the notary Team API key

1. In [App Store Connect](https://appstoreconnect.apple.com/), choose
   **Users and Access → Integrations → App Store Connect API → Team Keys**.
   The Account Holder may need to request API access first. Use the same
   Apple Developer team as the signing certificate.
2. Choose **Generate API Key** (or **+**), enter a descriptive name for this CI
   key, choose the **Developer** role, and generate it. Use a **Team** key,
   not an individual key.
3. Copy the **Key ID** on the key's row and the **Issuer ID** shown on the Team
   Keys page. Download the `.p8` private key using **Download API Key**. Apple
   makes the download available only once; keep the protected original in
   approved credential storage, not in the checkout or a shared folder.
4. Copy the encoded `.p8` directly to the clipboard. Substitute its actual
   filename for `notary.p8`, then paste the result into
   `APPLE_NOTARY_API_KEY_P8_BASE64` in GitHub:

   ```sh
   base64 -i notary.p8 | pbcopy
   ```

## 3. Add the environment secrets and review the run

In the repository, go to **Settings → Environments → release-signing**.
Confirm that the owner is a required reviewer and the deployment branch policy
allows only `dev`. Under **Environment secrets**, choose **Add secret** for each
entry:

| Name | Value |
| --- | --- |
| `MACOS_DEVELOPER_ID_P12_BASE64` | Base64 of the Developer ID Application `.p12` export |
| `MACOS_DEVELOPER_ID_P12_PASSWORD` | Password chosen when exporting the `.p12` |
| `APPLE_NOTARY_API_KEY_P8_BASE64` | Base64 of the App Store Connect Team API `.p8` file |
| `APPLE_NOTARY_API_KEY_ID` | Key ID of that Team API key |
| `APPLE_NOTARY_API_ISSUER_ID` | Issuer ID from the Team Keys page |

Paste each encoded blob directly after copying it. Clear the clipboard after
use (`pbcopy </dev/null`) and remove the local working copies once the secrets
and any protected backups have been saved. Do not add these names to the
repository's general Actions secrets.

For a formal run, inspect the workflow, the source commit and the requested
inputs before approving the pending `release-signing` job in **Actions**. The
job is dispatched from `dev` with `signing=formal` and macOS selected. The build
runs before the job imports the identity. The job stores the API key as
`mobe-notary` in the temporary keychain, then restores the original keychain
search list and removes that keychain before verifying the signed artifact and
running launch smokes. An authorized run is required to validate the deployed
secrets and the Apple signing and notarization path.
