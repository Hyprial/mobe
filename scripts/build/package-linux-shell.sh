#!/usr/bin/env bash
# Package the native shell as Linux x86-64 AppImage and deb installers.
#
# Decision record (file header; no inline comments below per repository rule):
# - Owner decision 2026-12-09 (docs/design/five-platform-packaging-workflow-2026-12-09.md, S2):
#   Linux x86-64 produces AppImage and deb in one Tauri build (`--bundles appimage,deb`)
#   embedding the locked `x86_64-unknown-linux-gnu` python-build-standalone (PBS) runtime
#   from `packaging/clients/runtime-lock.json` via `packaging/clients/tauri.bundle.json`.
# - Follows `package-macos-shell.sh`'s stage/verify/manifest/collect structure so local
#   manual packaging and CI packaging run the exact same script:
#   stages: source, host, toolchain, tauri_cli, wheel, stage, verify_staged, build_app,
#   verify_bundle, smoke_sigterm, smoke_kill9, collect.
# - Accepts `--wheel <path>` to reuse the pre-built `manylinux_2_17_x86_64` wheel produced
#   by the `wheels` job in `.github/workflows/package-clients.yml` without rebuilding it.
#   When `--wheel` is omitted, builds a wheel locally via `scripts/build/build-wheel.sh`.
# - Sets `NO_STRIP=true`, `APPIMAGE_EXTRACT_AND_RUN=1`, and a `PATCHELF` wrapper during
#   `cargo tauri build`: `tauri-bundler 2.10.2` (`linuxdeploy.rs`) copies `bundle.resources`
#   (`runtime/`) into `AppDir/usr/lib/mobe/runtime/` before running `linuxdeploy-07333c6`,
#   whose `AppDir::listSharedLibraries()` recursively scans `AppDir/usr/lib/` and queues
#   `patchelf --set-rpath` on every ELF binary under `usr/lib/mobe/runtime/` even when
#   `NO_STRIP=true` skips stripping (`src/core/appdir.cpp:814,846-861`). The `PATCHELF`
#   env hook (`src/core/elf_file.cpp:40-46`) lets our wrapper pass `--print-rpath` and all
#   non-runtime paths (including `mobe-desktop` and GTK/WebKitGTK libs) straight through to
#   system `patchelf`, while skipping mutating `patchelf` calls on `*/usr/lib/mobe/runtime/*`
#   so the self-contained PBS runtime stays byte-identical to `runtime-manifest.json`.
# - `verify_bundle` unpacks both the `.deb` (`dpkg-deb -x`) and the `.AppImage`
#   (`--appimage-extract`) and runs `packaging/clients/verify_runtime.py` on both embedded
#   runtimes, proving the bundler kept every runtime file, mode, and digest intact.
# - `smoke_sigterm` and `smoke_kill9` launch the extracted AppImage under
#   `dbus-run-session -- xvfb-run -a` via `packaging/clients/smoke_linux_bundle.py`
#   (`--skip-smoke` skips both and reports SKIPPED, never as passed).
# - Candidate only: unsigned, no secret reads, no publishing. `collect` always runs so
#   evidence and `NOT-BUILT.txt` survive a failed stage, and removes temporary unpack
#   directories under `dist/shell-linux-work/`.
# - Can be sourced without running for unit tests; `init_paths` recomputes paths from ROOT.

set -euo pipefail

UV_VERSION="0.11.7"
CARGO_VERSION="1.93.1"
TAURI_CLI_VERSION="2.12.2"
PYTHON_VERSION="3.12"
SHORT_TMP="${SHORT_TMP:-/tmp}"

export UV_PYTHON="${PYTHON_VERSION}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

init_paths() {
    DEFAULT_OUT="${ROOT}/dist/shell-linux"
    WORK="${ROOT}/dist/shell-linux-work"
    WHEEL_DIR="${WORK}/wheel"
    BUNDLE="${ROOT}/clients/native/src-tauri/target/release/bundle"
    UNPACK_DEB="${WORK}/verify-deb"
    UNPACK_APPIMAGE="${WORK}/verify-appimage"
}

init_paths
WHEEL_GLOB="*manylinux_2_17_x86_64*.whl"

OUT=""
WHEEL_ARG=""
TAURI_CLI_DIR=""
SKIP_SMOKE=0
SOURCE_SHA=""
OWN_TAURI_DIR=""
STATUS=""
FAILED=0
STOPPED=0
TEMP_PARENT=""

usage() {
    cat <<'EOF'
Usage: scripts/build/package-linux-shell.sh [options]

Package the native shell as Linux x86-64 AppImage and deb installers:
host check, pinned toolchain check, tauri-cli install, wheel reuse or build,
runtime staging and verification, cargo tauri build (appimage,deb), bundle
runtime verification for both formats, xvfb launch smokes, and collection.
Candidate only: unsigned, no publishing, no upload, no secret.

Options:
  --out <dir>            output directory for .AppImage, .deb, checksums and
                         evidence (default: dist/shell-linux under the
                         repository, git-ignored and emptied on each run; any
                         other directory must not exist or must be empty)
  --wheel <file>         reuse a pre-built manylinux_2_17_x86_64 mobe wheel
                         instead of running scripts/build/build-wheel.sh
  --tauri-cli-dir <dir>  install tauri-cli into <dir> and reuse an existing
                         install of exactly the pinned version (default: a
                         fresh temporary directory removed at exit)
  --skip-smoke           skip the two xvfb launch smokes; reported as SKIPPED,
                         never as passed
  --source-sha <40-hex>  refuse unless HEAD is this commit and the tree is clean
  -h, --help             show this help

Exit status:
  0  every required stage passed
  1  a build or verification stage failed (the summary names it)
  2  a usage error or refused input; nothing was built or deleted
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
            --wheel) [ "$#" -ge 2 ] || die_usage "--wheel needs a wheel path"; WHEEL_ARG="$2"; shift 2 ;;
            --tauri-cli-dir) [ "$#" -ge 2 ] || die_usage "--tauri-cli-dir needs a directory"; TAURI_CLI_DIR="$2"; shift 2 ;;
            --source-sha) [ "$#" -ge 2 ] || die_usage "--source-sha needs a commit"; SOURCE_SHA="$2"; shift 2 ;;
            --skip-smoke) SKIP_SMOKE=1; shift ;;
            -h|--help) usage; exit 0 ;;
            *) die_usage "unknown option: $1" ;;
        esac
    done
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

check_wheel_arg() {
    [ -n "${WHEEL_ARG}" ] || return 0
    WHEEL_ARG="$(absolute "${WHEEL_ARG}")"
    [ -f "${WHEEL_ARG}" ] || refuse "--wheel file does not exist: ${WHEEL_ARG}"
    case "${WHEEL_ARG##*/}" in
        mobe-*-manylinux_2_17_x86_64*.whl) ;;
        *) refuse "--wheel must be a manylinux_2_17_x86_64 mobe wheel: ${WHEEL_ARG}" ;;
    esac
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

stage_host() {
    local host
    host="$(uname -s)/$(uname -m)"
    case "${host}" in
        Linux/x86_64) echo "host ${host}" ;;
        *) echo "this script packages Linux x86_64 only, host is ${host}"; exit 1 ;;
    esac
    if [ -r /etc/os-release ]; then
        grep -E '^(NAME|VERSION)=' /etc/os-release || true
    fi
}

version_word_is() {
    case "$1" in
        "$2 $3"|"$2 $3 "*) return 0 ;;
    esac
    return 1
}

stage_toolchain() {
    local tool uv_out cargo_out python_out
    for tool in git uv cargo dpkg-deb patchelf sha256sum file; do
        command -v "${tool}" || { echo "missing ${tool}"; exit 1; }
    done
    if [ "${SKIP_SMOKE}" -eq 0 ]; then
        for tool in xvfb-run dbus-run-session; do
            command -v "${tool}" || { echo "missing ${tool} (needed for xvfb launch smoke)"; exit 1; }
        done
    fi
    uv_out="$(uv --version)"
    version_word_is "${uv_out}" uv "${UV_VERSION}" || { echo "unexpected uv: ${uv_out} (pinned ${UV_VERSION})"; exit 1; }
    cargo_out="$(cargo --version)"
    version_word_is "${cargo_out}" cargo "${CARGO_VERSION}" || { echo "unexpected cargo: ${cargo_out} (pinned ${CARGO_VERSION})"; exit 1; }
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
        echo "tauri-cli=pinned ${TAURI_CLI_VERSION}"
        echo "wheel-source=${WHEEL_ARG:-local-build}"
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

stage_wheel() {
    cd "${ROOT}"
    rm -rf "${WHEEL_DIR}"
    mkdir -p "${WHEEL_DIR}"
    if [ -n "${WHEEL_ARG}" ]; then
        cp "${WHEEL_ARG}" "${WHEEL_DIR}/"
        echo "reusing pre-built wheel ${WHEEL_ARG##*/}"
    else
        bash scripts/build/build-wheel.sh "${WHEEL_DIR}"
    fi
    test "$(find "${WHEEL_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" | wc -l | tr -d ' ')" -eq 1
}

stage_stage() {
    local wheel cache_root
    cd "${ROOT}"
    wheel="$(find "${WHEEL_DIR}" -maxdepth 1 -name "${WHEEL_GLOB}" -print -quit)"
    cache_root="${CI_CACHE_ROOT:-${WORK}}"
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/stage_runtime.py \
        --target x86_64-unknown-linux-gnu --wheel "${wheel}" \
        --cache-dir "${cache_root}/pbs-cache"
}

stage_verify_staged() {
    cd "${ROOT}"
    short_parent hsv
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/verify_runtime.py \
        --runtime clients/native/src-tauri/runtime --root-parent "${TEMP_PARENT}" \
        --evidence "${OUT}/verify-staged.json"
}

write_patchelf_wrapper() {
    local real_patchelf="$1" wrapper="$2"
    printf '%s\nset -euo pipefail\nreal_patchelf=%q\n' '#!/usr/bin/env bash' "${real_patchelf}" > "${wrapper}"
    cat >> "${wrapper}" <<'EOF'
modifying=0
for arg in "$@"; do
    case "${arg}" in
        --set-rpath|--force-rpath|--remove-rpath|--shrink-rpath|--add-rpath|--set-interpreter|--replace-needed|--add-needed|--remove-needed)
            modifying=1
            ;;
    esac
done
if [ "${modifying}" -eq 1 ] && [ "$#" -gt 0 ]; then
    target="${!#}"
    case "${target}" in
        */usr/lib/mobe/runtime/*)
            exit 0
            ;;
    esac
fi
exec "${real_patchelf}" "$@"
EOF
    chmod 0755 "${wrapper}"
}

stage_build_app() {
    local real_patchelf patchelf_wrapper version_config
    version_config="$(uv run --no-project --python "${PYTHON_VERSION}" python "${ROOT}/scripts/build/client_packaging_manifest.py" desktop-version-config linux "${ROOT}/VERSION")" || return
    real_patchelf="$(command -v patchelf)"
    patchelf_wrapper="${WORK}/patchelf-skip-runtime.sh"
    write_patchelf_wrapper "${real_patchelf}" "${patchelf_wrapper}"
    rm -rf "${BUNDLE}/appimage" "${BUNDLE}/deb"
    cd "${ROOT}/clients/native/src-tauri"
    CI=true NO_STRIP=true APPIMAGE_EXTRACT_AND_RUN=1 PATCHELF="${patchelf_wrapper}" \
        cargo tauri build --bundles appimage,deb --config ../../../packaging/clients/tauri.bundle.json \
        --config "${version_config}" -- --locked
}

find_single_file() {
    local dir="$1" pattern="$2" count
    count="$(find "${dir}" -maxdepth 1 -type f -name "${pattern}" | wc -l | tr -d ' ')"
    if [ "${count}" -ne 1 ]; then
        echo "expected 1 file matching ${pattern} in ${dir}, found ${count}" >&2
        return 1
    fi
    find "${dir}" -maxdepth 1 -type f -name "${pattern}" -print -quit
}

locate_runtime_dir() {
    local root_dir="$1" manifest
    manifest="$(find "${root_dir}" -name runtime-manifest.json -print -quit)"
    if [ -z "${manifest}" ]; then
        echo "missing runtime-manifest.json under ${root_dir}" >&2
        return 1
    fi
    dirname "${manifest}"
}

stage_verify_bundle() {
    local deb appimage deb_runtime appimage_runtime appimage_copy
    cd "${ROOT}"
    deb="$(find_single_file "${BUNDLE}/deb" '*.deb')"
    appimage="$(find_single_file "${BUNDLE}/appimage" '*.AppImage')"

    rm -rf "${UNPACK_DEB}" "${UNPACK_APPIMAGE}" "${WORK}/patchelf-skip-runtime.sh"
    mkdir -p "${UNPACK_DEB}" "${UNPACK_APPIMAGE}"

    dpkg-deb -I "${deb}" > "${OUT}/deb-info.txt"
    dpkg-deb -x "${deb}" "${UNPACK_DEB}"
    test -x "${UNPACK_DEB}/usr/bin/mobe-desktop"
    file "${UNPACK_DEB}/usr/bin/mobe-desktop"
    deb_runtime="$(locate_runtime_dir "${UNPACK_DEB}")"
    short_parent hsv
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/verify_runtime.py \
        --runtime "${deb_runtime}" --root-parent "${TEMP_PARENT}" \
        --evidence "${OUT}/verify-deb-runtime.json"

    appimage_copy="${UNPACK_APPIMAGE}/${appimage##*/}"
    cp "${appimage}" "${appimage_copy}"
    chmod +x "${appimage_copy}"
    (
        cd "${UNPACK_APPIMAGE}"
        APPIMAGE_EXTRACT_AND_RUN=1 "${appimage_copy}" --appimage-extract >/dev/null
    )
    test -x "${UNPACK_APPIMAGE}/squashfs-root/usr/bin/mobe-desktop"
    file "${UNPACK_APPIMAGE}/squashfs-root/usr/bin/mobe-desktop"
    appimage_runtime="$(locate_runtime_dir "${UNPACK_APPIMAGE}/squashfs-root")"
    uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/verify_runtime.py \
        --runtime "${appimage_runtime}" --root-parent "${TEMP_PARENT}" \
        --evidence "${OUT}/verify-appimage-runtime.json"
}

stage_smoke_sigterm() {
    cd "${ROOT}"
    short_parent hsm
    dbus-run-session -- xvfb-run -a -s "-screen 0 1280x800x24" \
        uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/smoke_linux_bundle.py \
        --appdir "${UNPACK_APPIMAGE}/squashfs-root" \
        --root-parent "${TEMP_PARENT}" --stop sigterm --second-start \
        --evidence "${OUT}/smoke-sigterm.json"
}

stage_smoke_kill9() {
    cd "${ROOT}"
    short_parent hsm
    dbus-run-session -- xvfb-run -a -s "-screen 0 1280x800x24" \
        uv run --no-project --python "${PYTHON_VERSION}" python packaging/clients/smoke_linux_bundle.py \
        --appdir "${UNPACK_APPIMAGE}/squashfs-root" \
        --root-parent "${TEMP_PARENT}" --stop kill9 --app-home \
        --evidence "${OUT}/smoke-kill9.json"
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
        echo "no Linux AppImage/deb was built; the first stage that did not succeed: ${blocker}"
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
    local appimages=0 debs=0 item file build
    cd "${ROOT}"
    mkdir -p "${OUT}"
    build="$(status_of build_app)"
    for item in "${BUNDLE}"/appimage/*.AppImage; do
        if [ -f "${item}" ]; then
            cp "${item}" "${OUT}/"
            appimages=$((appimages + 1))
        fi
    done
    for item in "${BUNDLE}"/deb/*.deb; do
        if [ -f "${item}" ]; then
            cp "${item}" "${OUT}/"
            debs=$((debs + 1))
        fi
    done
    if [ "${build}" = success ] && { [ "${appimages}" -ne 1 ] || [ "${debs}" -ne 1 ]; }; then
        echo "build succeeded but expected 1 AppImage and 1 deb (found ${appimages} AppImage, ${debs} deb)"
        exit 1
    fi
    if [ "$(status_of stage)" = success ] && [ -f clients/native/src-tauri/runtime/runtime-manifest.json ]; then
        cp clients/native/src-tauri/runtime/runtime-manifest.json "${OUT}/"
    fi
    if [ "${build}" != success ]; then
        write_not_built
    fi
    write_build_info
    printf '%s\n' 'signing: none (Linux x86-64 candidate build; unsigned)' 'distributable: no (a candidate for internal testing)' >> "${OUT}/BUILD-INFO.txt"
    rm -f "${OUT}/SHA256SUMS"
    for file in "${OUT}"/*.AppImage "${OUT}"/*.deb "${OUT}/runtime-manifest.json"; do
        if [ -f "${file}" ]; then
            (cd "${OUT}" && sha256sum "${file##*/}") >> "${OUT}/SHA256SUMS"
        fi
    done
    if [ -f "${OUT}/SHA256SUMS" ]; then
        cat "${OUT}/SHA256SUMS"
    fi
    rm -rf "${UNPACK_DEB}" "${UNPACK_APPIMAGE}" "${WORK}/patchelf-skip-runtime.sh"
    ls -l "${OUT}"
}

BUILD_PATH="source host toolchain tauri_cli wheel stage verify_staged build_app"
ALL_STAGES="source host toolchain tauri_cli wheel stage verify_staged build_app verify_bundle smoke_sigterm smoke_kill9 collect"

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
    check_wheel_arg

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
    if [ -z "${TAURI_CLI_DIR}" ]; then
        OWN_TAURI_DIR="$(mktemp -d "${TMPDIR:-/tmp}/tauri-cli.XXXXXX")"
        TAURI_CLI_DIR="${OWN_TAURI_DIR}"
    else
        TAURI_CLI_DIR="$(absolute "${TAURI_CLI_DIR}")"
    fi
    mkdir -p "${WORK}"
    rm -f "${WORK}/source-info.txt" "${WORK}/tool-versions.txt"

    build_stage source
    if [ "${STOPPED}" -eq 0 ]; then
        mkdir -p "${OUT}"
    fi
    build_stage host
    build_stage toolchain
    build_stage tauri_cli
    PATH="${TAURI_CLI_DIR}/bin:${PATH}"
    export PATH
    build_stage wheel
    build_stage stage
    build_stage verify_staged
    build_stage build_app
    build_stage verify_bundle
    smoke_stage smoke_sigterm
    smoke_stage smoke_kill9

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
