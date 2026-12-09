# shellcheck shell=bash
# Collection of a --developer-id run of scripts/build/package-macos-shell.sh,
# sourced by it (never run on its own; it uses that script's variables and
# status functions).
#
# Decision record (file header; no other comments by repository rule):
# - Moved out of package-macos-shell.sh unchanged (PR #2980 review 38872:
#   that file had reached the 1000-line limit); the decisions on signed
#   collection are in its header and in packaging/clients/README.md
#   "Developer ID signing".
# - Two changes from the same review: the signed record for BUILD-INFO.txt is
#   assembled before anything is appended, and when it cannot be (the signed
#   output has no BUILD-INFO.txt) the dmg, manifest and SHA256SUMS already
#   copied into --out are removed and the run fails like any other collect
#   failure (signed work removed, NOT-SIGNED.txt naming collect), so
#   NOT-SIGNED.txt's "no dmg was collected" stays true. An append to
#   BUILD-INFO.txt that fails removes the copies too and fails collect. A passing collect also
# - S4b (t1rd / owner 2026-12-10): adds `collect_build_only`, `validate_sign_only_dir`,
#   `prepare_sign_only`, `collect_signed_handoff`, `validate_smoke_signed_dir`, and
#   `prepare_smoke_signed` so CI splits formal packaging into three stages:
#   1) `--build-only` (keychain locked): dependency install, build, bundle verify;
#   2) `--developer-id --from-staged <dir>` (keychain unlocked): ONLY
#      sign_preflight, sign (notarize/staple), and an explicitly unverified
#      handoff record (NO verify_signed, NO launch smokes, NO release collection
#      while unlocked);
#   3) `--smoke-signed <dir>` (after `if: always()` keychain lock): runs
#      verify_signed (keychain-free --verify-only --extract-to), smoke_sigterm,
#      smoke_kill9 on the quarantined signed app copy, and fail-closed
#      `collect_signed` (any verify or smoke failure removes signed work and
#      collects zero DMG/manifest/SHA256SUMS).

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

collect_verified() {
    local name="${1##*/}"
    cp "$1" "${OUT}/" || return 1
    cp "${SIGNED}/runtime-manifest.json" "${OUT}/" || return 1
    (cd "${OUT}" && shasum -a 256 "${name}" runtime-manifest.json) > "${OUT}/SHA256SUMS" || return 1
    matches_verified verifiedSha256 "${name}" "${OUT}/${name}" || return 1
    matches_verified finalCopy dmgSha256 "${OUT}/${name}" || return 1
    matches_verified verifiedSha256 runtime-manifest.json "${OUT}/runtime-manifest.json" || return 1
    matches_verified verifiedSha256 SHA256SUMS "${OUT}/SHA256SUMS" || return 1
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
    local wheel
    wheel="$(find "${WHEEL_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" -print -quit)"
    if [ -n "${wheel}" ] && uv run --no-project --python "${PYTHON_VERSION}" python scripts/ci/wheel_source_remote.py "${wheel}" >&2; then
        echo "distributable: internal verification only (Developer ID signed, notarized and stapled, clean tree at the requested source sha, the wheel records the public source remote). External distribution needs the recorded commit to exist on the public remote, which this build does not check; until the repository has moved to GitHub, signed packages are not distributed externally (owner decision 2026-11-19, KP-100)"
    else
        echo "distributable: no (the wheel does not record the public source remote: for internal testers only, not for distribution)"
    fi
}

signed_record() {
    echo "signing: Developer ID (--developer-id), app and dmg notarized and stapled; checked on the final artifact and both smokes ran on the app copied out of the final dmg with a quarantine attribute"
    distribution_line
    echo "signed output record:"
    sed 's/^/  /' "${SIGNED}/BUILD-INFO.txt"
}

remove_collected() {
    rm -f "${OUT}/${1##*/}" "${OUT}/runtime-manifest.json" "${OUT}/SHA256SUMS"
}

stage_manifest_value() {
    sed -n "s/^$2=//p" "$1" | sed -n '1p'
}

file_sha256() {
    shasum -a 256 "$1" | sed 's/ .*//'
}

collect_build_only() {
    local wheel="" wheel_count=0 runtime_manifest="" commit="unknown"
    write_build_info
    printf '%s\n' 'signing: none (--build-only staged output; awaiting --from-staged)' 'distributable: no (unsigned build-only staging directory)' >> "${OUT}/BUILD-INFO.txt"
    if [ "${FAILED}" -ne 0 ] || [ "$(status_of build_app)" != success ] || [ "$(status_of verify_bundle)" != success ]; then
        rm -rf "${OUT}/mobe.app" "${OUT}/stage-manifest.txt"
        write_not_built
        ls -l "${OUT}"
        [ "${FAILED}" -ne 0 ] || exit 1
        return 0
    fi
    wheel_count="$(find "${WHEEL_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" | wc -l | tr -d ' ')"
    if [ "${wheel_count}" -ne 1 ]; then
        echo "expected exactly 1 wheel matching ${WHEEL_GLOB} in ${WHEEL_DIR}, found ${wheel_count}"
        exit 1
    fi
    wheel="$(find "${WHEEL_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" -print -quit)"
    runtime_manifest="${APP}/Contents/Resources/runtime/runtime-manifest.json"
    if [ ! -d "${APP}" ] || [ ! -f "${runtime_manifest}" ]; then
        echo "missing built app or runtime-manifest.json under ${APP}"
        exit 1
    fi
    rm -rf "${OUT}/mobe.app"
    cp -RPp "${APP}" "${OUT}/mobe.app"
    cp "${wheel}" "${OUT}/${wheel##*/}"
    cp "${WORK}/source-info.txt" "${OUT}/source-info.txt"
    cp "${WORK}/tool-versions.txt" "${OUT}/tool-versions.txt"
    commit="$(sed -n 's/^commit=//p' "${WORK}/source-info.txt")"
    {
        echo "mode=build-only"
        echo "source_sha=${commit}"
        echo "app=mobe.app"
        echo "wheel=${wheel##*/}"
        echo "runtime_manifest_sha256=$(file_sha256 "${OUT}/mobe.app/Contents/Resources/runtime/runtime-manifest.json")"
        echo "wheel_sha256=$(file_sha256 "${OUT}/${wheel##*/}")"
    } > "${OUT}/stage-manifest.txt"
    ls -l "${OUT}"
}

validate_sign_only_dir() {
    [ -n "${SIGN_ONLY_DIR}" ] || return 0
    local manifest="" mode="" staged_sha="" app_name="" wheel_name="" expected_rt_sha="" expected_wheel_sha="" wheel_count=0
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
    [ -d "${SIGN_ONLY_DIR}/mobe.app" ] || refuse "--from-staged directory is missing mobe.app: ${SIGN_ONLY_DIR}"
    [ -f "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/runtime/runtime-manifest.json" ] || refuse "--from-staged mobe.app is missing runtime-manifest.json"
    expected_rt_sha="$(stage_manifest_value "${manifest}" runtime_manifest_sha256)"
    [ -n "${expected_rt_sha}" ] && [ "${expected_rt_sha}" = "$(file_sha256 "${SIGN_ONLY_DIR}/mobe.app/Contents/Resources/runtime/runtime-manifest.json")" ] || refuse "--from-staged runtime-manifest.json sha256 mismatch"
    wheel_name="$(stage_manifest_value "${manifest}" wheel)"
    case "${wheel_name}" in
        ""|*/*|..|.) refuse "--from-staged manifest wheel entry is invalid: ${wheel_name:-missing}" ;;
        *-macosx_13_0_arm64.whl) ;;
        *) refuse "--from-staged wheel ${wheel_name} does not match ${WHEEL_GLOB}" ;;
    esac
    [ -f "${SIGN_ONLY_DIR}/${wheel_name}" ] || refuse "--from-staged directory is missing staged wheel: ${wheel_name}"
    wheel_count="$(find "${SIGN_ONLY_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" | wc -l | tr -d ' ')"
    [ "${wheel_count}" -eq 1 ] || refuse "--from-staged directory must contain exactly 1 wheel, found ${wheel_count}"
    expected_wheel_sha="$(stage_manifest_value "${manifest}" wheel_sha256)"
    [ -n "${expected_wheel_sha}" ] && [ "${expected_wheel_sha}" = "$(file_sha256 "${SIGN_ONLY_DIR}/${wheel_name}")" ] || refuse "--from-staged wheel sha256 mismatch"
    local req
    for req in source-info.txt tool-versions.txt verify-staged.json verify-bundle.json; do
        [ -f "${SIGN_ONLY_DIR}/${req}" ] || refuse "--from-staged directory is missing required build artifact ${req}"
    done
}

prepare_sign_only() {
    APP="${SIGN_ONLY_DIR}/mobe.app"
    WHEEL_DIR="${SIGN_ONLY_DIR}"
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
        elif [ ! -d "${SIGNED}/app/mobe.app" ] || [ ! -f "${SIGNED}/runtime-manifest.json" ] || [ ! -f "${SIGNED}/SHA256SUMS" ] || [ ! -f "${SIGNED}/BUILD-INFO.txt" ] || [ ! -f "${OUT}/sign-bundle.json" ] || [ ! -f "${OUT}/sign-preflight.json" ]; then
            echo "signed handoff is incomplete under ${SIGNED} or ${OUT}"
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
            echo "staged_dir=${SIGN_ONLY_DIR}"
            echo "signed_dir=${SIGNED}"
            echo "dmg=${dmg##*/}"
            echo "dmg_sha256=$(file_sha256 "${dmg}")"
            echo "runtime_manifest_sha256=$(file_sha256 "${SIGNED}/runtime-manifest.json")"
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
    local manifest="" mode="" verified="" staged_sha="" staged_dir="" signed_dir=""
    local dmg_name="" expected_dmg_sha="" expected_rt_sha="" expected_bi_sha="" expected_sb_sha="" wheel_count=0 req=""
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
    staged_dir="$(stage_manifest_value "${manifest}" staged_dir)"
    signed_dir="$(stage_manifest_value "${manifest}" signed_dir)"
    [ -n "${staged_dir}" ] && [ -d "${staged_dir}" ] || refuse "--smoke-signed staged_dir is missing: ${staged_dir:-missing}"
    [ -n "${signed_dir}" ] && [ -d "${signed_dir}" ] || refuse "--smoke-signed signed_dir is missing: ${signed_dir:-missing}"
    [ -d "${signed_dir}/app/mobe.app" ] || refuse "--smoke-signed signed app is missing: ${signed_dir}/app/mobe.app"
    wheel_count="$(find "${staged_dir}" -maxdepth 1 -name "${WHEEL_GLOB}" | wc -l | tr -d ' ')"
    [ "${wheel_count}" -eq 1 ] || refuse "--smoke-signed staged_dir must contain exactly 1 wheel, found ${wheel_count}"
    dmg_name="$(stage_manifest_value "${manifest}" dmg)"
    case "${dmg_name}" in
        ""|*/*|..|.) refuse "--smoke-signed manifest dmg entry is invalid: ${dmg_name:-missing}" ;;
        *_aarch64-signed.dmg) ;;
        *) refuse "--smoke-signed dmg ${dmg_name} is not an aarch64 signed dmg" ;;
    esac
    [ -f "${signed_dir}/${dmg_name}" ] || refuse "--smoke-signed signed dmg is missing: ${signed_dir}/${dmg_name}"
    [ -f "${signed_dir}/runtime-manifest.json" ] || refuse "--smoke-signed runtime-manifest.json is missing under ${signed_dir}"
    [ -f "${signed_dir}/SHA256SUMS" ] || refuse "--smoke-signed SHA256SUMS is missing under ${signed_dir}"
    [ -f "${signed_dir}/BUILD-INFO.txt" ] || refuse "--smoke-signed BUILD-INFO.txt is missing under ${signed_dir}"
    expected_dmg_sha="$(stage_manifest_value "${manifest}" dmg_sha256)"
    [ -n "${expected_dmg_sha}" ] && [ "${expected_dmg_sha}" = "$(file_sha256 "${signed_dir}/${dmg_name}")" ] || refuse "--smoke-signed signed dmg sha256 mismatch"
    expected_rt_sha="$(stage_manifest_value "${manifest}" runtime_manifest_sha256)"
    [ -n "${expected_rt_sha}" ] && [ "${expected_rt_sha}" = "$(file_sha256 "${signed_dir}/runtime-manifest.json")" ] || refuse "--smoke-signed runtime-manifest.json sha256 mismatch"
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
    WHEEL_DIR="${SMOKE_SIGNED_STAGED_DIR}"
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
