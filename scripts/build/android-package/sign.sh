# shellcheck shell=bash
# Sign, verify and record stages of scripts/build/package-android-apk.sh, sourced by it.
# Decisions (persistent Android signing key, owner approved 2026-12-20):
# - sign_verify_and_record signs the aligned APK with apksigner (v1, v2 and v3),
#   then checks it: apksigner verify must name exactly one signer, whose
#   certificate SHA-256 must equal MOBE_ANDROID_CERT_SHA256 when that is set
#   (always in --sign-staged mode), the DEX must hold the Tauri/Wry host classes,
#   and aapt2 must read back versionCode, versionName, the app name and a
#   launcher icon (#2551). The raw manifest
#   records signing.method (persistent-keystore, explicit-keystore or
#   local-ephemeral-keystore) and signing.certSha256 as apksigner printed it.
# - apksigner verify --print-certs prints "Number of signers: 1" and, per
#   scheme, "V3.0 Signer: certificate SHA-256 digest: <hex>" (v1/v2-only APKs:
#   "Signer #1 certificate SHA-256 digest: <hex>"), lowercase hex without
#   separators (measured in mobile-guard's package-android-unsigned job, run of
#   2026-12-19). Every digest line must name the same certificate; the pin uses
#   the same form.

android_signer_sha256() {
    local log="$1" digests
    grep -qx 'Number of signers: 1' "$log" || fail "apksigner verify must report exactly one signer: $log"
    digests="$(sed -n 's/^.*[Ss]igner.*certificate SHA-256 digest: \([0-9a-f]\{64\}\)$/\1/p' "$log" | sort -u)"
    [[ -n "$digests" && "$digests" != *$'\n'* ]] || \
        fail "apksigner verify must print one signer certificate SHA-256 digest, got: ${digests:-none}"
    printf '%s\n' "$digests"
}

sign_verify_and_record() {
    env MOBE_KEYSTORE_PASSWORD="$STORE_PASS" "$APKSIGNER_BIN" sign \
        --ks "$KEYSTORE_PATH" --ks-key-alias "$KEY_ALIAS" --ks-pass "env:MOBE_KEYSTORE_PASSWORD" \
        --v1-signing-enabled true --v2-signing-enabled true --v3-signing-enabled true \
        --out "$SIGNED_APK" "$ALIGNED_APK"

    VERIFY_LOG="$OUT/apksigner-verify.txt"
    "$APKSIGNER_BIN" verify --verbose --print-certs "$SIGNED_APK" > "$VERIFY_LOG" 2>&1
    CERT_SHA256="$(android_signer_sha256 "$VERIFY_LOG")"
    [[ -z "$EXPECTED_CERT_SHA256" || "$CERT_SHA256" == "$EXPECTED_CERT_SHA256" ]] || \
        fail "signed APK certificate SHA-256 $CERT_SHA256 is not the pinned $EXPECTED_CERT_SHA256"

    DEX_CHECK_DIR="$OUT/dex-check"
    rm -rf "$DEX_CHECK_DIR"
    mkdir -p "$DEX_CHECK_DIR"
    unzip -q "$SIGNED_APK" 'classes*.dex' -d "$DEX_CHECK_DIR"
    DEX_CLASSES_LOG="$OUT/dex-classes.txt"
    : > "$DEX_CLASSES_LOG"
    for dex_file in "$DEX_CHECK_DIR"/classes*.dex; do
        "$DEXDUMP_BIN" "$dex_file" | grep "Class descriptor" >> "$DEX_CLASSES_LOG" || true
    done

    for cls in "Lapp/mobe/mobile/MainActivity;" "Lapp/mobe/mobile/TauriActivity;" "Lapp/mobe/mobile/WryActivity;" "Lapp/mobe/mobile/Rust;" "Lapp/mobe/mobile/RustWebView;" "Lapp/mobe/mobile/Ipc;"; do
        grep -Fq "$cls" "$DEX_CLASSES_LOG" || fail "missing required Tauri/Wry host class in DEX: $cls"
    done

    BADGING_LOG="$OUT/aapt2-badging.txt"
    "$AAPT2_BIN" dump badging "$SIGNED_APK" > "$BADGING_LOG"
    grep -Fq "package: name='app.mobe.mobile' versionCode='$VERSION_CODE' versionName='$VERSION_NAME'" "$BADGING_LOG" || \
        fail "signed APK does not carry versionCode $VERSION_CODE and versionName $VERSION_NAME: $(head -n 1 "$BADGING_LOG")"
    grep -Eq "^application: label='mobe' icon='[^']+'" "$BADGING_LOG" || \
        fail "signed APK has no launcher icon or a different name: $(grep '^application: ' "$BADGING_LOG" || true)"

    MANIFEST_PATH="$OUT/manifest.json"
    run_python - "$SIGNED_APK" "$SHELL_SO_STAGED" "$TAILCAT_SO" "$FRONTEND_INDEX" "$VERIFY_LOG" "$DEX_CLASSES_LOG" "$MANIFEST_PATH" "$API_LEVEL" "$ANDROID_ABI" "$VERSION_NAME" "$VERSION_CODE" "$SIGNING_METHOD" "$CERT_SHA256" <<'PY'
import hashlib, json, os, sys, zipfile
apk, shell_so, tailcat_so, idx_html, v_log, d_log, m_path, api, abi, version_name, version_code, signing_method, cert_sha256 = sys.argv[1:]
def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(65536), b""):
            h.update(c)
    return h.hexdigest()
entries = sorted(zipfile.ZipFile(apk).namelist())
v_lines = [l.strip() for l in open(v_log, encoding="utf-8") if l.strip()]
dex_txt = open(d_log, encoding="utf-8").read()
req = ["Lapp/mobe/mobile/MainActivity;", "Lapp/mobe/mobile/TauriActivity;", "Lapp/mobe/mobile/WryActivity;", "Lapp/mobe/mobile/Rust;", "Lapp/mobe/mobile/RustWebView;", "Lapp/mobe/mobile/Ipc;"]
manifest = {
    "platform": "android", "packageId": "app.mobe.mobile", "versionName": version_name, "versionCode": int(version_code),
    "minSdk": 26, "targetSdk": int(api), "abis": [abi],
    "apk": {"path": apk, "bytes": os.path.getsize(apk), "sha256": sha(apk)},
    "embeddedLibraries": {
        f"lib/{abi}/libmobe_native_shell.so": {"bytes": os.path.getsize(shell_so), "sha256": sha(shell_so)},
        f"lib/{abi}/libmobe_tailcat_mobile.so": {"bytes": os.path.getsize(tailcat_so), "sha256": sha(tailcat_so)},
    },
    "frontendIndexSha256": sha(idx_html), "apkEntryCount": len(entries),
    "hasClassesDex": "classes.dex" in entries, "hasAssetsIndex": "assets/index.html" in entries,
    "verifiedTauriHostClasses": [c for c in req if c in dex_txt],
    "apksignerVerified": True, "apksignerSummary": v_lines,
    "signing": {"method": signing_method, "certSha256": cert_sha256},
}
open(m_path, "w", encoding="utf-8").write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
PY
    printf 'Android APK ready: %s\nAndroid manifest: %s\n' "$SIGNED_APK" "$MANIFEST_PATH"
}
