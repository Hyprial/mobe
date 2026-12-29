#!/bin/sh
# Public wheel installer and macOS arm64 offline local-seed installer.
# MOBE_DL_BASE is reserved for isolated online tests and refused in --local-seed mode.
# Native wheels pin CPython 3.12 (`--python 3.12`).  A `cpython>=3.12` request
# can resolve to a free-threaded 3.14t build, which rejects abi3 wheels; 3.12
# has no free-threaded variant, so the module always gets a GIL interpreter.
# In `--local-seed ABS_PATH` mode (macOS arm64 only), the script independently
# verifies the outer `.app` bundle via `/usr/bin/codesign --verify --deep --strict`,
# validates the entire regular-file tree and `SHA256SUMS` via macOS system
# utilities before executing any seed tool, materializes wheels into private
# scratch via `-I -B -S inventory.py materialize`, persists CPython 3.12 under
# `<uv python dir>/mobe-runtime/<py_ver>-<seed_digest>/` (never occupying uv's
# canonical `cpython-...` slot and byte-verifying before reuse) and `uv` under
# `${UV_INSTALL_DIR:-$HOME/.local/bin}` outside the app bundle without
# overwriting existing tools, installs offline with stock uv
# (`--offline --no-index --no-config --no-build --no-python-downloads`), and
# shares wheel selection, version/interpreter verification and atomic schema-1
# receipt publication with the online path. The receipt's track is the one the
# verified seed manifest names, never MOBE_TRACK: an internal or nightly app
# opened on a machine without the CLI stays on its own track (#1598).
# The packaged Python has our Team ID and the hardened runtime, so macOS lets it
# load only libraries that we signed: not the Claude SDK and not the dependencies
# of a later update. The installed copy is therefore signed again on this Mac,
# ad hoc and without the hardened runtime, like the Python of an online install.
# The digest of that file replaces the sealed one for bin/python3.12, so the byte
# check still covers every file. Another macOS version may write other signature
# bytes: a copy that does not match gets the file signed now, and every other
# file must still match. The app bundle is never changed.
# Reject JSON-special/control characters in the root rather than interpolating
# an unsafe path into the receipt's fixed JSON template.
# Do not use curl --fail when fetching online SHA256SUMS so HTTP 404 is kept.
# Only safe basenames and full platform suffixes are accepted from SHA256SUMS.
# Preserve the website installer's schema:1 envelope and copy to the destination
# filesystem before atomic rename.
# Post-install version verification queries the installed tool interpreter
# directly via importlib.metadata (`-I -B`) instead of `uv tool list`, so
# leftover `.mobe-upgrade-*` folders in UV_TOOL_DIR (#2413) do not abort
# receipt creation in either online or --local-seed mode.
# `uv tool install --force` removes the tool in use before it downloads the new
# packages, so a broken download would leave no mobe (#2863). The online path
# first installs into a private folder, which fills uv's cache, and then replaces
# the tool from that cache with `--offline`. The folder is inside the cache: uv
# can link the files there, while TMPDIR may be another or an in-memory disk.
# Without a cache, by environment or uv.toml, `uv cache dir` names a new folder
# each time; the tool is then installed directly. When the offline step fails, the
# tool may already be removed, so it is installed once more with the network.
set -eu
fail() { printf 'mobe install: %s\n' "$*" >&2; exit 1; }

local_seed=''
if [ "$#" -gt 0 ]; then
    if [ "$#" -eq 2 ] && [ "$1" = "--local-seed" ] && [ -n "$2" ]; then
        local_seed=$2
    else
        fail 'Usage: install.sh [--local-seed ABS_PATH]'
    fi
fi

track=${MOBE_TRACK-stable}
case "$track" in stable|nightly|internal) ;; *) fail "Invalid MOBE_TRACK: $track (use stable, nightly or internal)" ;; esac

validate_safe_abs_path() {
    printf '%s\n' "$1" | LC_ALL=C /usr/bin/awk '
        BEGIN { ok = 0 }
        NR == 1 {
            p = $0
            if (p ~ /^\// && p !~ /[\001-\037\177\\]/ && p !~ /\/\// && p !~ /\/$/ && p !~ /\/\.\.?(\/|$)/) ok = 1
        }
        END { exit (NR == 1 && ok ? 0 : 1) }
    '
}

validate_user_dir() {
    printf '%s\n' "$1" | LC_ALL=C /usr/bin/awk '
        BEGIN { ok = 0 }
        NR == 1 {
            p = $0
            if (p ~ /^\// && p !~ /[\001-\037\177\\]/ && p !~ /\/\.\.?(\/|$)/) ok = 1
        }
        END { exit (NR == 1 && ok ? 0 : 1) }
    '
}

check_lf_terminated() {
    last_hex=$(LC_ALL=C /usr/bin/tail -c 1 "$1" | /usr/bin/od -An -tx1 | /usr/bin/tr -d ' \n')
    [ "$last_hex" = "0a" ]
}

verify_persisted_python() {
    candidate=$1
    [ -d "$candidate" ] && [ ! -L "$candidate" ] || return 1
    [ -f "$candidate/bin/python3.12" ] && [ ! -L "$candidate/bin/python3.12" ] && [ -x "$candidate/bin/python3.12" ] || return 1
    bad_py=$(/usr/bin/find -P "$candidate" ! -type f ! -type d -print)
    [ -z "$bad_py" ] || return 1
    (cd "$candidate" && /usr/bin/find -P . -type f -print) | /usr/bin/sed 's|^\./||' | LC_ALL=C /usr/bin/sort > "$tmp/py-found.sorted"
    /usr/bin/cmp -s "$tmp/py-expected.sorted" "$tmp/py-found.sorted" || return 1
    py_found_count=$(/usr/bin/find -P "$candidate" -type f -exec /bin/sh -c 'printf "%d\n" "$#"' _ {} + | /usr/bin/awk '{ sum += $1 } END { print sum + 0 }')
    [ "$py_found_count" = "$py_expected_count" ] || return 1
    (cd "$candidate" && /usr/bin/shasum -a 256 -c "$tmp/py-expected.SHA256SUMS" >/dev/null 2>&1) || return 1
}

repair_persisted_python() {
    candidate=$1
    [ -d "$candidate" ] && [ ! -L "$candidate" ] || return 1
    [ -f "$candidate/bin/python3.12" ] && [ ! -L "$candidate/bin/python3.12" ] && [ -x "$candidate/bin/python3.12" ] || return 1
    bad_py=$(/usr/bin/find -P "$candidate" ! -type f ! -type d -print)
    [ -z "$bad_py" ] || return 1
    /usr/bin/find -P "$candidate" -type f -path '*/__pycache__/*.pyc' -delete || return 1
    /usr/bin/find -P "$candidate" -depth -type d -name '__pycache__' -exec /bin/rmdir {} \; 2>/dev/null || true
    py_file=$(/usr/bin/mktemp "$runtime_root/.python.XXXXXXXX") || return 1
    /bin/cp "$tmp/python3.12" "$py_file" || return 1
    /bin/chmod 0755 "$py_file" || return 1
    /bin/mv -f "$py_file" "$candidate/bin/python3.12" || return 1
    py_file=''
    verify_persisted_python "$candidate"
}

run_seed_uv() {
    set -- \
        HOME="$HOME" \
        TMPDIR="$tmp" \
        PATH=/usr/bin:/bin \
        UV_NO_CONFIG=1 \
        UV_OFFLINE=1 \
        UV_NO_INDEX=1 \
        UV_PYTHON_DOWNLOADS=never \
        UV_CACHE_DIR="$tmp/uv-cache" \
        UV_NO_PROGRESS=1 \
        "$@"
    if [ -n "${XDG_DATA_HOME:-}" ]; then set -- "XDG_DATA_HOME=$XDG_DATA_HOME" "$@"; fi
    if [ -n "${XDG_CONFIG_HOME:-}" ]; then set -- "XDG_CONFIG_HOME=$XDG_CONFIG_HOME" "$@"; fi
    if [ -n "${XDG_BIN_HOME:-}" ]; then set -- "XDG_BIN_HOME=$XDG_BIN_HOME" "$@"; fi
    if [ -n "${UV_TOOL_DIR:-}" ]; then set -- "UV_TOOL_DIR=$UV_TOOL_DIR" "$@"; fi
    if [ -n "${UV_TOOL_BIN_DIR:-}" ]; then set -- "UV_TOOL_BIN_DIR=$UV_TOOL_BIN_DIR" "$@"; fi
    if [ -n "${UV_PYTHON_INSTALL_DIR:-}" ]; then set -- "UV_PYTHON_INSTALL_DIR=$UV_PYTHON_INSTALL_DIR" "$@"; fi
    /usr/bin/env -i "$@"
}

install_wheel() {
    case "$wheel" in
        *-cp312-abi3-*) set -- --python 3.12 "$@" ;;
    esac
    uv tool install --force "$@" "$wheel_path"
}

if [ -n "$local_seed" ]; then
    [ -z "${MOBE_DL_BASE:-}" ] || fail 'MOBE_DL_BASE is not allowed with --local-seed'
    [ -n "${HOME:-}" ] && validate_user_dir "$HOME" || fail 'HOME must be a clean absolute path for --local-seed'
    for optional_dir in "${XDG_CONFIG_HOME:-}" "${XDG_DATA_HOME:-}" "${XDG_BIN_HOME:-}" \
        "${UV_TOOL_DIR:-}" "${UV_TOOL_BIN_DIR:-}" "${UV_PYTHON_INSTALL_DIR:-}" "${UV_INSTALL_DIR:-}"; do
        if [ -n "$optional_dir" ]; then
            validate_user_dir "$optional_dir" || fail "Invalid directory path in environment: $optional_dir"
        fi
    done
    PATH=/usr/bin:/bin
    export PATH
    [ -x /usr/bin/codesign ] || fail '/usr/bin/codesign is required for --local-seed'
    [ -x /usr/bin/shasum ] || fail '/usr/bin/shasum is required for --local-seed'
    hash_tool=shasum
else
    base=${MOBE_DL_BASE-https://dl.hyprial.com}
    command -v curl >/dev/null 2>&1 || fail 'curl is required.'
    if command -v sha256sum >/dev/null 2>&1; then
        hash_tool=sha256sum
    elif command -v shasum >/dev/null 2>&1; then
        hash_tool=shasum
    else
        fail 'sha256sum or shasum is required.'
    fi
fi

system=$(uname -s)
arch=$(uname -m)
case "$system:$arch" in
    Darwin:arm64|Darwin:x86_64) platform="macosx_[0-9]+_[0-9]+_${arch}" ;;
    Linux:x86_64|Linux:aarch64) platform="manylinux_[0-9]+_[0-9]+_${arch}([.]manylinux[0-9]+_${arch})?" ;;
    *) fail "Unsupported platform: $system/$arch" ;;
esac
if [ -n "$local_seed" ]; then
    [ "$system:$arch" = "Darwin:arm64" ] || fail "Offline local seed is supported only on macOS arm64 (got $system/$arch)"
fi

umask 077
tmp=$(mktemp -d "${TMPDIR:-/tmp}/mobe-install.XXXXXXXX")
py_stage=''
py_file=''
uv_stage=''
fetch_stage=''
cleanup() {
    rm -rf "$tmp"
    if [ -n "$fetch_stage" ]; then rm -rf "$fetch_stage"; fi
    if [ -n "$py_stage" ]; then rm -rf "$py_stage"; fi
    if [ -n "$py_file" ]; then rm -f "$py_file"; fi
    if [ -n "$uv_stage" ]; then rm -f "$uv_stage"; fi
}
trap cleanup 0
trap 'exit 1' HUP INT TERM

if [ -n "$local_seed" ]; then
    validate_safe_abs_path "$local_seed" || fail 'Offline seed path must be a clean absolute path'
    [ -d "$local_seed" ] && [ ! -L "$local_seed" ] || fail 'Offline seed directory is missing or invalid'
    [ "$(/usr/bin/basename "$local_seed")" = "offline-seed" ] || fail 'Offline seed must be named offline-seed'
    res_dir=$(/usr/bin/dirname "$local_seed")
    [ -d "$res_dir" ] && [ ! -L "$res_dir" ] && [ "$(/usr/bin/basename "$res_dir")" = "Resources" ] || fail 'Offline seed must reside under Contents/Resources/offline-seed'
    contents_dir=$(/usr/bin/dirname "$res_dir")
    [ -d "$contents_dir" ] && [ ! -L "$contents_dir" ] && [ "$(/usr/bin/basename "$contents_dir")" = "Contents" ] || fail 'Offline seed must reside under Contents/Resources/offline-seed'
    app_bundle=$(/usr/bin/dirname "$contents_dir")
    app_name=$(/usr/bin/basename "$app_bundle")
    [ -d "$app_bundle" ] && [ ! -L "$app_bundle" ] || fail 'Offline seed outer app bundle is missing or invalid'
    case "$app_name" in ?*.app) ;; *) fail 'Offline seed must reside inside a macOS .app bundle' ;; esac
    app_real=$(cd -P "$app_bundle" && /bin/pwd -P)
    seed_real=$(cd -P "$local_seed" && /bin/pwd -P)
    [ "$seed_real" = "$app_real/Contents/Resources/offline-seed" ] || fail 'Offline seed path escaped its app bundle'
    seed=$seed_real

    /usr/bin/codesign --verify --deep --strict "$app_real" >/dev/null 2>&1 || fail 'App bundle code signature verification failed'

    for req_file in SHA256SUMS manifest.json inputs.json wheels.py inventory.py uv python/bin/python3.12; do
        [ -f "$seed/$req_file" ] && [ ! -L "$seed/$req_file" ] || fail "Missing required offline seed file: $req_file"
    done
    [ -x "$seed/uv" ] || fail 'Offline seed uv is not executable'
    [ -x "$seed/python/bin/python3.12" ] || fail 'Offline seed Python is not executable'
    for req_dir in python wheels; do
        [ -d "$seed/$req_dir" ] && [ ! -L "$seed/$req_dir" ] || fail "Missing required offline seed directory: $req_dir"
    done

    bad_entries=$(/usr/bin/find -P "$seed" ! -type f ! -type d -print)
    [ -z "$bad_entries" ] || fail 'Offline seed contains unsupported file types or symlinks'

    /bin/cp "$seed/SHA256SUMS" "$tmp/seed.SHA256SUMS" || fail 'Cannot read offline seed SHA256SUMS'
    [ -s "$tmp/seed.SHA256SUMS" ] || fail 'Offline seed SHA256SUMS is empty'
    check_lf_terminated "$tmp/seed.SHA256SUMS" || fail 'Offline seed SHA256SUMS must end with LF'

    LC_ALL=C /usr/bin/awk '
        {
            if ($0 ~ /\r/ || $0 ~ /[\001-\037\177\\]/) exit 1
            if (length($0) < 67 || substr($0, 65, 2) != "  ") exit 1
            h = substr($0, 1, 64)
            if (h ~ /[^0-9a-f]/) exit 1
            rel = substr($0, 67)
            if (rel == "" || rel == "SHA256SUMS" || rel ~ /^\// || rel ~ /\/$/ || rel ~ /\/\// || rel ~ /(^|\/)\.\.?(\/|$)/) exit 1
            if (seen[rel]++) exit 1
            print rel
        }
        END { if (NR == 0) exit 1 }
    ' "$tmp/seed.SHA256SUMS" > "$tmp/seed-listed.raw" || fail 'Offline seed SHA256SUMS has invalid format or duplicate entries'

    (cd "$seed" && /usr/bin/find -P . -type f ! -path './SHA256SUMS' -print) | /usr/bin/sed 's|^\./||' | LC_ALL=C /usr/bin/sort > "$tmp/seed-found.sorted"
    LC_ALL=C /usr/bin/sort "$tmp/seed-listed.raw" > "$tmp/seed-listed.sorted"
    /usr/bin/cmp -s "$tmp/seed-listed.sorted" "$tmp/seed-found.sorted" || fail 'Offline seed file set does not match SHA256SUMS'
    found_count=$(/usr/bin/find -P "$seed" -type f ! -path "$seed/SHA256SUMS" -exec /bin/sh -c 'printf "%d\n" "$#"' _ {} + | /usr/bin/awk '{ sum += $1 } END { print sum + 0 }')
    listed_count=$(/usr/bin/wc -l < "$tmp/seed-listed.raw" | /usr/bin/tr -d ' ')
    [ "$found_count" = "$listed_count" ] || fail 'Offline seed file count does not match SHA256SUMS'

    (cd "$seed" && /usr/bin/shasum -a 256 -c "$tmp/seed.SHA256SUMS" >/dev/null 2>&1) || fail 'Offline seed SHA256SUMS verification failed'

    /usr/bin/env -i \
        HOME="$HOME" \
        TMPDIR="$tmp" \
        PATH=/usr/bin:/bin \
        LC_ALL=C \
        "$seed/python/bin/python3.12" -I -B -S "$seed/inventory.py" materialize "$seed" "$tmp/wheels" > "$tmp/materialize.out" \
        || fail 'Offline seed materialization failed'
    [ ! -s "$tmp/materialize.out" ] || fail 'Offline seed materializer emitted unexpected stdout'
    track=$(/usr/bin/env -i \
        HOME="$HOME" \
        TMPDIR="$tmp" \
        PATH=/usr/bin:/bin \
        LC_ALL=C \
        "$seed/python/bin/python3.12" -I -B -S "$seed/inventory.py" track "$seed") \
        || fail 'Offline seed track could not be read'
    case "$track" in stable|nightly|internal) ;; *) fail 'Offline seed names an invalid track' ;; esac

    [ -d "$tmp/wheels" ] && [ ! -L "$tmp/wheels" ] || fail 'Materialized wheels directory is missing'
    [ -f "$tmp/wheels/SHA256SUMS" ] && [ ! -L "$tmp/wheels/SHA256SUMS" ] && [ -s "$tmp/wheels/SHA256SUMS" ] || fail 'Materialized wheels SHA256SUMS is missing'
    bad_wheels=$(/usr/bin/find -P "$tmp/wheels" -mindepth 1 ! -type f -print)
    [ -z "$bad_wheels" ] || fail 'Materialized wheels directory contains non-regular entries'
    deep_wheels=$(/usr/bin/find -P "$tmp/wheels" -mindepth 2 -print)
    [ -z "$deep_wheels" ] || fail 'Materialized wheels directory contains nested entries'
    check_lf_terminated "$tmp/wheels/SHA256SUMS" || fail 'Materialized wheels SHA256SUMS must end with LF'

    LC_ALL=C /usr/bin/awk '
        {
            if ($0 ~ /\r/ || $0 ~ /[\001-\037\177\\]/) exit 1
            if (length($0) < 67 || substr($0, 65, 2) != "  ") exit 1
            h = substr($0, 1, 64)
            if (h ~ /[^0-9a-f]/) exit 1
            name = substr($0, 67)
            if (name !~ /^[A-Za-z0-9][A-Za-z0-9.!+_-]*\.whl$/) exit 1
            if (seen[name]++) exit 1
            print name
        }
        END { if (NR == 0) exit 1 }
    ' "$tmp/wheels/SHA256SUMS" > "$tmp/wheels-listed.raw" || fail 'Materialized wheels SHA256SUMS has invalid format'

    (cd "$tmp/wheels" && /usr/bin/find -P . -maxdepth 1 -type f ! -path './SHA256SUMS' -print) | /usr/bin/sed 's|^\./||' | LC_ALL=C /usr/bin/sort > "$tmp/wheels-found.sorted"
    LC_ALL=C /usr/bin/sort "$tmp/wheels-listed.raw" > "$tmp/wheels-listed.sorted"
    /usr/bin/cmp -s "$tmp/wheels-listed.sorted" "$tmp/wheels-found.sorted" || fail 'Materialized wheel set does not match SHA256SUMS'
    wheels_found_count=$(/usr/bin/find -P "$tmp/wheels" -maxdepth 1 -type f ! -path "$tmp/wheels/SHA256SUMS" -exec /bin/sh -c 'printf "%d\n" "$#"' _ {} + | /usr/bin/awk '{ sum += $1 } END { print sum + 0 }')
    wheels_listed_count=$(/usr/bin/wc -l < "$tmp/wheels-listed.raw" | /usr/bin/tr -d ' ')
    [ "$wheels_found_count" = "$wheels_listed_count" ] || fail 'Materialized wheel count does not match SHA256SUMS'

    (cd "$tmp/wheels" && /usr/bin/shasum -a 256 -c "$tmp/wheels/SHA256SUMS" >/dev/null 2>&1) || fail 'Materialized wheels SHA256SUMS verification failed'
    /bin/cp "$tmp/wheels/SHA256SUMS" "$tmp/SHA256SUMS" || fail 'Cannot copy materialized SHA256SUMS'
else
    if ! command -v uv >/dev/null 2>&1; then
        uv_dir=${UV_INSTALL_DIR:-$HOME/.local/bin}
        printf 'Installing uv from https://astral.sh/uv/install.sh into %s (no shell profile changes)\n' "$uv_dir"
        if ! curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
            --connect-timeout 10 --max-time 120 --retry 2 --output "$tmp/uv-install.sh" https://astral.sh/uv/install.sh; then
            fail 'uv bootstrap download failed; see https://docs.astral.sh/uv/'
        fi
        UV_UNMANAGED_INSTALL="$uv_dir" sh "$tmp/uv-install.sh" || fail 'uv bootstrap failed'
        PATH="$uv_dir:$PATH"
        export PATH
        command -v uv >/dev/null 2>&1 || fail 'uv bootstrap finished but uv is unavailable; see https://docs.astral.sh/uv/'
    fi
    url="${base%/}/wheel/$track"
    if ! status=$(curl --disable --silent --show-error --location --connect-timeout 10 \
        --max-time 120 --retry 2 --output "$tmp/SHA256SUMS" --write-out '%{http_code}' "$url/SHA256SUMS"); then
        fail "SHA256SUMS download failed for track $track"
    fi
    case "$status" in
        200) ;;
        404) fail "SHA256SUMS missing for track $track (HTTP 404); ask infra-ops to mirror this track." ;;
        *) fail "SHA256SUMS download failed for track $track (HTTP $status)" ;;
    esac
fi

awk -v platform="$platform" '
    { sub(/\r$/, "") }
    NF == 2 && length($1) == 64 && $1 !~ /[^0-9a-fA-F]/ {
        name = $2; sub(/^\*/, "", name)
        if (name ~ ("^mobe-[0-9][A-Za-z0-9.!+_]*-(py3-none|cp312-abi3)-" platform "\\.whl$"))
            print tolower($1), name
    }
' "$tmp/SHA256SUMS" > "$tmp/matches"
count=$(wc -l < "$tmp/matches" | tr -d ' ')
[ "$count" = 1 ] || fail "Expected exactly one wheel for $system/$arch in track $track; found $count"
read -r expected wheel < "$tmp/matches"

if [ -n "$local_seed" ]; then
    wheel_path="$tmp/wheels/$wheel"
    [ -f "$wheel_path" ] && [ ! -L "$wheel_path" ] || fail "Materialized wheel missing: $wheel"
else
    encoded_wheel=$(printf '%s' "$wheel" | sed 's/+/%2B/g')
    wheel_path="$tmp/$wheel"
    if ! curl --disable --fail --silent --show-error --location --connect-timeout 10 \
        --max-time 300 --retry 2 --output "$wheel_path" "$url/$encoded_wheel"; then
        fail "Wheel download failed: $wheel"
    fi
fi

if [ "$hash_tool" = sha256sum ]; then
    digest=$(sha256sum "$wheel_path")
else
    digest=$(shasum -a 256 "$wheel_path")
fi
actual=${digest%% *}
[ "$actual" = "$expected" ] || fail "SHA-256 mismatch: $wheel (nothing installed)"

if [ -n "$local_seed" ]; then
    py_ver=$(/usr/bin/env -i HOME="$HOME" TMPDIR="$tmp" PATH=/usr/bin:/bin LC_ALL=C \
        "$seed/python/bin/python3.12" -I -B -S -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])') \
        || fail 'Offline seed Python failed version check'
    case "$py_ver" in
        3.12.[0-9]|3.12.[0-9][0-9]|3.12.[0-9][0-9][0-9]) ;;
        *) fail "Offline seed Python must be 3.12.x (got $py_ver)" ;;
    esac

    seed_digest_line=$(/usr/bin/shasum -a 256 "$tmp/seed.SHA256SUMS") || fail 'Cannot hash offline seed SHA256SUMS'
    seed_digest=${seed_digest_line%% *}
    LC_ALL=C /usr/bin/awk '
        substr($0, 67, 7) == "python/" {
            print substr($0, 1, 64) "  " substr($0, 74)
        }
    ' "$tmp/seed.SHA256SUMS" > "$tmp/py-expected.SHA256SUMS"
    [ -s "$tmp/py-expected.SHA256SUMS" ] || fail 'Offline seed SHA256SUMS has no python/ entries'
    /bin/cp "$seed/python/bin/python3.12" "$tmp/python3.12" || fail 'Cannot copy offline seed Python'
    /bin/chmod 0755 "$tmp/python3.12" || fail 'Cannot prepare offline seed Python'
    /usr/bin/codesign --force --identifier python3.12 --sign - "$tmp/python3.12" 2> "$tmp/codesign.err" \
        || fail "Cannot sign the installed Python for this Mac: $(/usr/bin/tail -n 1 "$tmp/codesign.err")"
    signed_line=$(/usr/bin/shasum -a 256 "$tmp/python3.12") || fail 'Cannot hash the installed Python'
    LC_ALL=C /usr/bin/awk -v digest="${signed_line%% *}" '
        substr($0, 67) == "bin/python3.12" { $0 = digest "  bin/python3.12"; found = 1 }
        { print }
        END { exit !found }
    ' "$tmp/py-expected.SHA256SUMS" > "$tmp/py-signed.SHA256SUMS" || fail 'Offline seed SHA256SUMS has no Python executable'
    /bin/mv "$tmp/py-signed.SHA256SUMS" "$tmp/py-expected.SHA256SUMS" || fail 'Cannot record the installed Python digest'
    LC_ALL=C /usr/bin/awk '{ print substr($0, 67) }' "$tmp/py-expected.SHA256SUMS" | LC_ALL=C /usr/bin/sort > "$tmp/py-expected.sorted"
    py_expected_count=$(/usr/bin/wc -l < "$tmp/py-expected.sorted" | /usr/bin/tr -d ' ')

    run_seed_uv "$seed/uv" --no-config --offline --no-python-downloads --cache-dir "$tmp/uv-cache" python dir > "$tmp/python-dir" \
        || fail 'Cannot read uv python dir'
    python_dir=$(LC_ALL=C /usr/bin/awk 'NR == 1 { path = $0 } END { if (NR != 1 || path !~ /^\// || index(path, "\"") || index(path, "\\") || path ~ /[\001-\037\177]/) exit 1; print path }' "$tmp/python-dir") \
        || fail 'uv python dir must return exactly one clean absolute path'
    case "$python_dir" in "$app_real"|"$app_real"/*) fail 'uv python dir must reside outside the app bundle' ;; esac
    runtime_root="$python_dir/mobe-runtime"
    /bin/mkdir -p "$runtime_root" || fail 'Cannot create mobe runtime directory under uv python dir'
    py_dest="$runtime_root/${py_ver}-${seed_digest}"
    persisted_python="$py_dest/bin/python3.12"
    if [ ! -e "$py_dest" ] && [ ! -L "$py_dest" ]; then
        py_stage=$(/usr/bin/mktemp -d "$runtime_root/.stage.XXXXXXXX") || fail 'Cannot stage persisted Python'
        /bin/chmod 0755 "$py_stage" || fail 'Cannot set permissions on staged Python'
        /bin/cp -R "$seed/python/." "$py_stage/" || fail 'Cannot copy offline seed Python'
        /bin/chmod -R u+w "$py_stage" || fail 'Cannot prepare persisted Python permissions'
        /bin/cp "$tmp/python3.12" "$py_stage/bin/python3.12" || fail 'Cannot copy the signed Python'
        /bin/chmod 0755 "$py_stage/bin/python3.12" || fail 'Cannot mark persisted Python executable'
        verify_persisted_python "$py_stage" || fail 'Staged persisted Python failed integrity verification'
        if ! /bin/mv "$py_stage" "$py_dest" 2>/dev/null; then
            /bin/rm -rf "$py_stage"
        fi
        py_stage=''
    fi
    if ! verify_persisted_python "$py_dest"; then
        repair_persisted_python "$py_dest" || fail "Persisted Python runtime failed integrity verification: $py_dest"
    fi

    uv_dir=${UV_INSTALL_DIR:-$HOME/.local/bin}
    validate_user_dir "$uv_dir" || fail "Invalid UV_INSTALL_DIR: $uv_dir"
    case "$uv_dir" in "$app_real"|"$app_real"/*) fail 'UV_INSTALL_DIR must reside outside the app bundle' ;; esac
    /bin/mkdir -p "$uv_dir" || fail "Cannot create uv install directory: $uv_dir"
    if [ ! -e "$uv_dir/uv" ] && [ ! -L "$uv_dir/uv" ]; then
        uv_stage=$(/usr/bin/mktemp "$uv_dir/.uv.XXXXXXXX") || fail 'Cannot stage persisted uv'
        /bin/cp "$seed/uv" "$uv_stage" || fail 'Cannot copy offline seed uv'
        /bin/chmod 0755 "$uv_stage" || fail 'Cannot mark persisted uv executable'
        if ! /bin/mv -n "$uv_stage" "$uv_dir/uv" 2>/dev/null; then
            /bin/rm -f "$uv_stage"
        fi
        uv_stage=''
    fi
    [ -f "$uv_dir/uv" ] && [ -x "$uv_dir/uv" ] || fail "Persisted uv is unusable: $uv_dir/uv"

    printf 'Installing verified %s from offline seed with uv tool install --force\n' "$wheel"
    run_seed_uv "$seed/uv" tool install \
        --force \
        --offline \
        --no-index \
        --no-config \
        --no-build \
        --no-python-downloads \
        --no-progress \
        --cache-dir "$tmp/uv-cache" \
        --find-links "$tmp/wheels" \
        --python "$persisted_python" \
        "$wheel_path" || fail 'uv tool install failed'
else
    printf 'Installing verified %s from track %s with uv tool install --force\n' "$wheel" "$track"
    uv_cache=$(uv cache dir) || uv_cache=''
    if [ -n "$uv_cache" ] && [ "$(uv cache dir)" = "$uv_cache" ]; then
        mkdir -p "$uv_cache" || fail "Cannot create the uv cache directory: $uv_cache"
        fetch_stage=$(mktemp -d "$uv_cache/mobe-install.XXXXXXXX") || fail "Cannot write to the uv cache directory: $uv_cache"
        printf 'Downloading the packages first; an installed mobe is not touched until they are complete\n'
        (
            UV_TOOL_DIR="$fetch_stage/tools"
            UV_TOOL_BIN_DIR="$fetch_stage/bin"
            PATH="$UV_TOOL_BIN_DIR:$PATH"
            export UV_TOOL_DIR UV_TOOL_BIN_DIR PATH
            install_wheel
        ) || fail 'uv tool install failed while downloading the packages; the installed mobe was not changed. Run the installer again when the network works.'
        rm -rf "$fetch_stage"
        fetch_stage=''
        printf 'Installing the downloaded packages\n'
        if ! install_wheel --offline; then
            printf 'Installing from the downloaded packages failed; trying again with the network\n'
            install_wheel || fail 'uv tool install failed. The old mobe may no longer be there; run the installer again when the network works.'
        fi
    else
        install_wheel || fail 'uv tool install failed. The old mobe may no longer be there; run the installer again when the network works.'
    fi
fi

version=${wheel#mobe-}
version=${version%%-*}
if [ -n "$local_seed" ]; then
    run_seed_uv "$seed/uv" tool dir > "$tmp/tool-dir" || fail 'Cannot read uv tool dir'
else
    uv tool dir > "$tmp/tool-dir" || fail 'Cannot read uv tool dir'
fi
tool_dir=$(awk 'NR == 1 { path = $0 } END { if (NR != 1 || path !~ /^\// || index(path, "\"") || index(path, "\\") || path ~ /[[:cntrl:]]/) exit 1; print path }' "$tmp/tool-dir") || fail 'uv tool dir must return exactly one JSON-safe absolute path'
tool_python="$tool_dir/mobe/bin/python"
[ -f "$tool_python" ] && [ -x "$tool_python" ] || fail "Missing or non-executable tool interpreter: $tool_python"
if [ -n "$local_seed" ]; then
    case "$tool_dir" in "$app_real"|"$app_real"/*) fail 'uv tool dir must reside outside the app bundle' ;; esac
    tool_py_real=$(/usr/bin/env -i HOME="$HOME" TMPDIR="$tmp" PATH=/usr/bin:/bin LC_ALL=C \
        "$persisted_python" -I -B -S -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$tool_python") \
        || fail 'Cannot resolve installed tool interpreter'
    case "$tool_py_real" in
        "$app_real"|"$app_real"/*|"$seed"|"$seed"/*) fail 'Installed tool interpreter must not reference the app bundle' ;;
    esac
    /usr/bin/env -i HOME="$HOME" TMPDIR="$tmp" PATH=/usr/bin:/bin LC_ALL=C \
        "$tool_python" -I -B -c "import importlib.metadata; print(importlib.metadata.version('mobe'))" \
        > "$tmp/installed-version" || fail "Cannot read installed version from tool interpreter: $tool_python"
else
    "$tool_python" -I -B -c "import importlib.metadata; print(importlib.metadata.version('mobe'))" \
        > "$tmp/installed-version" || fail "Cannot read installed version from tool interpreter: $tool_python"
fi
installed=$(awk 'NR == 1 { v = $0 } END { if (NR != 1 || v == "" || v ~ /[[:space:][:cntrl:]]/) exit 1; print v }' "$tmp/installed-version") \
    || fail "Cannot read installed version from tool interpreter: $tool_python"
[ "$installed" = "$version" ] || fail "Installed version mismatch: selected $version, installed ${installed:-unknown}"

receipt_dir="${XDG_CONFIG_HOME:-$HOME/.config}/mobe"
mkdir -p "$receipt_dir" || fail 'Installed, but could not create receipt directory'
installed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
printf '{"schema":1,"install":{"track":"%s","method":"wheel","installed_at":"%s","selected_version":"%s","installed_version":"%s","wheel_version":"%s","wheel_asset_name":"%s","wheel_sha256":"%s","wheel_sha256_index":"%s","wheel_sha256_match":"true","digest_verification":"pass","degraded":"false","tool_dir":"%s"}}\n' \
    "$track" "$installed_at" "$version" "$installed" "$installed" "$wheel" "$actual" "$expected" "$tool_dir" > "$tmp/install.json"
receipt_tmp=$(mktemp "$receipt_dir/.install.XXXXXXXX") || fail 'Installed, but could not create receipt'
if ! cp "$tmp/install.json" "$receipt_tmp" || ! mv -f "$receipt_tmp" "$receipt_dir/install.json"; then
    rm -f "$receipt_tmp"
    fail 'Installed, but could not write receipt'
fi
printf 'Installed mobe %s\nReceipt: %s/install.json\n' "$installed" "$receipt_dir"
printf 'Platform: %s/%s\n' "$system" "$arch"
printf 'If mobe is not on PATH, use uv tool update-shell, then open a new terminal.\n'
if [ ! -d "${MOBE_HOME:-${HOME:-}/.mobe}" ]; then
    printf 'Next: run "mobe init", then "mobe login".\n'
elif [ -z "$local_seed" ]; then
    old_daemon=$("$tool_python" -I -B -c '
import json, subprocess, sys
command, installed = sys.argv[1:]
status = subprocess.run([command, "daemon", "status", "--json"], stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
daemon = json.loads(status.stdout)["daemon"]
version = daemon.get("version")
if daemon.get("running") is True and version != installed:
    print(f"is still running version {version}" if version else "may still be running the previous version")
' "$tool_dir/mobe/bin/mobe" "$installed" </dev/null 2>/dev/null) || old_daemon=''
    if [ -n "$old_daemon" ]; then
        printf 'The mobe daemon %s. To switch to the new one, run: mobe daemon restart\n' "$old_daemon"
        printf 'This briefly interrupts agents that are working.\n'
    fi
fi
