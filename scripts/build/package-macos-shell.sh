#!/usr/bin/env bash
# Package the native shell as a macOS arm64 mobe.app and .dmg, locally.
#
# Decision record (file header; no other comments by repository rule):
# - Owner decision 2026-11-17: packaging is done by this one script, run by a
#   developer on a Mac during development without waiting for CI;
#   automated packaging on the CI runner was deferred. Owner decision
#   2026-11-20: packaging is not done in CI at all. The two manual workflows
#   that called this script (shell-macos-candidate.yml, ad hoc, and
#   shell-macos-signed.yml, --developer-id) are deleted; an operator runs it
#   by hand (packaging/clients/README.md "Package by hand"), choosing the
#   source commit and setting the source remote variable.
# - Without --developer-id (the default): candidate only. The app is signed ad hoc by Tauri
#   (`signingIdentity` "-"); the script never signs with a Developer ID, never
#   notarizes, never publishes or uploads and reads no secret. Stages, outputs
#   and file names are those of the ad-hoc script before milestone 2, with two
#   deliberate changes (PR #2980 reviews): verify_bundle also runs
#   packaging/clients/signing/archives.py on the built app (read only), so an
#   archive the signing tool would refuse fails the ordinary build, and
#   BUILD-INFO.txt says `signing: ad hoc` and `distributable: no`.
# - With --developer-id (owner 2026-11-19, KP-100): sign_bundle.py signs,
#   notarizes and staples the app and DMG. Identity, notary profile and clean
#   --source-sha are explicit; --skip-smoke is refused and no ad-hoc fallback
#   exists. sign_preflight checks the identity and profile before the build.
#   verify_signed checks the final DMG, extracts its app with quarantine, and
#   both smokes launch that copy. Mounts are detached before signed work is
#   removed. collect accepts only hashes recorded by verify_signed.
# - Signed failures remove signed work and the collected DMG, bootstrap
#   manifest and checksums. NOT-SIGNED.txt names the blocker and spent notary
#   submissions; UNFINISHED.txt remains after interruption until collect passes.
# - Formal output is internal verification only until an operator confirms the
#   recorded source commit exists on the public remote. The build never contacts
#   GitHub and never prints the signing identity SHA-1. The bootstrap manifest
#   replaces the retired wheel/runtime evidence throughout collection.
# - Stages, in this order, each announced with `==> <id>`: source, host,
#   node, toolchain, tauri_cli, stage, verify_staged, build_app,
#   verify_bundle, smoke_sigterm, smoke_kill9, collect. The first failing
#   stage stops the build path (later stages are reported as not run);
#   collect always runs, so evidence survives a failed run. The two smokes
#   are independent launches: a failing smoke_sigterm does not stop
#   smoke_kill9 (each reports its own result); they are NOT RUN only when an
#   earlier build-path stage failed. The summary at the end lists every stage
#   as PASSED, FAILED, SKIPPED (--skip-smoke) or NOT RUN, and the stage line
#   of a stage that did not run says NOT RUN too ("skipped" belongs to
#   --skip-smoke alone).
#   Every stage runs in a subshell with errexit on (the runner runs a `run:`
#   as `bash -e -o pipefail`, bash 3.2 on the Mac host), so a stage cannot
#   half-succeed; a tolerated absence is tested explicitly.
# - Pins live in this header's first variable block and nowhere else: uv
#   0.11.7, cargo 1.93.1, tauri-cli 2.12.2, Node major 24 and Python 3.12.
#   Version checks compare the exact version word, so 0.11.70 does not pass
#   for 0.11.7. The Python pin is exported as UV_PYTHON before any other
#   command, so it covers every uv call the script and its helpers make. The
#   toolchain stage prints the interpreter uv actually selects and refuses
#   anything but a 3.12 with the GIL; this interpreter runs packaging helpers
#   on the host and is never embedded in the app.
# - Signing is switched off at the source: at start the script unsets every
#   APPLE_* variable (Tauri signs and notarizes from APPLE_SIGNING_IDENTITY,
#   APPLE_CERTIFICATE*, APPLE_API_*, APPLE_ID, APPLE_PASSWORD, APPLE_TEAM_ID)
#   and TAURI_SIGNING_PRIVATE_KEY*, so "never notarizes" holds even when a
#   developer's shell has them set. It prints the names, never a value.
# - Exit status: 0 every required stage passed; 1 a build or verification
#   stage failed; 2 a usage error or a refused input (unknown option, a
#   --source-sha that is malformed, is not HEAD or meets a dirty tree, a
#   non-empty --out), refused before anything is built or deleted.
# - Node 24 is host-provided, never installed (run 50856, 2026-11-17: the
#   Homebrew default `node` on the runner account is a newer major that the
#   machine owner keeps). A v24 `node` already on PATH is kept; otherwise
#   only NODE24_BIN_CANDIDATES (default: the keg-only Homebrew formula
#   /opt/homebrew/opt/node@24/bin) is searched, for a directory whose `node`
#   reports v24.* and that also has `npm`; it is put in front of PATH for the
#   rest of the run. Never downloads Node, never falls back to another
#   major, fails with the hint `brew install node@24`. The Intel prefix is
#   not listed (a Rosetta Node on the asserted arm64 host would be a silent
#   mismatch). The toolchain stage re-resolves `node` and `npm` and reads
#   `npm version --json`, so an `npm` under another Node is refused.
# - tauri-cli is built with `cargo install --locked` into a directory. Without
#   --tauri-cli-dir that is a fresh mktemp directory removed at exit, never a
#   persistent tool cache that a pushed branch could have replaced (owner
#   decision on PR #2889, 2026-11-17). --tauri-cli-dir is a developer
#   convenience: it names the directory and reuses an install whose version
#   is exactly the pin.
# - Owner 2026-12-12: first install uses an arm64 offline seed. Seal final
#   nested code before the application, and check the mounted copy.
# - --source-sha <40-hex>: refuse (exit 2, before any stage) unless HEAD is
#   that commit and the tree is clean (untracked files count). Without it a
#   local build from a dirty tree
#   is allowed, but the summary and BUILD-INFO.txt state the commit, whether
#   the tree was dirty and the tool versions, so a dirty build is never taken
#   for a clean one.
# - Smokes need a window server. --skip-smoke is for a machine without one
#   and is reported as SKIPPED, never as passed; the manual smoke commands
#   are in packaging/clients/README.md.
# - Collect copies only what exists, writes SHA256SUMS only for a dmg and
#   bootstrap-manifest.json that are present (never an empty file; run 50856
#   uploaded a lone 0-byte SHA256SUMS), and when the build did not succeed
#   writes NOT-BUILT.txt naming the first stage that did not succeed with
#   every build-path stage's outcome. A missing dmg after a successful build
#   is an error. Stale dmg and app output of an earlier run is removed before
#   the build so it cannot be collected as this run's. A signed run collects
#   only what verify_signed checked: after the copy, the dmg, the manifest
#   and the regenerated SHA256SUMS must have the SHA-256 recorded in
#   verify-signed.json (`verifiedSha256`, and `finalCopy.dmgSha256` of the
#   dmg that was attached for the smokes), else nothing signed is collected.
#   A signed run writes NOT-SIGNED.txt as soon as --out exists ("did not
#   finish"); sign and verify_signed pass --mark-unfinished, so sign_bundle
#   writes UNFINISHED.txt into the signed work directory before renaming it
#   into place and into dist/shell-macos-work/final before copying the app
#   there (review 38872: no unmarked moment). Only a passing collect removes
#   them (NOT-SIGNED.txt last); a run killed before collect leaves them.
#   Ctrl-C during a smoke (measured 2026-11-20) failed that stage and
#   collect removed the signed work; the interrupted smoke stops its app and
#   the isolated home's daemon itself (PR #3022, measured on the Mac with two
#   SIGINTs: exit 130, nothing left). Collect
#   re-checks HEAD == --source-sha and a clean tree; a change collects nothing.
# - The WebKit data of the smoke lands in the account's
#   ~/Library/{WebKit,Caches}/com.hyprial.mobe and
#   ~/Library/HTTPStorages/com.hyprial.mobe.binarycookies whatever HOME
#   is (KP-096). The script lists those entries and never deletes them.
# - The verifier and the smokes make a short parent under SHORT_TMP (default
#   /tmp; the macOS AF_UNIX limit is 103 bytes) and every stage that makes one
#   removes it when empty on every exit path, failure included.
# - The daemon of the isolated home that `mobe gui` leaves running is
#   expected and is stopped by the verifier and the smoke themselves
#   (packaging/clients/README.md "Daemon of the isolated home"); the script
#   only runs them.
# - The collection of a signed run lives in
#   scripts/build/macos-package/signed-collect.sh, sourced next to this file
#   (review 38872: this file had reached the 1000-line limit).
# - The file can be sourced without running (the tests call single stages with
#   fake tools on PATH); init_paths recomputes every path from ROOT.
# - S4b (t1rd / owner 2026-12-10): three-stage formal CI split so no build,
#   verification, smoke or app launch runs while the signing keychain is
#   unlocked: (1) `--build-only` (locked); (2) `--developer-id --from-staged
#   <staged> --skip-prenotarize-launch` (unlocked: ONLY sign_preflight, sign
#   without pre-notarize launch, and unverified handoff); (3) `--smoke-signed
#   <signed-stage>` (after keychain lock: verify_signed, both smokes, collect).
#   Candidate and local single-invocation `--developer-id` modes are unchanged.
# - Works on the bash 3.2 of macOS: no associative arrays, mapfile, or
#   empty-array expansion under `set -u`.

set -euo pipefail

UV_VERSION="0.11.7"
CARGO_VERSION="1.93.1"
TAURI_CLI_VERSION="2.12.2"
NODE_MAJOR="24"
PYTHON_VERSION="3.12"
SHORT_TMP="${SHORT_TMP:-/tmp}"
NODE24_BIN_CANDIDATES="${NODE24_BIN_CANDIDATES:-/opt/homebrew/opt/node@24/bin}"

export UV_PYTHON="${PYTHON_VERSION}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

clear_signing_variables() {
    local name cleared=""
    for name in $(compgen -v APPLE_) $(compgen -v TAURI_SIGNING_PRIVATE_KEY); do
        cleared="${cleared} ${name}"
        unset "${name}"
    done
    SIGNING_CLEARED="${cleared# }"
}

SIGNING_CLEARED=""
clear_signing_variables

init_paths() {
    DEFAULT_OUT="${ROOT}/dist/shell-macos"
    WORK="${ROOT}/dist/shell-macos-work"
    BOOTSTRAP="${WORK}/bootstrap-manifest.json"
    SEED="${ROOT}/clients/native/src-tauri/offline-seed"
    BUNDLE="${ROOT}/clients/native/src-tauri/target/release/bundle"
    APP="${BUNDLE}/macos/mobe.app"
    SIGNED="${WORK}/signed"
    FINAL="${WORK}/final"
}

init_paths
source "$(dirname "${BASH_SOURCE[0]}")/macos-package/signed-collect.sh"

OUT=""
DEVELOPER_ID=0
BUILD_ONLY=0
SIGN_ONLY_DIR=""
SMOKE_SIGNED_DIR=""
SKIP_PRENOTARIZE_LAUNCH=0
IDENTITY_ARG=""
NOTARY_PROFILE=""
NOTARY_MINUTES=""
TAURI_CLI_DIR=""
SKIP_SMOKE=0
SOURCE_SHA=""
OWN_TAURI_DIR=""
STATUS=""
FAILED=0
STOPPED=0

usage() {
    cat <<'EOF'
Usage: scripts/build/package-macos-shell.sh [options]

Package the native shell as mobe.app and .dmg on a macOS arm64 Mac:
host check, Node 24 selection, pinned toolchain check, tauri-cli install,
bootstrap and legal staging, cargo tauri build, signature and bundle check,
the two launch smokes, collection of the results.
Without --developer-id: an ad-hoc signed candidate only, no Developer ID
signing, no notarization, no publishing, no upload, no secret.

Options:
  --out <dir>            output directory for the .app/.dmg checksums and
                         evidence (default: dist/shell-macos under the
                         repository, git-ignored and emptied on each run; any
                         other directory must not exist or must be empty)
  --tauri-cli-dir <dir>  install tauri-cli into <dir> and reuse an existing
                         install of exactly the pinned version (default: a
                         fresh temporary directory removed at exit)
  --skip-smoke           skip the two launch smokes (a machine without a
                         window server); reported as SKIPPED, never as passed
  --build-only           run build and bundle verification stages only, staging
                         mobe.app, bootstrap manifest, and build metadata into
                         --out without signing or smokes (for locked-keychain CI)
  --smoke-signed <dir>   verify a --from-staged unverified handoff directory
                         (verify_signed --extract-to), run both launch smokes on
                         the quarantined signed app copy, and collect the final
                         signed bundle into --out (keychain locked; needs
                         --source-sha, refuses --skip-smoke)
  --source-sha <40-hex>  refuse unless HEAD is this commit and the tree is clean
  -h, --help             show this help

Developer ID signing (off unless --developer-id is given):
  --developer-id         sign, notarize and staple with packaging/clients/
                         sign_bundle.py after the build; needs --source-sha,
                         one of --identity / --discover-identity and
                         --notary-profile; refuses --skip-smoke. The signed
                         dmg is named mobe_<version>_aarch64-signed.dmg
                         and is collected only when every stage passed
  --from-staged <dir>    with --developer-id: run only sign_preflight and sign
                         from a --build-only directory, writing an unverified
                         handoff for post-lock --smoke-signed
  --skip-prenotarize-launch
                         with --developer-id --from-staged: forward to
                         sign_bundle.py so no app launches while the keychain
                         is unlocked (post-lock verify_signed still runs its
                         final launch check)
  --identity <40-hex>    SHA-1 of the Developer ID Application identity
  --discover-identity    use the single valid Developer ID Application identity
  --notary-profile <p>   name of the stored notary credentials profile
  --notary-timeout-minutes <n>
                         notary wait per submission (default: sign_bundle's, 30)

Environment:
  NODE24_BIN_CANDIDATES  directories searched for a Node 24 with npm when the
                         node on PATH is not v24 (default:
                         /opt/homebrew/opt/node@24/bin)

Exit status:
  0  every required stage passed
  1  a build or verification stage failed (the summary names it)
  2  a usage error or a refused input: unknown option, --source-sha that is
     malformed, is not HEAD or meets a dirty tree, or a non-empty --out, or a
     signing option that is malformed, incomplete or given without
     --developer-id; nothing was built or deleted

The script pins Python 3.12 itself (UV_PYTHON) and unsets every APPLE_* and
TAURI_SIGNING_* variable before it starts: without --developer-id it never
signs with a Developer ID and never notarizes.
EOF
}

die_usage() {
    echo "$1" >&2
    usage >&2
    exit 2
}

refuse() {
    echo "refused: $1" >&2
    exit 2
}

parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --out) [ "$#" -ge 2 ] || die_usage "--out needs a directory"; OUT="$2"; shift 2 ;;
            --tauri-cli-dir) [ "$#" -ge 2 ] || die_usage "--tauri-cli-dir needs a directory"; TAURI_CLI_DIR="$2"; shift 2 ;;
            --source-sha) [ "$#" -ge 2 ] || die_usage "--source-sha needs a commit"; SOURCE_SHA="$2"; shift 2 ;;
            --skip-smoke) SKIP_SMOKE=1; shift ;;
            --build-only) BUILD_ONLY=1; shift ;;
            --from-staged) [ "$#" -ge 2 ] || die_usage "--from-staged needs a staged directory"; SIGN_ONLY_DIR="$2"; shift 2 ;;
            --smoke-signed) [ "$#" -ge 2 ] || die_usage "--smoke-signed needs a signed-handoff directory"; SMOKE_SIGNED_DIR="$2"; shift 2 ;;
            --skip-prenotarize-launch) SKIP_PRENOTARIZE_LAUNCH=1; shift ;;
            --developer-id) DEVELOPER_ID=1; shift ;;
            --identity) [ "$#" -ge 2 ] || die_usage "--identity needs a SHA-1"; [ -z "${IDENTITY_ARG}" ] || die_usage "give one of --identity and --discover-identity"; check_identity "$2"; IDENTITY_ARG="--identity=$2"; shift 2 ;;
            --discover-identity) [ -z "${IDENTITY_ARG}" ] || die_usage "give one of --identity and --discover-identity"; IDENTITY_ARG="--discover-identity"; shift ;;
            --notary-profile) [ "$#" -ge 2 ] || die_usage "--notary-profile needs a name"; NOTARY_PROFILE="$2"; shift 2 ;;
            --notary-timeout-minutes) [ "$#" -ge 2 ] || die_usage "--notary-timeout-minutes needs a number"; NOTARY_MINUTES="$2"; shift 2 ;;
            -h|--help) usage; exit 0 ;;
            *) die_usage "unknown option: $1" ;;
        esac
    done
    check_signing_options
}

check_identity() {
    case "$1" in
        *[!0-9A-Fa-f]*|"") die_usage "--identity must be the 40-hex SHA-1 of a Developer ID Application identity" ;;
    esac
    [ "${#1}" -eq 40 ] || die_usage "--identity must be the 40-hex SHA-1 of a Developer ID Application identity"
}

check_signing_options() {
    if [ "${BUILD_ONLY}" -eq 1 ]; then
        [ "${DEVELOPER_ID}" -eq 0 ] || die_usage "--build-only cannot be combined with --developer-id"
        [ -z "${SIGN_ONLY_DIR}" ] || die_usage "--build-only cannot be combined with --from-staged"
        [ -z "${SMOKE_SIGNED_DIR}" ] || die_usage "--build-only cannot be combined with --smoke-signed"
    fi
    if [ -n "${SMOKE_SIGNED_DIR}" ]; then
        [ "${DEVELOPER_ID}" -eq 0 ] || die_usage "--smoke-signed cannot be combined with --developer-id"
        [ -z "${SIGN_ONLY_DIR}" ] || die_usage "--smoke-signed cannot be combined with --from-staged"
        [ -n "${SOURCE_SHA}" ] || die_usage "--smoke-signed needs --source-sha: a signed artifact names a clean commit"
        [ "${SKIP_SMOKE}" -eq 0 ] || die_usage "--smoke-signed refuses --skip-smoke: both smokes run on the signed app"
    fi
    if [ "${SKIP_PRENOTARIZE_LAUNCH}" -eq 1 ]; then
        [ "${DEVELOPER_ID}" -eq 1 ] && [ -n "${SIGN_ONLY_DIR}" ] || die_usage "--skip-prenotarize-launch requires --developer-id and --from-staged"
    fi
    if [ "${DEVELOPER_ID}" -eq 0 ]; then
        if [ -n "${IDENTITY_ARG}${NOTARY_PROFILE}${NOTARY_MINUTES}${SIGN_ONLY_DIR}" ]; then
            die_usage "--identity, --discover-identity, --notary-profile, --notary-timeout-minutes and --from-staged need --developer-id"
        fi
        return 0
    fi
    [ -n "${IDENTITY_ARG}" ] || die_usage "--developer-id needs --identity <40-hex> or --discover-identity"
    [ -n "${SOURCE_SHA}" ] || die_usage "--developer-id needs --source-sha: a signed artifact names a clean commit"
    [ "${SKIP_SMOKE}" -eq 0 ] || die_usage "--developer-id refuses --skip-smoke: both smokes run on the signed app"
    case "${NOTARY_PROFILE}" in
        ""|[!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) die_usage "--developer-id needs --notary-profile <name> (letters, digits, '.', '_' or '-')" ;;
    esac
    [ "${#NOTARY_PROFILE}" -le 64 ] || die_usage "--notary-profile is longer than 64 characters"
    if [ -n "${NOTARY_MINUTES}" ]; then
        case "${NOTARY_MINUTES}" in
            *[!0-9]*|0*) die_usage "--notary-timeout-minutes must be 1..1440" ;;
        esac
        [ "${#NOTARY_MINUTES}" -le 4 ] && [ "${NOTARY_MINUTES}" -le 1440 ] || die_usage "--notary-timeout-minutes must be 1..1440"
    fi
}

absolute() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s/%s\n' "$(pwd)" "$1" ;;
    esac
}

cleanup() {
    if [ -n "${OWN_TAURI_DIR}" ]; then
        rm -rf "${OWN_TAURI_DIR}"
    fi
}

set_status() {
    STATUS="${STATUS}$1=$2
"
}

status_of() {
    local line
    while IFS= read -r line; do
        case "${line}" in
            "$1="*) printf '%s\n' "${line#*=}"; return 0 ;;
        esac
    done <<EOF
${STATUS}
EOF
    printf 'not-run\n'
}

run_stage() {
    local id="$1" fn="$2" scope="${3:-stops}" rc
    echo "==> ${id}"
    set +e
    ( set -euo pipefail; "${fn}" )
    rc=$?
    set -e
    if [ "${rc}" -eq 0 ]; then
        set_status "${id}" success
    else
        set_status "${id}" failure
        FAILED=1
        if [ "${scope}" = stops ]; then
            STOPPED=1
        fi
        echo "stage ${id} failed (exit ${rc})" >&2
    fi
}

skip_stage() {
    echo "==> $1 ($2)"
    set_status "$1" "$3"
}

short_parent() {
    TEMP_PARENT="$(mktemp -d "${SHORT_TMP}/$1.XXXXXX")"
    trap remove_short_parent EXIT
}

remove_short_parent() {
    if [ -n "${TEMP_PARENT:-}" ]; then
        rmdir "${TEMP_PARENT}" 2>/dev/null || true
    fi
}

stage_source() {
    local head dirty
    head="$(git -C "${ROOT}" rev-parse HEAD)"
    dirty=no
    if [ -n "$(git -C "${ROOT}" status --porcelain)" ]; then
        dirty=yes
    fi
    printf 'commit=%s\ndirty=%s\n' "${head}" "${dirty}" > "${WORK}/source-info.txt"
    echo "commit ${head}, tree dirty: ${dirty}"
    if [ "${dirty}" = yes ] && [ -z "${SOURCE_SHA}" ]; then
        echo "warning: the tree is dirty; this build is not reproducible from the commit alone"
    fi
}

check_source_sha() {
    local head
    [ -n "${SOURCE_SHA}" ] || return 0
    case "${SOURCE_SHA}" in
        *[!0-9a-f]*) refuse "invalid source sha: ${SOURCE_SHA}" ;;
    esac
    [ "${#SOURCE_SHA}" -eq 40 ] || refuse "invalid source sha length: ${SOURCE_SHA}"
    head="$(git -C "${ROOT}" rev-parse HEAD)"
    [ "${head}" = "${SOURCE_SHA}" ] || refuse "HEAD ${head} is not the requested source ${SOURCE_SHA}"
    if [ -n "$(git -C "${ROOT}" status --porcelain)" ]; then
        git -C "${ROOT}" status --short >&2
        refuse "the tree is not clean; --source-sha needs a clean tree"
    fi
}

stage_host() {
    local host
    host="$(uname -s)/$(uname -m)"
    case "${host}" in
        Darwin/arm64) echo "host ${host}" ;;
        *) echo "this script packages macOS arm64 only, host is ${host}"; exit 1 ;;
    esac
    sw_vers
}

stage_node() {
    local current="none" dir version
    rm -f "${WORK}/node-bin"
    if command -v node >/dev/null; then
        current="$(node --version)"
    fi
    case "${current}" in
        v${NODE_MAJOR}.*) echo "node on PATH is $(command -v node) ${current}"; exit 0 ;;
    esac
    for dir in ${NODE24_BIN_CANDIDATES}; do
        if [ -x "${dir}/node" ] && [ -x "${dir}/npm" ]; then
            version="$("${dir}/node" --version)"
            case "${version}" in
                v${NODE_MAJOR}.*)
                    echo "${dir}" > "${WORK}/node-bin"
                    echo "node on PATH is ${current}; the following stages use ${dir}/node ${version}"
                    exit 0
                    ;;
            esac
        fi
    done
    echo "native packaging Node ${NODE_MAJOR}: node on PATH is ${current} and no node and npm reporting v${NODE_MAJOR} in ${NODE24_BIN_CANDIDATES}"
    echo "install it on the host with: brew install node@${NODE_MAJOR}"
    exit 1
}

version_word_is() {
    case "$1" in
        "$2 $3"|"$2 $3 "*) return 0 ;;
    esac
    return 1
}

stage_toolchain() {
    local tool uv_out cargo_out npm_node python_out
    for tool in git uv cargo node npm codesign hdiutil; do
        command -v "${tool}" || { echo "missing ${tool}"; exit 1; }
    done
    uv_out="$(uv --version)"
    version_word_is "${uv_out}" uv "${UV_VERSION}" || { echo "unexpected uv: ${uv_out} (pinned ${UV_VERSION})"; exit 1; }
    cargo_out="$(cargo --version)"
    version_word_is "${cargo_out}" cargo "${CARGO_VERSION}" || { echo "unexpected cargo: ${cargo_out} (pinned ${CARGO_VERSION})"; exit 1; }
    case "$(node --version)" in
        v${NODE_MAJOR}.*) echo "$(command -v node) $(node --version)" ;;
        *) echo "native packaging Node ${NODE_MAJOR}, found $(node --version)"; exit 1 ;;
    esac
    npm_node="$(npm version --json | grep '"node":' | tr -d ' ",')"
    case "${npm_node}" in
        node:${NODE_MAJOR}.*) echo "$(command -v npm) $(npm --version) ${npm_node}" ;;
        *) echo "npm runs under ${npm_node}; native packaging Node ${NODE_MAJOR} ($(command -v npm))"; exit 1 ;;
    esac
    python_out="$(uv run --no-project python -c 'import sys, sysconfig; print("%s %s gil-disabled=%s" % (sys.executable, ".".join(str(part) for part in sys.version_info[:3]), sysconfig.get_config_var("Py_GIL_DISABLED") or 0))')"
    echo "python (UV_PYTHON=${UV_PYTHON:-unset}) ${python_out}"
    case "${python_out}" in
        *" ${PYTHON_VERSION}."*" gil-disabled=0") ;;
        *) echo "uv selects an unsupported interpreter: ${python_out} (pinned ${PYTHON_VERSION}, with the GIL)"; exit 1 ;;
    esac
    {
        echo "uv=${uv_out}"
        echo "python=${python_out}"
        echo "cargo=${cargo_out}"
        echo "node=$(node --version)"
        echo "npm=$(npm --version)"
        echo "tauri-cli=pinned ${TAURI_CLI_VERSION}"
    } > "${WORK}/tool-versions.txt"
}

stage_tauri_cli() {
    local installed=""
    if [ -x "${TAURI_CLI_DIR}/bin/cargo-tauri" ]; then
        installed="$("${TAURI_CLI_DIR}/bin/cargo-tauri" --version 2>/dev/null || true)"
    fi
    if version_word_is "${installed}" tauri-cli "${TAURI_CLI_VERSION}"; then
        echo "reusing tauri-cli ${TAURI_CLI_VERSION} in ${TAURI_CLI_DIR}"
    else
        cargo install tauri-cli --version "${TAURI_CLI_VERSION}" --locked --root "${TAURI_CLI_DIR}"
    fi
    installed="$("${TAURI_CLI_DIR}/bin/cargo-tauri" --version)"
    version_word_is "${installed}" tauri-cli "${TAURI_CLI_VERSION}" || { echo "unexpected tauri-cli: ${installed}"; exit 1; }
    echo "${installed}"
}

bootstrap_value() {
    sed -n "s/^ *\"$2\": \"\([^\"]*\)\",*$/\1/p" "$1" | sed -n '1p'
}

current_source_commit() {
    if [ -f "${WORK}/source-info.txt" ]; then
        sed -n 's/^commit=//p' "${WORK}/source-info.txt"
    elif [ -n "${SOURCE_SHA}" ]; then
        printf '%s\n' "${SOURCE_SHA}"
    else
        git -C "${ROOT}" rev-parse HEAD 2>/dev/null || printf 'unknown\n'
    fi
}

seed_tool() {
    MOBE_SEED_BUILD_PATH="$PATH" uv run --no-project --python "${PYTHON_VERSION}" python -B packaging/clients/offline_seed/candidate.py "$@"
}

write_bootstrap_manifest() {
    local commit installer_sha
    [ -f "${ROOT}/install.sh" ] && [ ! -L "${ROOT}/install.sh" ] || { echo "missing regular installer ${ROOT}/install.sh"; exit 1; }
    commit="$(current_source_commit)"
    installer_sha="$(file_sha256 "${ROOT}/install.sh")"
    printf '{\n  "sourceCommit": "%s",\n  "track": "%s",\n  "installerSha256": "%s",\n  "target": "aarch64-apple-darwin",\n  "seedSha256": "%s"\n}\n' \
        "${commit}" "$(seed_track "${SEED}")" "${installer_sha}" "$(file_sha256 "${SEED}/SHA256SUMS")" > "${BOOTSTRAP}.tmp"
    mv "${BOOTSTRAP}.tmp" "${BOOTSTRAP}"
}

verify_bootstrap_manifest() {
    local manifest="$1" expected_commit="${2:-}" installer_sha
    [ -f "${manifest}" ] && [ ! -L "${manifest}" ] || { echo "missing regular bootstrap manifest ${manifest}"; return 1; }
    case "$(bootstrap_value "${manifest}" track)" in stable|nightly|internal) ;; *) echo "bootstrap manifest track must be stable, nightly or internal: ${manifest}"; return 1 ;; esac
    installer_sha="$(file_sha256 "${ROOT}/install.sh")"
    [ "$(bootstrap_value "${manifest}" installerSha256)" = "${installer_sha}" ] || { echo "bootstrap manifest installerSha256 does not match install.sh: ${manifest}"; return 1; }
    [ "$(bootstrap_value "${manifest}" target)" = aarch64-apple-darwin ] || return 1
    bootstrap_value "${manifest}" seedSha256 | grep -Eq '^[0-9a-f]{64}$' || return 1
    if [ -n "${expected_commit}" ]; then
        [ "$(bootstrap_value "${manifest}" sourceCommit)" = "${expected_commit}" ] || { echo "bootstrap manifest sourceCommit mismatch: ${manifest}"; return 1; }
    fi
}

stage_licenses() {
    local legal="${ROOT}/packaging/legal/dmg" destination="${ROOT}/clients/native/src-tauri/licenses" staged
    cd "${ROOT}"
    [ -d "${legal}" ] && [ ! -L "${legal}" ] || { echo "missing real legal directory ${legal}"; exit 1; }
    [ -z "$(find "${legal}" -type l -print -quit)" ] || { echo "legal input contains a symlink: ${legal}"; exit 1; }
    [ -z "$(find "${legal}" ! -type d ! -type f -print -quit)" ] || { echo "legal input contains a non-regular entry: ${legal}"; exit 1; }
    [ -n "$(find "${legal}" -type f -print -quit)" ] || { echo "legal input is empty: ${legal}"; exit 1; }
    staged="$(mktemp -d "${WORK}/licenses.XXXXXX")"
    cp -R "${legal}/." "${staged}/"
    diff -r "${legal}" "${staged}"
    rm -rf "${destination}"
    mkdir -p "$(dirname "${destination}")"
    mv "${staged}" "${destination}"
    rm -rf "${ROOT}/clients/native/src-tauri/runtime"
}

stage_stage() {
    stage_licenses
    seed_tool stage "${SEED}" "$(current_source_commit)"
    write_bootstrap_manifest
}

stage_verify_staged() {
    cd "${ROOT}"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
    seed_tool verify "${SEED}" "$(current_source_commit)" "$(bootstrap_value "${BOOTSTRAP}" seedSha256)"
    diff -r packaging/legal/dmg clients/native/src-tauri/licenses
    [ ! -e clients/native/src-tauri/runtime ] || { echo "staged shell contains a runtime"; exit 1; }
    printf '{"verdict":"PASS"}\n' > "${OUT}/verify-staged.json"
}

stage_build_app() {
    local version_config
    version_config="$(uv run --no-project --python "${PYTHON_VERSION}" python "${ROOT}/scripts/build/client_packaging_manifest.py" desktop-version-config macos "${ROOT}/VERSION")" || return
    rm -rf "${BUNDLE}/dmg" "${BUNDLE}/macos"
    cd "${ROOT}/clients/native/src-tauri"
    CI=true cargo tauri build --bundles app,dmg --config ../../../packaging/clients/tauri.macos.bundle.json --config "${version_config}" -- --locked
}

stage_verify_bundle() {
    cd "${ROOT}"
    codesign --verify --deep --strict --verbose=2 "${APP}"
    codesign -dv "${APP}" 2>&1 | grep -E '^(Identifier|Signature)='
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/signing/archives.py --app "${APP}"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
    [ ! -e "${APP}/Contents/Resources/runtime" ] || { echo "built app contains a runtime"; exit 1; }
    seed_tool verify "${APP}/Contents/Resources/offline-seed" "$(current_source_commit)" "$(bootstrap_value "${BOOTSTRAP}" seedSha256)"
    seed_tool mount "${BUNDLE}/dmg" "$(current_source_commit)" "$(bootstrap_value "${BOOTSTRAP}" seedSha256)"
    diff -r packaging/legal/dmg "${APP}/Contents/Resources/licenses"
    printf '{"verdict":"PASS"}\n' > "${OUT}/verify-bundle.json"
}

stage_smoke_sigterm() {
    cd "${ROOT}"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
    short_parent hsm
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/smoke_bundle.py \
        --app "${APP}" \
        --root-parent "${TEMP_PARENT}" --stop sigterm --second-start \
        --evidence "${OUT}/smoke-sigterm.json"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
}

stage_smoke_kill9() {
    cd "${ROOT}"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
    short_parent hsm
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/smoke_bundle.py \
        --app "${APP}" \
        --root-parent "${TEMP_PARENT}" --stop kill9 --app-home \
        --evidence "${OUT}/smoke-kill9.json"
    verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
}

APP_DATA_ENTRIES="WebKit/com.hyprial.mobe
Caches/com.hyprial.mobe
HTTPStorages/com.hyprial.mobe.binarycookies
Logs/com.hyprial.mobe
Application Support/com.hyprial.mobe"

list_app_data() {
    local entry
    while IFS= read -r entry; do
        ls -ld "${HOME}/Library/${entry}" 2>/dev/null || true
    done <<EOF
${APP_DATA_ENTRIES}
EOF
}

write_not_built() {
    local blocker="" id outcome
    for id in ${BUILD_PATH}; do
        outcome="$(status_of "${id}")"
        if [ -z "${blocker}" ] && [ "${outcome}" != success ]; then
            blocker="${id} (${outcome})"
        fi
    done
    {
        echo "no app or dmg was built; the first stage that did not succeed: ${blocker}"
        for id in ${BUILD_PATH}; do
            echo "${id}=$(status_of "${id}")"
        done
    } > "${OUT}/NOT-BUILT.txt"
}

write_build_info() {
    local commit="unknown" dirty="unknown"
    if [ -f "${WORK}/source-info.txt" ]; then
        commit="$(sed -n 's/^commit=//p' "${WORK}/source-info.txt")"
        dirty="$(sed -n 's/^dirty=//p' "${WORK}/source-info.txt")"
    fi
    {
        echo "commit: ${commit}"
        echo "tree dirty: ${dirty}"
        echo "requested source sha: ${SOURCE_SHA:-none}"
        echo "host: $(uname -s)/$(uname -m)"
        echo "tool versions:"
        if [ -f "${WORK}/tool-versions.txt" ]; then
            sed 's/^/  /' "${WORK}/tool-versions.txt"
        else
            echo "  not checked (the toolchain stage did not run)"
        fi
    } > "${OUT}/BUILD-INFO.txt"
}

stage_collect() {
    local dmgs=0 dmg file build
    cd "${ROOT}"
    mkdir -p "${OUT}"
    if [ "${BUILD_ONLY}" -eq 1 ]; then
        collect_build_only
        exit 0
    fi
    if [ "${DEVELOPER_ID}" -eq 1 ] && [ -n "${SIGN_ONLY_DIR}" ]; then
        collect_signed_handoff
        exit 0
    fi
    if [ "${DEVELOPER_ID}" -eq 1 ] || [ -n "${SMOKE_SIGNED_DIR}" ]; then
        collect_signed
        exit 0
    fi
    build="$(status_of build_app)"
    for dmg in "${BUNDLE}"/dmg/*.dmg; do
        if [ -f "${dmg}" ]; then
            cp "${dmg}" "${OUT}/"
            dmgs=$((dmgs + 1))
        fi
    done
    if [ "${build}" = success ] && [ "${dmgs}" -eq 0 ]; then
        echo "build succeeded but no dmg"
        exit 1
    fi
    if [ "$(status_of stage)" = success ]; then
        verify_bootstrap_manifest "${BOOTSTRAP}" "$(current_source_commit)"
        cp "${BOOTSTRAP}" "${OUT}/bootstrap-manifest.json"
    fi
    if [ "${build}" != success ]; then
        write_not_built
    fi
    write_build_info
    printf '%s\n' 'signing: ad hoc (Tauri, signingIdentity "-"); no Developer ID, not notarized' 'distributable: no (an ad-hoc candidate for internal testing)' >> "${OUT}/BUILD-INFO.txt"
    rm -f "${OUT}/SHA256SUMS"
    for file in "${OUT}"/*.dmg "${OUT}/bootstrap-manifest.json"; do
        if [ -f "${file}" ]; then
            (cd "${OUT}" && shasum -a 256 "${file##*/}") >> "${OUT}/SHA256SUMS"
        fi
    done
    if [ -f "${OUT}/SHA256SUMS" ]; then
        cat "${OUT}/SHA256SUMS"
    fi
    ls -l "${OUT}"
}

stage_sign_preflight() {
    cd "${ROOT}"
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/sign_bundle.py --check-only \
        "${IDENTITY_ARG}" --notary-profile "${NOTARY_PROFILE}" --evidence "${OUT}/sign-preflight.json"
}

detach_mounts_under() {
    local real device kind mount
    real="$(cd "$1" 2>/dev/null && pwd -P)" || return 0
    hdiutil info | while IFS="$(printf '\t')" read -r device kind mount; do
        mount="${mount:-${kind}}"
        case "${device}|${mount}" in
            /dev/*"|$1/"*|/dev/*"|${real}/"*)
                echo "detaching ${mount} (${kind})"
                hdiutil detach "${mount}" >/dev/null 2>&1 || hdiutil detach -force "${mount}" || exit 1
                ;;
        esac
    done
}

remove_signed_work() {
    local dir
    for dir in "${SIGNED}" "${SIGNED}.unfinished" "${FINAL}"; do
        detach_mounts_under "${dir}" || { echo "a dmg stays attached under ${dir}; it is left in place"; return 1; }
        rm -rf "${dir}"
    done
}

stage_sign() {
    cd "${ROOT}"
    verify_bootstrap_manifest "${BOOTSTRAP}" "${SOURCE_SHA}"
    remove_signed_work
    short_parent hss
    set -- --app "${APP}" "${IDENTITY_ARG}" --notary-profile "${NOTARY_PROFILE}" \
        --out "${SIGNED}" --evidence "${OUT}/sign-bundle.json" --root-parent "${TEMP_PARENT}"
    if [ -n "${NOTARY_MINUTES}" ]; then
        set -- "$@" --notary-timeout-minutes "${NOTARY_MINUTES}"
    fi
    if [ "${SKIP_PRENOTARIZE_LAUNCH}" -eq 1 ]; then
        set -- "$@" --skip-prenotarize-launch
    fi
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/sign_bundle.py "$@" --mark-unfinished
    verify_bootstrap_manifest "${SIGNED}/bootstrap-manifest.json" "${SOURCE_SHA}"
    test -f "${SIGNED}/UNFINISHED.txt"
}

stage_verify_signed() {
    cd "${ROOT}"
    detach_mounts_under "${FINAL}"
    rm -rf "${FINAL}"
    short_parent hss
    set -- --verify-only
    if [ -n "${IDENTITY_ARG}" ]; then
        set -- "$@" "${IDENTITY_ARG}"
    fi
    set -- "$@" --out "${SIGNED}" --evidence "${OUT}/verify-signed.json" \
        --root-parent "${TEMP_PARENT}" --extract-to "${FINAL}" --mark-unfinished
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/sign_bundle.py "$@"
    verify_bootstrap_manifest "${SIGNED}/bootstrap-manifest.json" "${SOURCE_SHA}"
    matches_verified verifiedSha256 bootstrap-manifest.json "${SIGNED}/bootstrap-manifest.json"
    test -f "${FINAL}/UNFINISHED.txt"
}

BUILD_PATH="source host node toolchain tauri_cli stage verify_staged build_app"
ALL_STAGES="source host node toolchain tauri_cli stage verify_staged build_app verify_bundle smoke_sigterm smoke_kill9 collect"
BUILD_ONLY_STAGES="source host node toolchain tauri_cli stage verify_staged build_app verify_bundle collect"
SIGNED_BUILD_PATH="source host node toolchain sign_preflight tauri_cli stage verify_staged build_app"
SIGNED_STAGES="source host node toolchain sign_preflight tauri_cli stage verify_staged build_app verify_bundle sign verify_signed smoke_sigterm smoke_kill9 collect"
SIGN_ONLY_BUILD_PATH="source host sign_preflight"
SIGN_ONLY_STAGES="source host sign_preflight sign collect"
SMOKE_SIGNED_BUILD_PATH="source host verify_signed"
SMOKE_SIGNED_STAGES="source host verify_signed smoke_sigterm smoke_kill9 collect"

prepare_signed_mode() {
    unset MOBE_SIGN_BUNDLE_TOOL_PATH
    if [ -n "${SIGN_ONLY_DIR}" ]; then
        BUILD_PATH="${SIGN_ONLY_BUILD_PATH}"
        ALL_STAGES="${SIGN_ONLY_STAGES}"
    else
        BUILD_PATH="${SIGNED_BUILD_PATH}"
        ALL_STAGES="${SIGNED_STAGES}"
    fi
    case "${IDENTITY_ARG}" in
        --identity=*) echo "Developer ID signing requested (--developer-id): identity <identity> (given, not printed), notary profile ${NOTARY_PROFILE}" ;;
        *) echo "Developer ID signing requested (--developer-id): the single valid identity is discovered, notary profile ${NOTARY_PROFILE}" ;;
    esac
}

signed_stage() {
    if [ "${DEVELOPER_ID}" -eq 1 ]; then
        if [ "$1" = verify_signed ] && [ -n "${SIGN_ONLY_DIR}" ]; then
            return 0
        fi
        build_stage "$1"
    elif [ "$1" = verify_signed ] && [ -n "${SMOKE_SIGNED_DIR}" ]; then
        build_stage "$1"
    fi
}

build_stage() {
    local id="$1"
    if [ "${STOPPED}" -eq 1 ]; then
        skip_stage "${id}" "NOT RUN: an earlier stage failed" not-run
        return 0
    fi
    run_stage "${id}" "stage_${id}"
}

smoke_stage() {
    local id="$1"
    if [ "${SKIP_SMOKE}" -eq 1 ]; then
        skip_stage "${id}" "SKIPPED: --skip-smoke" skipped
        return 0
    fi
    if [ "${STOPPED}" -eq 1 ]; then
        skip_stage "${id}" "NOT RUN: an earlier stage failed" not-run
        return 0
    fi
    run_stage "${id}" "stage_${id}" independent
}

print_summary() {
    local id outcome
    echo
    echo "==> summary"
    if [ -f "${WORK}/source-info.txt" ]; then
        echo "commit $(sed -n 's/^commit=//p' "${WORK}/source-info.txt"), tree dirty: $(sed -n 's/^dirty=//p' "${WORK}/source-info.txt")"
    fi
    for id in ${ALL_STAGES}; do
        outcome="$(status_of "${id}")"
        case "${outcome}" in
            success) outcome=PASSED ;;
            failure) outcome=FAILED ;;
            skipped) outcome="SKIPPED (not a pass)" ;;
            not-run) outcome="NOT RUN" ;;
        esac
        printf '  %-15s %s\n' "${id}" "${outcome}"
    done
    if [ "${FAILED}" -eq 0 ]; then
        echo "result: every required stage passed"
    else
        echo "result: FAILED"
    fi
}

main() {
    parse_args "$@"
    cd "${ROOT}"
    check_source_sha
    validate_sign_only_dir
    validate_smoke_signed_dir

    if [ -z "${OUT}" ]; then
        OUT="${DEFAULT_OUT}"
        rm -rf "${OUT}"
    else
        OUT="$(absolute "${OUT}")"
        if [ -d "${OUT}" ] && [ -n "$(ls -A "${OUT}")" ]; then
            refuse "--out ${OUT} is not empty; give an empty or new directory"
        fi
    fi
    trap cleanup EXIT
    if [ "${BUILD_ONLY}" -eq 1 ]; then
        ALL_STAGES="${BUILD_ONLY_STAGES}"
    fi
    if [ -n "${SMOKE_SIGNED_DIR}" ]; then
        BUILD_PATH="${SMOKE_SIGNED_BUILD_PATH}"
        ALL_STAGES="${SMOKE_SIGNED_STAGES}"
    fi
    if [ "${DEVELOPER_ID}" -eq 1 ]; then
        prepare_signed_mode
    fi
    if [ -n "${SIGNING_CLEARED}" ]; then
        echo "signing variables cleared from the environment: ${SIGNING_CLEARED}"
    fi
    if [ -z "${SIGN_ONLY_DIR}" ] && [ -z "${SMOKE_SIGNED_DIR}" ]; then
        if [ -z "${TAURI_CLI_DIR}" ]; then
            OWN_TAURI_DIR="$(mktemp -d "${TMPDIR:-/tmp}/tauri-cli.XXXXXX")"
            TAURI_CLI_DIR="${OWN_TAURI_DIR}"
        else
            TAURI_CLI_DIR="$(absolute "${TAURI_CLI_DIR}")"
        fi
    fi
    mkdir -p "${WORK}"
    rm -f "${WORK}/source-info.txt" "${WORK}/tool-versions.txt" "${WORK}/node-bin"

    build_stage source
    if [ "${STOPPED}" -eq 0 ]; then
        mkdir -p "${OUT}"
        if [ "${DEVELOPER_ID}" -eq 1 ] || [ -n "${SMOKE_SIGNED_DIR}" ]; then
            write_not_signed "unknown: the run did not finish (it was killed or is still running)"
        fi
        if [ -n "${SIGN_ONLY_DIR}" ]; then
            prepare_sign_only
        fi
        if [ -n "${SMOKE_SIGNED_DIR}" ]; then
            prepare_smoke_signed
        fi
    fi
    build_stage host
    if [ -z "${SIGN_ONLY_DIR}" ] && [ -z "${SMOKE_SIGNED_DIR}" ]; then
        build_stage node
        if [ -f "${WORK}/node-bin" ]; then
            PATH="$(cat "${WORK}/node-bin"):${PATH}"
            export PATH
        fi
        build_stage toolchain
    fi
    signed_stage sign_preflight
    if [ -z "${SIGN_ONLY_DIR}" ] && [ -z "${SMOKE_SIGNED_DIR}" ]; then
        build_stage tauri_cli
        PATH="${TAURI_CLI_DIR}/bin:${PATH}"
        export PATH
        build_stage stage
        build_stage verify_staged
        build_stage build_app
        build_stage verify_bundle
    fi
    signed_stage sign
    signed_stage verify_signed
    if [ "${DEVELOPER_ID}" -eq 1 ] || [ -n "${SMOKE_SIGNED_DIR}" ]; then
        APP="${FINAL}/app/mobe.app"
    fi
    if [ "${BUILD_ONLY}" -eq 0 ] && [ -z "${SIGN_ONLY_DIR}" ]; then
        smoke_stage smoke_sigterm
        smoke_stage smoke_kill9
    fi

    list_app_data
    echo "==> collect"
    set +e
    ( set -euo pipefail; stage_collect )
    rc=$?
    set -e
    if [ "${rc}" -eq 0 ]; then
        set_status collect success
    else
        set_status collect failure
        FAILED=1
    fi

    print_summary
    if [ -d "${OUT}" ]; then
        print_summary >> "${OUT}/BUILD-INFO.txt"
    fi
    if [ "${FAILED}" -ne 0 ]; then
        exit 1
    fi
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    main "$@"
fi
