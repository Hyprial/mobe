# shellcheck shell=bash
# Signed and staged collection for scripts/build/package-macos-shell.sh.
#
# Decision record (file header; no other comments by repository rule):
# - Owner 2026-12-11 / KP-433 (2026-12-12): the macOS arm64 package carries
#   Contents/Resources/offline-seed/ alongside bootstrap-manifest.json
#   (sourceCommit, track, installerSha256, seedSha256,
#   target=aarch64-apple-darwin). Staged and signed bootstrap manifests must
#   agree on sourceCommit, track, installerSha256 and target and keep
#   offline-seed/inputs.json identical; only seedSha256 may change after nested
#   Mach-O signing and repository re-sealing. The track is the one the sealed
#   offline-seed manifest.json names (stable, nightly or internal), so the
#   receipt an app writes on first launch keeps its packaging track (#1598).
#   seed_track lives here because package-macos-shell.sh is at its line limit.
# - The three-stage formal flow keeps the keychain unlocked only for
#   sign_preflight, sign and the explicitly unverified handoff. Post-lock
#   verify_signed, both smokes and collect fail closed and collect no DMG or
#   checksums after any failure.
# - A signed collect accepts only the DMG, bootstrap manifest, SHA256SUMS and
#   offline-seed SHA256SUMS digest whose hashes verify_signed recorded on both
#   the signed output and the extracted DMG copy. BUILD-INFO.txt is assembled
#   before append; any failure removes collected files and preserves
#   NOT-SIGNED.txt.
# - This file is sourced by package-macos-shell.sh and uses its path,
#   bootstrap-validation and status functions. It is never run on its own.

SIGNED_SEED_TARGET="aarch64-apple-darwin"
SMOKE_SIGNED_STAGED_DIR=""
SMOKE_SIGNED_SIGNED_DIR=""

first_unsuccessful_stage() {
    local id outcome
    for id in ${ALL_STAGES}; do
        outcome="$(status_of "${id}")"
        if [ "${id}" != collect ] && [ "${outcome}" != success ]; then
            printf '%s (%s)\n' "${id}" "${outcome}"
            return 0
        fi
    done
    printf 'none\n'
}

source_unchanged() {
    [ "$(git -C "${ROOT}" rev-parse HEAD)" = "${SOURCE_SHA}" ] && [ -z "$(git -C "${ROOT}" status --porcelain)" ] && return 0
    echo "HEAD is no longer ${SOURCE_SHA} or the tree is no longer clean; nothing signed is collected"
    git -C "${ROOT}" status --short
    return 1
}

notary_ids() {
    if [ -f "${OUT}/sign-bundle.json" ]; then
        sed -n 's/^ *"id": "\([0-9a-f-][0-9a-f-]*\)",*$/\1/p' "${OUT}/sign-bundle.json"
    fi
}

verified_sha() {
    sed -n "/\"$1\": {/,/}/s/^ *\"$2\": \"\([0-9a-f]\{64\}\)\",*\$/\\1/p" "${OUT}/verify-signed.json"
}

matches_verified() {
    local sum
    sum="$(verified_sha "$1" "$2")"
    if [ -n "${sum}" ] && [ "${sum}" = "$(shasum -a 256 "$3" | sed 's/ .*//')" ]; then
        return 0
    fi
    echo "${3##*/} is not the file verify_signed checked ($1 $2: ${sum:-not recorded})"
    return 1
}

signed_is_sha256() {
    case "$1" in
        *[!0-9a-f]*|"") return 1 ;;
    esac
    [ "${#1}" -eq 64 ]
}

signed_verify_seed_and_manifest() {
    local app_dir="$1" manifest="$2" expected_commit="${3:-}" seed_dir="" req="" seed_sha="" actual_seed_sha=""
    [ ! -e "${app_dir}/Contents/Resources/runtime" ] || { echo "app contains legacy runtime: ${app_dir}"; return 1; }
    seed_dir="${app_dir}/Contents/Resources/offline-seed"
    [ -d "${seed_dir}" ] && [ ! -L "${seed_dir}" ] || { echo "missing regular offline-seed directory: ${seed_dir}"; return 1; }
    [ -z "$(find "${seed_dir}" ! -type d ! -type f -print -quit)" ] || { echo "offline-seed contains non-regular or symlink entry: ${seed_dir}"; return 1; }
    for req in python wheels; do
        [ -d "${seed_dir}/${req}" ] && [ ! -L "${seed_dir}/${req}" ] || { echo "offline-seed missing directory ${req}: ${seed_dir}"; return 1; }
    done
    for req in uv python/bin/python3.12 inputs.json wheels.py inventory.py manifest.json SHA256SUMS; do
        [ -f "${seed_dir}/${req}" ] && [ ! -L "${seed_dir}/${req}" ] || { echo "offline-seed missing regular file ${req}: ${seed_dir}"; return 1; }
    done
    verify_bootstrap_manifest "${manifest}" "${expected_commit}" || return 1
    [ "$(bootstrap_value "${manifest}" track)" = "$(seed_track "${seed_dir}")" ] || { echo "bootstrap manifest track does not match the offline seed manifest: ${manifest}"; return 1; }
    [ "$(bootstrap_value "${manifest}" target)" = "${SIGNED_SEED_TARGET}" ] || { echo "bootstrap manifest target must be ${SIGNED_SEED_TARGET}: ${manifest}"; return 1; }
    seed_sha="$(bootstrap_value "${manifest}" seedSha256)"
    signed_is_sha256 "${seed_sha}" || { echo "bootstrap manifest seedSha256 is invalid: ${manifest}"; return 1; }
    actual_seed_sha="$(file_sha256 "${seed_dir}/SHA256SUMS")"
    [ "${seed_sha}" = "${actual_seed_sha}" ] || { echo "bootstrap manifest seedSha256 does not match offline-seed/SHA256SUMS: ${manifest}"; return 1; }
}

seed_track() {
    sed -n 's/.*"track": "\([a-z]*\)".*/\1/p' "$1/manifest.json" | sed -n '1p'
}

signed_verify_staged_signed_binding() {
    local staged_app="$1" staged_manifest="$2" signed_app="$3" signed_manifest="$4" field=""
    for field in sourceCommit track installerSha256 target; do
        if [ "$(bootstrap_value "${staged_manifest}" "${field}")" != "$(bootstrap_value "${signed_manifest}" "${field}")" ]; then
            echo "signed bootstrap manifest ${field} diverges from staged bootstrap manifest"
            return 1
        fi
    done
    if [ "$(file_sha256 "${staged_app}/Contents/Resources/offline-seed/inputs.json")" != "$(file_sha256 "${signed_app}/Contents/Resources/offline-seed/inputs.json")" ]; then
        echo "signed offline-seed/inputs.json diverges from staged offline-seed/inputs.json"
        return 1
    fi
}

collect_verified() {
    local name="${1##*/}" seed_sums="${SIGNED}/app/mobe.app/Contents/Resources/offline-seed/SHA256SUMS"
    cp "$1" "${OUT}/" || return 1
    cp "${SIGNED}/bootstrap-manifest.json" "${OUT}/" || return 1
    signed_verify_seed_and_manifest "${SIGNED}/app/mobe.app" "${OUT}/bootstrap-manifest.json" "${SOURCE_SHA}" || return 1
    if [ -n "${SMOKE_SIGNED_STAGED_DIR}" ]; then
        signed_verify_staged_signed_binding "${SMOKE_SIGNED_STAGED_DIR}/mobe.app" "${SMOKE_SIGNED_STAGED_DIR}/bootstrap-manifest.json" "${SIGNED}/app/mobe.app" "${OUT}/bootstrap-manifest.json" || return 1
    fi
    (cd "${OUT}" && shasum -a 256 "${name}" bootstrap-manifest.json) > "${OUT}/SHA256SUMS" || return 1
    matches_verified verifiedSha256 "${name}" "${OUT}/${name}" || return 1
    matches_verified finalCopy dmgSha256 "${OUT}/${name}" || return 1
    matches_verified verifiedSha256 bootstrap-manifest.json "${OUT}/bootstrap-manifest.json" || return 1
    matches_verified verifiedSha256 SHA256SUMS "${OUT}/SHA256SUMS" || return 1
    matches_verified verified seedSha256 "${seed_sums}" || return 1
    matches_verified finalCopy seedSha256 "${seed_sums}" || return 1
}

write_not_signed() {
    {
        echo "the Developer ID signed run FAILED; the first stage that did not succeed: $1"
        echo "nothing in this directory is signed, notarized or a release, and no dmg was collected"
        echo "(the ad-hoc dmg of build_app is never collected by a signed run)"
        echo "notary submissions spent by this run (do not resubmit; their status is in sign-bundle.json):"
        notary_ids | sed 's/^/  /'
    } > "${OUT}/NOT-SIGNED.txt"
}

distribution_line() {
    echo "distributable: internal verification only (Developer ID signed, notarized and stapled, clean tree at the requested source sha). External distribution needs the recorded commit to exist on the public remote, which this build does not check"
}

signed_record() {
    echo "signing: Developer ID (--developer-id), app and dmg notarized and stapled; checked on the final artifact and both smokes ran on the app copied out of the final dmg with a quarantine attribute"
    distribution_line
    echo "signed output record:"
    sed 's/^/  /' "${SIGNED}/BUILD-INFO.txt"
}

remove_collected() {
    rm -f "${OUT}/${1##*/}" "${OUT}/bootstrap-manifest.json" "${OUT}/SHA256SUMS"
}

stage_manifest_value() {
    sed -n "s/^$2=//p" "$1" | sed -n '1p'
}

file_sha256() {
    shasum -a 256 "$1" | sed 's/ .*//'
}

collect_build_only() {
    local commit="unknown"
    write_build_info
    printf '%s\n' 'signing: none (--build-only staged output; awaiting --from-staged)' 'distributable: no (unsigned build-only staging directory)' >> "${OUT}/BUILD-INFO.txt"
    if [ "${FAILED}" -ne 0 ] || [ "$(status_of build_app)" != success ] || [ "$(status_of verify_bundle)" != success ]; then
        rm -rf "${OUT}/mobe.app"
        rm -f "${OUT}/stage-manifest.txt" "${OUT}/bootstrap-manifest.json"
        write_not_built
        ls -l "${OUT}"
        [ "${FAILED}" -ne 0 ] || exit 1
        return 0
    fi
    if [ ! -d "${APP}" ]; then
        echo "missing built app under ${APP}"
        exit 1
    fi
    signed_verify_seed_and_manifest "${APP}" "${BOOTSTRAP}" "$(current_source_commit)"
    rm -rf "${OUT}/mobe.app"
    cp -RPp "${APP}" "${OUT}/mobe.app"
    cp "${BOOTSTRAP}" "${OUT}/bootstrap-manifest.json"
    cp "${WORK}/source-info.txt" "${OUT}/source-info.txt"
    cp "${WORK}/tool-versions.txt" "${OUT}/tool-versions.txt"
    signed_verify_seed_and_manifest "${OUT}/mobe.app" "${OUT}/bootstrap-manifest.json" "$(current_source_commit)"
    commit="$(sed -n 's/^commit=//p' "${WORK}/source-info.txt")"
    {
        echo "mode=build-only"
        echo "source_sha=${commit}"
        echo "app=mobe.app"
        echo "target=${SIGNED_SEED_TARGET}"
        echo "bootstrap_manifest_sha256=$(file_sha256 "${OUT}/bootstrap-manifest.json")"
        echo "seed_sha256=$(file_sha256 "${OUT}/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")"
        echo "seed_inputs_sha256=$(file_sha256 "${OUT}/mobe.app/Contents/Resources/offline-seed/inputs.json")"
    } > "${OUT}/stage-manifest.txt"
    ls -l "${OUT}"
}

validate_sign_only_dir() {
    [ -n "${SIGN_ONLY_DIR}" ] || return 0
    local manifest="" mode="" staged_sha="" app_name="" target="" expected_bootstrap_sha="" expected_seed_sha="" expected_inputs_sha="" req=""
    SIGN_ONLY_DIR="$(absolute "${SIGN_ONLY_DIR}")"
    [ -d "${SIGN_ONLY_DIR}" ] || refuse "--from-staged directory does not exist: ${SIGN_ONLY_DIR}"
    [ ! -e "${SIGN_ONLY_DIR}/NOT-BUILT.txt" ] || refuse "--from-staged directory contains NOT-BUILT.txt: ${SIGN_ONLY_DIR}"
    manifest="${SIGN_ONLY_DIR}/stage-manifest.txt"
    [ -f "${manifest}" ] || refuse "--from-staged directory is missing stage-manifest.txt (run --build-only first): ${SIGN_ONLY_DIR}"
    mode="$(stage_manifest_value "${manifest}" mode)"
    [ "${mode}" = "build-only" ] || refuse "--from-staged manifest mode is ${mode:-missing}, expected build-only"
    staged_sha="$(stage_manifest_value "${manifest}" source_sha)"
    [ "${staged_sha}" = "${SOURCE_SHA}" ] || refuse "--from-staged source_sha ${staged_sha:-missing} does not match --source-sha ${SOURCE_SHA}"
    app_name="$(stage_manifest_value "${manifest}" app)"
    [ "${app_name}" = "mobe.app" ] || refuse "--from-staged manifest app entry must be mobe.app, got ${app_name:-missing}"
    target="$(stage_manifest_value "${manifest}" target)"
    [ "${target}" = "${SIGNED_SEED_TARGET}" ] || refuse "--from-staged manifest target must be ${SIGNED_SEED_TARGET}, got ${target:-missing}"
    [ -d "${SIGN_ONLY_DIR}/mobe.app" ] || refuse "--from-staged directory is missing mobe.app: ${SIGN_ONLY_DIR}"
    [ ! -e "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/runtime" ] || refuse "--from-staged mobe.app contains a runtime"
    signed_verify_seed_and_manifest "${SIGN_ONLY_DIR}/mobe.app" "${SIGN_ONLY_DIR}/bootstrap-manifest.json" "${SOURCE_SHA}" || refuse "--from-staged bootstrap manifest or offline-seed is invalid"
    expected_bootstrap_sha="$(stage_manifest_value "${manifest}" bootstrap_manifest_sha256)"
    [ -n "${expected_bootstrap_sha}" ] && [ "${expected_bootstrap_sha}" = "$(file_sha256 "${SIGN_ONLY_DIR}/bootstrap-manifest.json")" ] || refuse "--from-staged bootstrap-manifest.json sha256 mismatch"
    expected_seed_sha="$(stage_manifest_value "${manifest}" seed_sha256)"
    [ -n "${expected_seed_sha}" ] && [ "${expected_seed_sha}" = "$(file_sha256 "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")" ] || refuse "--from-staged offline-seed SHA256SUMS sha256 mismatch"
    expected_inputs_sha="$(stage_manifest_value "${manifest}" seed_inputs_sha256)"
    [ -n "${expected_inputs_sha}" ] && [ "${expected_inputs_sha}" = "$(file_sha256 "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/offline-seed/inputs.json")" ] || refuse "--from-staged offline-seed inputs.json sha256 mismatch"
    for req in source-info.txt tool-versions.txt verify-staged.json verify-bundle.json; do
        [ -f "${SIGN_ONLY_DIR}/${req}" ] || refuse "--from-staged directory is missing required build artifact ${req}"
    done
}

prepare_sign_only() {
    APP="${SIGN_ONLY_DIR}/mobe.app"
    BOOTSTRAP="${SIGN_ONLY_DIR}/bootstrap-manifest.json"
    cp "${SIGN_ONLY_DIR}/tool-versions.txt" "${WORK}/tool-versions.txt"
    cp "${SIGN_ONLY_DIR}/verify-staged.json" "${OUT}/verify-staged.json"
    cp "${SIGN_ONLY_DIR}/verify-bundle.json" "${OUT}/verify-bundle.json"
}

collect_signed_handoff() {
    local dmg="" blocker=""
    write_build_info
    rm -f "${OUT}/SHA256SUMS" "${OUT}/signed-handoff.txt"
    if [ "${FAILED}" -eq 0 ] && ! source_unchanged; then
        blocker="collect (HEAD or the work tree changed during the run)"
    elif [ "${FAILED}" -eq 0 ]; then
        dmg="$(find "${SIGNED}" -maxdepth 1 -name '*_aarch64-signed.dmg' -print)"
        if [ -z "${dmg}" ] || [ ! -f "${dmg}" ]; then
            echo "every signing stage passed but there is no signed dmg in ${SIGNED}"
            dmg=""
        elif [ ! -d "${SIGNED}/app/mobe.app" ] || [ ! -f "${SIGNED}/bootstrap-manifest.json" ] || [ ! -f "${SIGNED}/SHA256SUMS" ] || [ ! -f "${SIGNED}/BUILD-INFO.txt" ] || [ ! -f "${OUT}/sign-bundle.json" ] || [ ! -f "${OUT}/sign-preflight.json" ]; then
            echo "signed handoff is incomplete under ${SIGNED} or ${OUT}"
            dmg=""
        elif ! signed_verify_seed_and_manifest "${SIGNED}/app/mobe.app" "${SIGNED}/bootstrap-manifest.json" "${SOURCE_SHA}"; then
            dmg=""
        elif ! signed_verify_staged_signed_binding "${SIGN_ONLY_DIR}/mobe.app" "${SIGN_ONLY_DIR}/bootstrap-manifest.json" "${SIGNED}/app/mobe.app" "${SIGNED}/bootstrap-manifest.json"; then
            dmg=""
        fi
    fi
    if [ -n "${dmg}" ]; then
        cp "${WORK}/source-info.txt" "${OUT}/source-info.txt"
        cp "${WORK}/tool-versions.txt" "${OUT}/tool-versions.txt"
        {
            echo "mode=signed-unverified-handoff"
            echo "verified=no"
            echo "source_sha=${SOURCE_SHA}"
            echo "target=${SIGNED_SEED_TARGET}"
            echo "staged_dir=${SIGN_ONLY_DIR}"
            echo "signed_dir=${SIGNED}"
            echo "dmg=${dmg##*/}"
            echo "dmg_sha256=$(file_sha256 "${dmg}")"
            echo "bootstrap_manifest_sha256=$(file_sha256 "${SIGNED}/bootstrap-manifest.json")"
            echo "staged_seed_sha256=$(file_sha256 "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")"
            echo "seed_sha256=$(file_sha256 "${SIGNED}/app/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")"
            echo "seed_inputs_sha256=$(file_sha256 "${SIGNED}/app/mobe.app/Contents/Resources/offline-seed/inputs.json")"
            echo "sha256sums_sha256=$(file_sha256 "${SIGNED}/SHA256SUMS")"
            echo "build_info_sha256=$(file_sha256 "${SIGNED}/BUILD-INFO.txt")"
            echo "sign_bundle_sha256=$(file_sha256 "${OUT}/sign-bundle.json")"
        } > "${OUT}/signed-handoff.txt"
        {
            echo "this signed-handoff directory has NOT been verified (verify_signed) or smoke-tested yet"
            echo "nothing in this directory is a collected release; run --smoke-signed after locking the signing keychain"
        } > "${OUT}/NOT-SIGNED.txt"
        {
            echo "signing: Developer ID (--developer-id --from-staged unverified handoff; awaiting post-lock verify_signed and smokes via --smoke-signed)"
            echo "distributable: no (unverified signed handoff awaiting post-lock verification and launch smokes)"
        } >> "${OUT}/BUILD-INFO.txt"
    else
        [ -n "${blocker}" ] || blocker="$(first_unsuccessful_stage)"
        if [ "${blocker}" = none ]; then
            blocker="collect (no signed dmg handoff could be recorded)"
        fi
        if remove_signed_work; then
            echo "the signed work directory was removed" > "${WORK}/signed-cleanup.txt"
        else
            echo "the signed work directory could NOT be removed (a dmg stays attached); its signed copies are not a release" > "${WORK}/signed-cleanup.txt"
        fi
        write_not_signed "${blocker}"
        cat "${WORK}/signed-cleanup.txt" >> "${OUT}/NOT-SIGNED.txt"
        {
            echo "signing: FAILED at ${blocker}; NOT signed with a Developer ID, NOT notarized, NOT a release (NOT-SIGNED.txt)"
            echo "distributable: no (the signed run failed)"
        } >> "${OUT}/BUILD-INFO.txt"
        ls -l "${OUT}"
        [ "${FAILED}" -ne 0 ] || exit 1
        return 0
    fi
    ls -l "${OUT}"
}

validate_smoke_signed_dir() {
    [ -n "${SMOKE_SIGNED_DIR}" ] || return 0
    local manifest="" mode="" verified="" staged_sha="" target="" staged_dir="" signed_dir=""
    local dmg_name="" expected_dmg_sha="" expected_bootstrap_sha="" expected_bi_sha="" expected_sb_sha=""
    local expected_staged_seed_sha="" expected_seed_sha="" expected_inputs_sha="" expected_sums_sha="" req=""
    SMOKE_SIGNED_DIR="$(absolute "${SMOKE_SIGNED_DIR}")"
    [ -d "${SMOKE_SIGNED_DIR}" ] || refuse "--smoke-signed directory does not exist: ${SMOKE_SIGNED_DIR}"
    manifest="${SMOKE_SIGNED_DIR}/signed-handoff.txt"
    [ -f "${manifest}" ] || refuse "--smoke-signed directory is missing signed-handoff.txt: ${SMOKE_SIGNED_DIR}"
    mode="$(stage_manifest_value "${manifest}" mode)"
    [ "${mode}" = "signed-unverified-handoff" ] || refuse "--smoke-signed manifest mode is ${mode:-missing}, expected signed-unverified-handoff"
    verified="$(stage_manifest_value "${manifest}" verified)"
    [ "${verified}" = "no" ] || refuse "--smoke-signed manifest verified flag must be no, got ${verified:-missing}"
    staged_sha="$(stage_manifest_value "${manifest}" source_sha)"
    [ "${staged_sha}" = "${SOURCE_SHA}" ] || refuse "--smoke-signed source_sha ${staged_sha:-missing} does not match --source-sha ${SOURCE_SHA}"
    target="$(stage_manifest_value "${manifest}" target)"
    [ "${target}" = "${SIGNED_SEED_TARGET}" ] || refuse "--smoke-signed target must be ${SIGNED_SEED_TARGET}, got ${target:-missing}"
    staged_dir="$(stage_manifest_value "${manifest}" staged_dir)"
    signed_dir="$(stage_manifest_value "${manifest}" signed_dir)"
    [ -n "${staged_dir}" ] && [ -d "${staged_dir}" ] || refuse "--smoke-signed staged_dir is missing: ${staged_dir:-missing}"
    [ -n "${signed_dir}" ] && [ -d "${signed_dir}" ] || refuse "--smoke-signed signed_dir is missing: ${signed_dir:-missing}"
    [ -d "${staged_dir}/mobe.app" ] || refuse "--smoke-signed staged app is missing: ${staged_dir}/mobe.app"
    [ -d "${signed_dir}/app/mobe.app" ] || refuse "--smoke-signed signed app is missing: ${signed_dir}/app/mobe.app"
    [ ! -e "${signed_dir}/app/mobe.app/Contents/Resources/runtime" ] || refuse "--smoke-signed signed app contains a runtime"
    signed_verify_seed_and_manifest "${staged_dir}/mobe.app" "${staged_dir}/bootstrap-manifest.json" "${SOURCE_SHA}" || refuse "--smoke-signed staged bootstrap manifest or offline-seed is invalid"
    signed_verify_seed_and_manifest "${signed_dir}/app/mobe.app" "${signed_dir}/bootstrap-manifest.json" "${SOURCE_SHA}" || refuse "--smoke-signed signed bootstrap manifest or offline-seed is invalid"
    signed_verify_staged_signed_binding "${staged_dir}/mobe.app" "${staged_dir}/bootstrap-manifest.json" "${signed_dir}/app/mobe.app" "${signed_dir}/bootstrap-manifest.json" || refuse "--smoke-signed staged and signed bootstrap or seed inputs diverge"
    dmg_name="$(stage_manifest_value "${manifest}" dmg)"
    case "${dmg_name}" in
        ""|*/*|..|.) refuse "--smoke-signed manifest dmg entry is invalid: ${dmg_name:-missing}" ;;
        *_aarch64-signed.dmg) ;;
        *) refuse "--smoke-signed dmg ${dmg_name} is not an aarch64 signed dmg" ;;
    esac
    [ -f "${signed_dir}/${dmg_name}" ] || refuse "--smoke-signed signed dmg is missing: ${signed_dir}/${dmg_name}"
    [ -f "${signed_dir}/SHA256SUMS" ] || refuse "--smoke-signed SHA256SUMS is missing under ${signed_dir}"
    [ -f "${signed_dir}/BUILD-INFO.txt" ] || refuse "--smoke-signed BUILD-INFO.txt is missing under ${signed_dir}"
    expected_dmg_sha="$(stage_manifest_value "${manifest}" dmg_sha256)"
    [ -n "${expected_dmg_sha}" ] && [ "${expected_dmg_sha}" = "$(file_sha256 "${signed_dir}/${dmg_name}")" ] || refuse "--smoke-signed signed dmg sha256 mismatch"
    expected_bootstrap_sha="$(stage_manifest_value "${manifest}" bootstrap_manifest_sha256)"
    [ -n "${expected_bootstrap_sha}" ] && [ "${expected_bootstrap_sha}" = "$(file_sha256 "${signed_dir}/bootstrap-manifest.json")" ] || refuse "--smoke-signed bootstrap-manifest.json sha256 mismatch"
    expected_staged_seed_sha="$(stage_manifest_value "${manifest}" staged_seed_sha256)"
    [ -n "${expected_staged_seed_sha}" ] && [ "${expected_staged_seed_sha}" = "$(file_sha256 "${staged_dir}/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")" ] || refuse "--smoke-signed staged offline-seed SHA256SUMS sha256 mismatch"
    expected_seed_sha="$(stage_manifest_value "${manifest}" seed_sha256)"
    [ -n "${expected_seed_sha}" ] && [ "${expected_seed_sha}" = "$(file_sha256 "${signed_dir}/app/mobe.app/Contents/Resources/offline-seed/SHA256SUMS")" ] || refuse "--smoke-signed signed offline-seed SHA256SUMS sha256 mismatch"
    expected_inputs_sha="$(stage_manifest_value "${manifest}" seed_inputs_sha256)"
    [ -n "${expected_inputs_sha}" ] && [ "${expected_inputs_sha}" = "$(file_sha256 "${signed_dir}/app/mobe.app/Contents/Resources/offline-seed/inputs.json")" ] || refuse "--smoke-signed offline-seed inputs.json sha256 mismatch"
    expected_sums_sha="$(stage_manifest_value "${manifest}" sha256sums_sha256)"
    [ -n "${expected_sums_sha}" ] && [ "${expected_sums_sha}" = "$(file_sha256 "${signed_dir}/SHA256SUMS")" ] || refuse "--smoke-signed SHA256SUMS sha256 mismatch"
    expected_bi_sha="$(stage_manifest_value "${manifest}" build_info_sha256)"
    [ -n "${expected_bi_sha}" ] && [ "${expected_bi_sha}" = "$(file_sha256 "${signed_dir}/BUILD-INFO.txt")" ] || refuse "--smoke-signed BUILD-INFO.txt sha256 mismatch"
    for req in source-info.txt tool-versions.txt verify-staged.json verify-bundle.json sign-preflight.json sign-bundle.json; do
        [ -f "${SMOKE_SIGNED_DIR}/${req}" ] || refuse "--smoke-signed directory is missing required artifact ${req}"
    done
    expected_sb_sha="$(stage_manifest_value "${manifest}" sign_bundle_sha256)"
    [ -n "${expected_sb_sha}" ] && [ "${expected_sb_sha}" = "$(file_sha256 "${SMOKE_SIGNED_DIR}/sign-bundle.json")" ] || refuse "--smoke-signed sign-bundle.json sha256 mismatch"
    SMOKE_SIGNED_STAGED_DIR="${staged_dir}"
    SMOKE_SIGNED_SIGNED_DIR="${signed_dir}"
}

prepare_smoke_signed() {
    SIGNED="${SMOKE_SIGNED_SIGNED_DIR}"
    BOOTSTRAP="${SIGNED}/bootstrap-manifest.json"
    cp "${SMOKE_SIGNED_DIR}/tool-versions.txt" "${WORK}/tool-versions.txt"
    cp "${SMOKE_SIGNED_DIR}/verify-staged.json" "${OUT}/verify-staged.json"
    cp "${SMOKE_SIGNED_DIR}/verify-bundle.json" "${OUT}/verify-bundle.json"
    cp "${SMOKE_SIGNED_DIR}/sign-preflight.json" "${OUT}/sign-preflight.json"
    cp "${SMOKE_SIGNED_DIR}/sign-bundle.json" "${OUT}/sign-bundle.json"
}

collect_signed() {
    local dmg="" blocker="" record=""
    if [ -z "${SIGN_ONLY_DIR}" ] && [ -z "${SMOKE_SIGNED_DIR}" ] && [ "$(status_of build_app)" != success ]; then
        write_not_built
    fi
    write_build_info
    rm -f "${OUT}/SHA256SUMS"
    if [ "${FAILED}" -eq 0 ] && ! source_unchanged; then
        blocker="collect (HEAD or the work tree changed during the run)"
    elif [ "${FAILED}" -eq 0 ] && [ "$(status_of verify_signed)" != success ]; then
        blocker="collect (verify_signed did not succeed)"
    elif [ "${FAILED}" -eq 0 ]; then
        dmg="$(find "${SIGNED}" -maxdepth 1 -name '*_aarch64-signed.dmg' -print)"
        if [ -z "${dmg}" ] || [ ! -f "${dmg}" ]; then
            echo "every stage passed but there is no signed dmg in ${SIGNED}"
            dmg=""
        elif ! collect_verified "${dmg}"; then
            remove_collected "${dmg}"
            dmg=""
        elif ! record="$(signed_record)"; then
            echo "the signed record for BUILD-INFO.txt could not be written; the collected files are removed"
            remove_collected "${dmg}"
            blocker="collect (the signed record for BUILD-INFO.txt could not be written)"
            dmg=""
        fi
    fi
    if [ -n "${dmg}" ]; then
        if ! printf '%s\n' "${record}" >> "${OUT}/BUILD-INFO.txt"; then
            echo "BUILD-INFO.txt could not be appended; the collected files are removed"
            remove_collected "${dmg}"
            exit 1
        fi
        rm -f "${SIGNED}/UNFINISHED.txt" "${FINAL}/UNFINISHED.txt"
        rm -f "${OUT}/NOT-SIGNED.txt"
        cat "${OUT}/SHA256SUMS"
    else
        [ -n "${blocker}" ] || blocker="$(first_unsuccessful_stage)"
        if [ "${blocker}" = none ]; then
            blocker="collect (no signed dmg identical to the verified one could be collected)"
        fi
        if remove_signed_work; then
            echo "the signed work directory was removed" > "${WORK}/signed-cleanup.txt"
        else
            echo "the signed work directory could NOT be removed (a dmg stays attached); its signed copies are not a release" > "${WORK}/signed-cleanup.txt"
        fi
        write_not_signed "${blocker}"
        cat "${WORK}/signed-cleanup.txt" >> "${OUT}/NOT-SIGNED.txt"
        {
            echo "signing: FAILED at ${blocker}; NOT signed with a Developer ID, NOT notarized, NOT a release (NOT-SIGNED.txt)"
            echo "distributable: no (the signed run failed)"
        } >> "${OUT}/BUILD-INFO.txt"
        ls -l "${OUT}"
        [ "${FAILED}" -ne 0 ] || exit 1
        return 0
    fi
    ls -l "${OUT}"
}
