# shellcheck shell=bash
# App Store stages of scripts/build/package-ios-app.sh, sourced by it in app-store mode.
# Decisions (TestFlight, owner approved 2026-12-20):
# - The bundle is assembled without an Xcode project, so the keys Xcode would
#   write are added here: DTPlatformVersion, DTSDKName, DTSDKBuild,
#   DTPlatformBuild, DTXcode, DTXcodeBuild, DTCompiler and BuildMachineOSBuild
#   from the active Xcode, UILaunchScreen (iOS 14+ launch screen without a
#   storyboard), UIRequiredDeviceCapabilities arm64 and all four orientations
#   (iPad multitasking). actool compiles a single 1024 px AppIcon from the
#   Tauri icon after sips drops its alpha channel (App Store icons may not be
#   transparent), and its partial Info.plist is merged in.
# - Mobe.xcarchive follows the layout xcodebuild -exportArchive reads
#   (Products/Applications/Mobe.app and an Info.plist with
#   ApplicationProperties). ExportOptions.plist selects app-store-connect,
#   destination upload, manual signing with an Apple Distribution certificate
#   and the App Store profile for app.mobe.mobile named by PROFILE_NAME
#   (MOBE_IOS_PROFILE_NAME, default "mobe CI App Store" for stable; the
#   automatic tracks use "mobe CI App Store Auto", owner 2026-12-20), no
#   Xcode-managed version or build number, no
#   symbols, internal TestFlight only and teamID from MOBE_IOS_TEAM_ID.
# - Entitlements (2026-12-20, keychain OSStatus -34018 without them): the
#   archived copy of the bundle is re-signed ad hoc with application-identifier
#   and keychain-access-groups <team>.app.mobe.mobile, the team identifier and
#   get-task-allow false. xcodebuild -exportArchive keeps the archived
#   entitlements when it re-signs, and an App Store profile grants
#   keychain-access-groups <team>.* by default. The simulator and device modes
#   and their codesign call are not touched here.
# - Every Info.plist key is written with plutil -replace, so a key the main
#   script already declares (such as UILaunchScreen) is overwritten, not
#   duplicated or refused.
# - No credential is read and nothing is signed with a real identity here.
# - Export compliance (owner, 2026-12-20): Apple recorded build 0.5.6 (1.1) as
#   using no non-exempt encryption (standard algorithms only, France = No), so
#   the bundle declares ITSAppUsesNonExemptEncryption false and later uploads
#   skip the questionnaire. The keys and their basis live in
#   ios-package/export_compliance.py; app_store_export_compliance writes them,
#   and mobile-guard checks the archived Info.plist carries them.
# - xcodebuild -version is captured whole and parsed afterwards, never piped
#   into a reader that stops early (mobile-guard runs 50577921284 and
#   50585565356, 2026-12-20): when awk exited after the first line, xcodebuild
#   wrote its second line into a closed pipe and aborted with
#   NSFileHandleOperationException (Broken pipe), which pipefail turned into a
#   failed app-store build.

app_store_export_compliance() {
    run_python "$SCRIPT_DIR/ios-package/export_compliance.py" --apply "$1" || \
        fail "cannot write the export-compliance keys"
}

app_store_need_tools() {
    need sips
    need ditto
    need sw_vers
    [[ -x /usr/libexec/PlistBuddy ]] || fail "missing required tool: /usr/libexec/PlistBuddy"
    xcrun --find actool >/dev/null 2>&1 || fail "missing required tool: actool (full Xcode)"
}

app_store_xcode_number() {
    local version="$1" major minor patch
    IFS=. read -r major minor patch <<<"$version"
    printf '%02d%d%d' "$major" "${minor:-0}" "${patch:-0}"
}

app_store_compile_icon() {
    local catalog="$OUT/app-store-assets/Assets.xcassets"
    local icon_set="$catalog/AppIcon.appiconset"
    local partial="$OUT/app-store-assets/partial-info.plist"
    rm -rf "$OUT/app-store-assets"
    mkdir -p "$icon_set"
    printf '{"info":{"author":"xcode","version":1}}\n' > "$catalog/Contents.json"
    printf '{"images":[{"filename":"AppIcon.png","idiom":"universal","platform":"ios","size":"1024x1024"}],"info":{"author":"xcode","version":1}}\n' > "$icon_set/Contents.json"
    sips -s format jpeg -z 1024 1024 "$ROOT/clients/native/src-tauri/icons/icon.png" --out "$OUT/app-store-assets/AppIcon.jpg" >/dev/null
    sips -s format png "$OUT/app-store-assets/AppIcon.jpg" --out "$icon_set/AppIcon.png" >/dev/null
    xcrun actool "$catalog" --compile "$APP_BUNDLE" --platform iphoneos \
        --minimum-deployment-target "$MIN_IOS_VERSION" --app-icon AppIcon \
        --target-device iphone --target-device ipad \
        --output-partial-info-plist "$partial"
    [[ -f "$APP_BUNDLE/Assets.car" ]] || fail "actool produced no Assets.car"
    /usr/libexec/PlistBuddy -c "Merge $partial" "$APP_BUNDLE/Info.plist" >/dev/null
}

app_store_xcode_versions() {
    local xcode_info
    xcode_info="$(xcodebuild -version)"
    xcode_version="$(awk '/^Xcode /{print $2; exit}' <<<"$xcode_info")"
    xcode_build="$(awk '/^Build version /{print $3; exit}' <<<"$xcode_info")"
}

add_app_store_bundle_keys() {
    app_store_need_tools
    local plist="$APP_BUNDLE/Info.plist"
    local sdk_version sdk_build xcode_version xcode_build
    sdk_version="$(xcrun --sdk "$SDK_NAME" --show-sdk-version)"
    sdk_build="$(xcrun --sdk "$SDK_NAME" --show-sdk-build-version)"
    app_store_xcode_versions
    [[ -n "$sdk_version" && -n "$sdk_build" && -n "$xcode_version" && -n "$xcode_build" ]] || \
        fail "cannot read the Xcode and iOS SDK versions"
    plutil -replace DTPlatformVersion -string "$sdk_version" "$plist"
    plutil -replace DTSDKName -string "$SDK_NAME$sdk_version" "$plist"
    plutil -replace DTSDKBuild -string "$sdk_build" "$plist"
    plutil -replace DTPlatformBuild -string "$sdk_build" "$plist"
    plutil -replace DTXcode -string "$(app_store_xcode_number "$xcode_version")" "$plist"
    plutil -replace DTXcodeBuild -string "$xcode_build" "$plist"
    plutil -replace DTCompiler -string "com.apple.compilers.llvm.clang.1_0" "$plist"
    plutil -replace BuildMachineOSBuild -string "$(sw_vers -buildVersion)" "$plist"
    plutil -replace UILaunchScreen -json '{}' "$plist"
    plutil -replace UIRequiredDeviceCapabilities -json '["arm64"]' "$plist"
    app_store_export_compliance "$plist"
    plutil -replace UISupportedInterfaceOrientations -json '["UIInterfaceOrientationPortrait","UIInterfaceOrientationPortraitUpsideDown","UIInterfaceOrientationLandscapeLeft","UIInterfaceOrientationLandscapeRight"]' "$plist"
    app_store_compile_icon
}

write_app_store_archive() {
    ARCHIVE_PATH="$OUT/Mobe.xcarchive"
    rm -rf "$ARCHIVE_PATH"
    mkdir -p "$ARCHIVE_PATH/Products/Applications" "$ARCHIVE_PATH/dSYMs"
    ditto "$APP_BUNDLE" "$ARCHIVE_PATH/Products/Applications/Mobe.app"
    run_python - "$ARCHIVE_PATH/Info.plist" "$OUT/ExportOptions.plist" "$OUT/app-store.entitlements" "$MARKETING_VERSION" "$BUILD_NUMBER" "$TEAM_ID" "$PROFILE_NAME" <<'PY'
import datetime
import plistlib
import sys

archive_info, export_options, entitlements, marketing_version, build_number, team_id, profile_name = sys.argv[1:]
app_id = f"{team_id}.app.mobe.mobile"
with open(entitlements, "wb") as fh:
    plistlib.dump(
        {
            "application-identifier": app_id,
            "com.apple.developer.team-identifier": team_id,
            "get-task-allow": False,
            "keychain-access-groups": [app_id],
        },
        fh,
    )
with open(archive_info, "wb") as fh:
    plistlib.dump(
        {
            "ApplicationProperties": {
                "ApplicationPath": "Applications/Mobe.app",
                "Architectures": ["arm64"],
                "CFBundleIdentifier": "app.mobe.mobile",
                "CFBundleShortVersionString": marketing_version,
                "CFBundleVersion": build_number,
            },
            "ArchiveVersion": 2,
            "CreationDate": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
            "Name": "Mobe",
            "SchemeName": "Mobe",
        },
        fh,
    )
with open(export_options, "wb") as fh:
    plistlib.dump(
        {
            "destination": "upload",
            "manageAppVersionAndBuildNumber": False,
            "method": "app-store-connect",
            "provisioningProfiles": {"app.mobe.mobile": profile_name},
            "signingCertificate": "Apple Distribution",
            "signingStyle": "manual",
            "teamID": team_id,
            "testFlightInternalTestingOnly": True,
            "uploadSymbols": False,
        },
        fh,
    )
PY
    plutil -lint "$ARCHIVE_PATH/Info.plist" "$OUT/ExportOptions.plist" "$OUT/app-store.entitlements" >/dev/null
    codesign --force --sign - --entitlements "$OUT/app-store.entitlements" "$ARCHIVE_PATH/Products/Applications/Mobe.app"
    codesign --verify --strict "$ARCHIVE_PATH/Products/Applications/Mobe.app"
    codesign -d --entitlements - --xml "$ARCHIVE_PATH/Products/Applications/Mobe.app" 2>/dev/null | grep -F "$TEAM_ID.app.mobe.mobile" >/dev/null || \
        fail "the archived app does not carry the keychain entitlements"
}
