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

online_tool_root() {
    uv tool dir > "$tmp/tool-dir" || fail 'Cannot read uv tool dir; uv tool install failed'
    tool_dir=$(awk 'NR == 1 { path = $0 } END { if (NR != 1 || path ~ /(^|\/)\.\.($|\/)/ || path !~ /^\// || index(path, "\"") || index(path, "\\") || path ~ /[[:cntrl:]]/) exit 1; print path }' "$tmp/tool-dir") || fail 'uv tool dir must return exactly one JSON-safe absolute path'
}

install_wheel() {
    case "$wheel" in
        *-cp312-abi3-*) set -- --python 3.12 "$@" ;;
    esac
    if [ -n "$replacement" ]; then
        UV_TOOL_DIR="$replacement/tools" UV_TOOL_BIN_DIR="$replacement/bin" PATH="$replacement/bin:$PATH" \
            uv tool install --force "$@" "$wheel_path"
    else
        if [ -z "$fetch_stage" ] && { [ -e "$receipt_dir/.recovery-pending" ] || [ -e "$tool_dir/mobe/uv-receipt.toml" ]; }; then
            fail 'Installation changed. Retry the installer.'
        fi
        uv tool install --force "$@" "$wheel_path"
    fi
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
replacement=''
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
    cat > "$tmp/publish.py" <<'MOBE_PUBLISH'
"""Publish verified uv tools and recover interrupted online installations offline."""

import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile

WIN = os.name == "nt"
BIN = "Scripts" if WIN else "bin"
EXE = "mobe.exe" if WIN else "mobe"
PY = "python.exe" if WIN else "python"
TRACKS = ("stable", "internal", "nightly")


def require(ok, message="Cannot verify this installation. Keep the recovery directory and retry."):
    if not ok:
        raise OSError(message)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def owned(path, folder=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode))
    if WIN:
        require(not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    else:
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
    return info


def identity(path):
    if not present(path):
        return None
    info = owned(path, True)
    require(info.st_ino != 0)
    return [info.st_dev, info.st_ino]


def durable(folder):
    if not WIN:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def put(path, data, mode=0o600):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mobe-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.chmod(tmp, stat.S_IMODE(mode))
            os.fsync(f.fileno())
        os.replace(tmp, path)
        durable(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def unique(items):
    result = dict(items)
    require(len(result) == len(items))
    return result


def parse(raw):
    require(len(raw) <= 65536)
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(type(record["schema"]) is int and record["schema"] == 1)
    details = record["install"]
    require(details["method"] == "wheel" and details["track"] in TRACKS)
    require(re.fullmatch(r"[0-9a-fA-F]{64}", details["wheel_sha256"]))
    require(re.fullmatch(r"[\w.!+-]{1,1024}", details["installed_version"], re.ASCII))
    encode(record)
    return details


def without_track(raw):
    parse(raw)
    data = json.loads(raw)
    del data["install"]["track"]
    return encode(data)


def entry(tool):
    path = tool / "uv-receipt.toml"
    owned(path)
    item, = tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["entrypoints"]
    public = Path(item["install-path"])
    require(public.is_absolute() and public.name == EXE and ".." not in public.parts)
    return public


def check_tool(tool, expected, lease=subprocess.DEVNULL):
    exe = tool / BIN / EXE
    owned(exe)
    probe = subprocess.run(
        [tool / BIN / PY, "-I", "-B", "-c",
         "import importlib.metadata as m,sys;print(sys.prefix);print(m.version('mobe'))"],
        check=True, stdin=lease, capture_output=True, text=True, timeout=20,
    )
    prefix, version = probe.stdout.splitlines()
    require(Path(prefix).samefile(tool) and version == expected, "Tool metadata version mismatch")
    answer = subprocess.run([exe, "version", "--json"], stdin=lease, capture_output=True,
                            text=True, timeout=30, check=True)
    output = answer.stdout.strip()
    if output.startswith("{"):
        require(json.loads(output)["packageVersion"] == expected, "Installed mobe command version mismatch")
    else:
        require(output == "mobe " + expected, "Installed mobe command version mismatch")


def rebase(staged, live, public):
    path = staged / "uv-receipt.toml"
    old = tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["entrypoints"][0]["install-path"]
    target = json.dumps(public.as_posix(), ensure_ascii=False)
    text = path.read_text(encoding="utf-8")
    for literal in (json.dumps(old, ensure_ascii=False), "'" + old + "'"):
        text = text.replace(literal, target)
    put(path, text.encode())
    require(entry(staged) == public)
    if WIN:
        put(staged / BIN / EXE, (live / BIN / EXE).read_bytes(), 0o755)
    else:
        for script in (staged / BIN).iterdir():
            if script.is_symlink() or not script.is_file():
                continue
            raw = script.read_bytes()
            if b"\0" not in raw and os.fsencode(staged) in raw:
                put(script, raw.replace(os.fsencode(staged), os.fsencode(live)), script.stat().st_mode)


def lock_fd(stream):
    stream.seek(0)
    if WIN:
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def locked(path, wait=False):
    if present(path):
        require(owned(path).st_nlink == 1)
    with path.open("a+b") as stream:
        deadline = time.monotonic() + (65 if wait else 0)
        while True:
            try:
                lock_fd(stream)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise OSError("Another installation or recovery is active. Close it and retry.") from error
                time.sleep(0.05)
        yield stream


def check_users(config):
    users = config / ".recovery-users"
    if present(users):
        owned(users, True)
        for item in users.iterdir():
            require(re.fullmatch(r"[0-9a-f]{32}\.lock", item.name))
            with locked(item):
                pass
            item.unlink()


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rc = libc.renamex_np(os.fsencode(a), os.fsencode(b), 2)
    else:
        rc = libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2)
    if rc:
        raise OSError(ctypes.get_errno(), "Cannot exchange tool directories")
    durable(a.parent)
    durable(b.parent)


def original(public, live):
    if WIN:
        owned(public)
        require(public.read_bytes() == (live / BIN / EXE).read_bytes())
        return public.read_bytes()
    require(public.is_symlink() and public.lstat().st_uid == os.getuid())
    require(public.resolve(strict=True) == (live / BIN / EXE).resolve(strict=True))
    return os.fsencode(os.readlink(public))


def separate_data(live, config, public):
    root = live.resolve(strict=True)
    home = Path(os.environ.get("MOBE_HOME") or Path.home() / ".mobe")
    state = Path(os.environ.get("HARNESS_STATE_DIR") or home)
    for path in (config, home, state, public.parent):
        require(not path.resolve().is_relative_to(root), "Move user data outside the tool directory before installing")
    require(not live.parent.is_symlink() and not live.parent.is_junction())


def track_generation(config):
    path = config / ".track-generation"
    if not present(path):
        return None
    info = owned(path)
    require(info.st_nlink == 1 and info.st_size <= 128)
    with path.open("rb") as stream:
        value = json.loads(stream.read(129))
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value))
    return value


def receipt_snapshot(config):
    path = config / "install.json"
    owned(path)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        raw = stream.read(65537)
    revision = [track_generation(config), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
    return raw, revision


def existing(live, config):
    owned(live.parent, True)
    owned(live, True)
    owned(config, True)
    raw, revision = receipt_snapshot(config)
    info = parse(raw)
    require(Path(info.get("tool_dir", live.parent)) == live.parent)
    public = entry(live)
    owned(public.parent, True)
    separate_data(live, config, public)
    backup = original(public, live)
    return raw, public, backup, revision


def digest(data):
    return hashlib.sha256(data).hexdigest()


def guard_writers(live):
    if WIN:
        return
    result = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True,
                            timeout=10, check=True, stdin=subprocess.DEVNULL)
    for line in result.stdout.splitlines():
        if str(live / BIN) in line and re.search(r"\b(?:daemon|upgrade|autoupdate|updateTrack)\b", line):
            raise OSError("Close the running mobe daemon and upgrade processes, then retry.")


def prepare(live, config, snapshot=False):
    with locked(config / ".upgrade.lock"):
        require(not present(config / ".recovery-pending"))
        check_users(config)
        raw, public, backup, revision = existing(live, config)
        state = dict(live=str(live), config=str(config), public=str(public),
                     first=identity(live), old=digest(raw), original=digest(backup), revision=revision)
        before = Path(__file__).with_name("before-download")
        if snapshot:
            check_tool(live, parse(raw)["installed_version"])
            put(before, encode(state))
            return
        require(present(before) and before.read_bytes() == encode(state),
                "Installation changed during download. Check your update track and retry.")
        stage = Path(tempfile.mkdtemp(prefix=".mobe-install-", dir=live.parent.parent))
        require(stage.stat().st_dev == live.stat().st_dev)
        put(stage / "original", backup)
        put(stage / "old.json", raw)
        state["stage"] = str(stage)
        put(stage / "state", encode(state))
    print(stage)


def windows_entry(stage, python):
    env = stage / "runner"
    name = "mobe_recovery-1.0"
    wheel = stage / (name + "-py3-none-any.whl")
    info = name + ".dist-info/"
    files = {
        "mobe_recovery.py": "def main():\n    import runpy\n    runpy.run_path(" +
            ascii(str(stage / "recover.py")) + ", run_name='__main__')\n",
        info + "METADATA": "Metadata-Version: 2.1\nName: mobe-recovery\nVersion: 1.0\n",
        info + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        info + "entry_points.txt": "[console_scripts]\nmobe = mobe_recovery:main\n",
    }
    files[info + "RECORD"] = "".join(key + ",,\n" for key in files) + info + "RECORD,,\n"
    with zipfile.ZipFile(wheel, "x") as z:
        for key, data in files.items():
            z.writestr(key, data)
    for cmd in (["venv", "--no-project", "--python", python, env],
                ["pip", "install", "--no-deps", "--no-index", "--no-build",
                 "--python", env / BIN / PY, wheel]):
        subprocess.run(["uv", "--offline", "--no-config", "--no-python-downloads", *cmd],
                       stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=60)
    return (env / BIN / EXE).read_bytes()


def install_recovery(state):
    stage = Path(state["stage"])
    helper = stage / "recover.py"
    put(helper, Path(__file__).read_bytes())
    python = str(Path(sys._base_executable).resolve(strict=True))
    require(not Path(python).is_relative_to(Path(state["live"])))
    if WIN:
        program = windows_entry(stage, python)
    else:
        program = ("#!/bin/sh\nexec " + shlex.join([python, "-I", "-B", "-S", str(helper)]) + ' "$@"\n').encode()
    put(stage / EXE, program, 0o755)
    state.update(protected=digest(program), challenge=secrets.token_hex(24))
    put(stage / "state", encode(state))
    durable(stage.parent)


def prove(public, state):
    result = subprocess.run([public, state["challenge"]], check=True, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=20)
    require(result.stdout.strip() == state["challenge"].encode(), "Recovery entry failed its self-check")


def protect_entry(state):
    stage, public = Path(state["stage"]), Path(state["public"])
    put(public, (stage / EXE).read_bytes(), 0o755)
    prove(public, state)


def restore_entry(state):
    stage, public = Path(state["stage"]), Path(state["public"])
    data = (stage / "original").read_bytes()
    require(digest(data) == state["original"])
    if WIN:
        put(public, data, 0o755)
    else:
        temp = public.with_name(".mobe-" + secrets.token_hex(12))
        temp.symlink_to(os.fsdecode(data))
        os.replace(temp, public)
        durable(public.parent)


def protected(state):
    public = Path(state["public"])
    if public.is_symlink():
        return False
    owned(public)
    return digest(public.read_bytes()) == state["protected"]


def verify_public(state, live):
    public = Path(state["public"])
    require(entry(live) == public)
    if not protected(state):
        require(digest(original(public, live)) == state["original"])

@contextlib.contextmanager
def probe_guard(state, wait=False):
    path = Path(state["stage"]) / ("probe-" + state["challenge"])
    if not WIN:
        with locked(path, wait) as lease:
            yield lease
        return
    import _winapi
    import msvcrt
    open_always = 4
    deadline = time.monotonic() + (65 if wait else 0)
    while True:
        try:
            if present(path):
                require(owned(path).st_nlink == 1)
            handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, open_always,
                                        stat.FILE_ATTRIBUTE_NORMAL, 0)
            break
        except OSError as error:
            if error.winerror != 32 or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as lease:
        yield lease


def recheck(state):
    helper = Path(state["stage"]) / "recover.py"
    subprocess.run(
        [sys._base_executable, "-I", "-B", "-S", helper, state["challenge"], "check"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=75,
    )


def decide(state):
    with probe_guard(state, wait=True) as lease:
        return recover_layout(state, lease)


def recover_layout(state, lease):
    stage, live = Path(state["stage"]), Path(state["live"])
    record = Path(state["config"]) / "install.json"
    owned(record)
    raw = record.read_bytes()
    current = without_track(raw)
    old, new = (stage / "old.json").read_bytes(), (stage / "new.json").read_bytes()
    require(digest(old) == state["old"] and digest(new) == state["new"])
    first, second = state["first"], state["second"]
    original_receipt = current == without_track(old)
    require(original_receipt != (current == without_track(new)), "Cannot identify the active receipt")
    staged = stage / "tools" / "mobe"
    backup = stage / "previous" if WIN else staged
    owned(staged.parent, True)
    if original_receipt:
        if identity(live) == second:
            require(identity(backup) == first and protected(state))
            if WIN:
                require(not present(staged))
                live.rename(staged)
            else:
                exchange(live, staged)
        if WIN and not present(live):
            require(identity(backup) == first and protected(state))
            backup.rename(live)
        require(identity(live) == first)
    else:
        require(identity(live) == second)
    verify_public(state, live)
    check_tool(live, parse(raw)["installed_version"], lease)
    require(raw == record.read_bytes())
    return raw


def finish(state, launching=False):
    stage = Path(state["stage"])
    config = Path(state["config"])
    pending = config / ".recovery-pending"
    delegate = config / ".recovery-delegate"
    if present(pending):
        require(pending.read_bytes() == encode(state))
        put(delegate, encode(state))
        pending.unlink()
        durable(config)
    if protected(state) and not (launching and WIN):
        restore_entry(state)
    if not protected(state):
        verify_public(state, Path(state["live"]))
        if present(delegate) and delegate.read_bytes() == encode(state):
            delegate.unlink()
            durable(config)
    if not present(delegate):
        live = Path(state["live"])
        old, new = state["first"], state["second"]
        current = identity(live)
        require(current in (old, new))
        retired = old if current == new else new
        for child in (stage / "previous", stage / "tools" / "mobe"):
            if present(child):
                owned(child.parent, True)
                require(identity(child) == retired, "Unexpected backup identity. Keep the recovery directory.")
                separate_data(child, config, Path(state["public"]))
                shutil.rmtree(child)


BOOT = r'''
import importlib.metadata as metadata
import os
from pathlib import Path
import sys

ready, permit, name, root, dev, ino, expected, protect, public = sys.argv[1:10]
ready, permit = int(ready), int(permit)
if os.name == "nt":
    import msvcrt
    ready = msvcrt.open_osfhandle(ready, os.O_WRONLY)
    permit = msvcrt.open_osfhandle(permit, os.O_RDONLY)
    def lock(f):
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    def lock(f):
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
os.set_inheritable(ready, False)
os.set_inheritable(permit, False)
root = Path(root)
sys.argv = [public, *sys.argv[10:]]
with open(name, "r+b") as user:
    lock(user)
    info = root.stat()
    if (info.st_dev, info.st_ino) != (int(dev), int(ino)) or not root.samefile(sys.prefix):
        sys.exit(1)
    package = metadata.distribution("mobe")
    if package.version != expected or not Path(package.locate_file("")).resolve().is_relative_to(root.resolve()):
        sys.exit(1)
    point, = package.entry_points.select(group="console_scripts", name="mobe")
    main = point.load()
    if not Path(sys.modules[point.module].__file__).resolve().is_relative_to(root.resolve()):
        sys.exit(1)
    os.write(ready, b"R")
    os.close(ready)
    go = os.read(permit, 1)
    os.close(permit)
    if go != b"G":
        sys.exit(1)
    if protect == "0":
        user.close()
    elif "upgrade" in sys.argv[1:]:
        print("Installation recovered. Please retry the upgrade separately.", file=sys.stderr)
        sys.exit(1)
    sys.exit(main())
'''


def start(state, raw, protect):
    config, live, stage = Path(state["config"]), Path(state["live"]), Path(state["stage"])
    users = config / ".recovery-users"
    users.mkdir(mode=0o700, exist_ok=True)
    owned(users, True)
    user = users / (secrets.token_hex(16) + ".lock")
    user.touch(mode=0o600, exist_ok=False)
    bound = identity(live)
    child = None
    read, ready = os.pipe()
    permit, send = os.pipe()
    version = parse(raw)["installed_version"]
    try:
        try:
            if WIN:
                import msvcrt
                handles = [msvcrt.get_osfhandle(fd) for fd in (ready, permit)]
                for item in handles:
                    os.set_handle_inheritable(item, True)
                startup = subprocess.STARTUPINFO()
                startup.lpAttributeList = {"handle_list": handles}
                options = {"startupinfo": startup}
            else:
                handles = [ready, permit]
                options = {"pass_fds": handles}
            env = os.environ.copy()
            if protect and version == "0.5.6.2":
                env.update(UV_TOOL_DIR=str(stage / "blocked-tools"), UV_TOOL_BIN_DIR=str(stage / "blocked-bin"))
            child = subprocess.Popen(
                [live / BIN / PY, "-I", "-B", "-c", BOOT, *map(str, handles), user, live,
                 *map(str, bound), version, str(int(protect)), state["public"], *sys.argv[1:]],
                env=env, **options,
            )
        finally:
            os.close(ready)
            os.close(permit)
        result = []
        def receive():
            try:
                result.append(os.read(read, 1))
            finally:
                os.close(read)
        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        reader.join(30)
        require(result == [b"R"], "Recovered command did not become ready. Retry the original command.")
        require(identity(live) == bound and (config / "install.json").read_bytes() == raw)
        if present(config / ".recovery-pending") or (not WIN and present(config / ".recovery-delegate")):
            finish(state, launching=True)
        os.write(send, b"G")
        return child
    except BaseException:
        if child is not None:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        else:
            os.close(read)
        raise
    finally:
        os.close(send)


def state_from(path, config, live):
    owned(path)
    state = json.loads(path.read_bytes(), object_pairs_hook=unique)
    stage = Path(state["stage"])
    require(stage.parent == live.parent.parent and re.fullmatch(r"\.mobe-install-[a-z0-9_]+", stage.name))
    require(Path(state["config"]) == config and Path(state["live"]) == live)
    owned(stage, True)
    require((stage / "state").read_bytes() == encode(state))
    return state


def resume(live, config, launch=False):
    pending, delegate = config / ".recovery-pending", config / ".recovery-delegate"
    waiting = launch and present(pending)
    with locked(config / ".upgrade.lock", wait=launch):
        unresolved = present(pending)
        if not launch and not unresolved and not present(delegate):
            return
        if unresolved or present(delegate):
            state = state_from(pending if unresolved else delegate, config, live)
        else:
            state = state_from(Path(__file__).with_name("state"), config, live)
        if unresolved:
            check_users(config)
            raw = decide(state)
        else:
            raw = (config / "install.json").read_bytes()
            verify_public(state, live)
        if not launch:
            check_users(config)
            finish(state)
            return
        child = start(state, raw, unresolved or waiting)
    sys.exit(child.wait())


def publish(stage, proposed):
    state = json.loads((stage / "state").read_bytes())
    live, public, config = (Path(state[k]) for k in ("live", "public", "config"))
    require(Path(state["stage"]) == stage)
    staged = stage / "tools" / "mobe"
    backup = stage / "previous"
    version = parse(proposed)["installed_version"]
    require(entry(staged) == stage / "bin" / EXE)
    owned(staged.parent, True)
    require(identity(staged) and identity(staged) != state["first"])
    require(parse(proposed)["tool_dir"] == str(live.parent))
    check_tool(staged, version)
    require(without_track(proposed) != without_track((stage / "old.json").read_bytes()))
    put(stage / "new.json", proposed)
    state.update(second=identity(staged), new=digest(proposed))
    install_recovery(state)
    prove(stage / EXE, state)
    with locked(config / ".upgrade.lock"):
        pending = config / ".recovery-pending"
        require(not present(pending) and not present(config / ".recovery-delegate"))
        check_users(config)
        raw, original_public, previous, revision = existing(live, config)
        require(revision == state["revision"], "Installation changed during download. Check your update track and retry.")
        require(state["first"] == identity(live) and state["second"] == identity(staged))
        require(original_public == public and digest(previous) == state["original"] and digest(raw) == state["old"])
        guard_writers(live)
        rebase(staged, live, public)
        put(pending, encode(state))
        try:
            protect_entry(state)
            require(identity(live) == state["first"] and receipt_snapshot(config) == (raw, revision))
            if WIN:
                live.rename(backup)
                staged.rename(live)
            else:
                exchange(live, staged)
            recheck(state)
            require(identity(live) == state["second"] and protected(state))
            require(receipt_snapshot(config) == (raw, revision))
            publish_receipt(state)
        except BaseException:
            decide(state)
            finish(state)
            raise
        require((config / "install.json").read_bytes() == proposed)
        verify_public(state, live)
        finish(state)


def publish_receipt(state):
    data = (Path(state["stage"]) / "new.json").read_bytes()
    require(digest(data) == state["new"])
    put(Path(state["config"]) / "install.json", data)


def main():
    if Path(__file__).name == "recover.py":
        state = json.loads(Path(__file__).with_name("state").read_bytes())
        config, live = Path(state["config"]), Path(state["live"])
        if sys.argv[1:] == [state["challenge"], "check"]:
            with probe_guard(state) as lease:
                require((config / ".recovery-pending").read_bytes() == encode(state))
                require(identity(live) == state["second"] and protected(state))
                proposed = Path(__file__).with_name("new.json").read_bytes()
                require(digest(proposed) == state["new"])
                check_tool(live, parse(proposed)["installed_version"], lease)
            return
        if sys.argv[1:] == [state["challenge"]]:
            require(identity(live) == state["first"] and digest((config / "install.json").read_bytes()) == state["old"])
            print(state["challenge"])
            return
        resume(live, config, True)
    elif sys.argv[1] == "publish":
        publish(Path(sys.argv[2]), Path(sys.argv[3]).read_bytes())
    else:
        live, config = Path(sys.argv[2]) / "mobe", Path(sys.argv[3])
        require(live.is_absolute() and config.is_absolute() and ".." not in live.parts + config.parts)
        if sys.argv[1] == "resume":
            resume(live, config)
        else:
            prepare(live, config, snapshot=sys.argv[1] == "snapshot")


try:
    main()
except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, AttributeError, RecursionError) as error:
    print("mobe installation or recovery stopped:", error, file=sys.stderr)
    print("Keep the private .mobe-install- directory beside the uv tool root. Close mobe and retry.", file=sys.stderr)
    sys.exit(1)
MOBE_PUBLISH
    receipt_dir="${XDG_CONFIG_HOME:-$HOME/.config}/mobe"
    if [ -e "$receipt_dir/.recovery-pending" ] || [ -e "$receipt_dir/.recovery-delegate" ]; then
        online_tool_root
        old_root=$tool_dir
        runtime=$(uv python find --offline --no-project --no-python-downloads) || fail 'Cannot locate recovery Python'
        "$runtime" -I -B -S "$tmp/publish.py" resume "$old_root" "$receipt_dir" || fail 'Cannot recover mobe'
    fi
    if [ -e "$receipt_dir/install.json" ]; then
        online_tool_root
        old_root=$tool_dir
        [ ! -L "$old_root/mobe" ] && [ -x "$old_root/mobe/bin/python" ] ||
            fail 'Installation incomplete. Run the original mobe command to recover, then retry.'
        "$old_root/mobe/bin/python" -I -B -S "$tmp/publish.py" snapshot "$old_root" "$receipt_dir" ||
            fail 'Cannot verify the existing mobe installation'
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
    online_tool_root
    if [ -e "$tool_dir/mobe/uv-receipt.toml" ] || [ -e "$tool_dir/mobe/bin/mobe" ] || [ -L "$tool_dir/mobe" ]; then
        [ ! -L "$tool_dir/mobe" ] || fail 'Cannot replace a linked mobe installation'
        runtime=$("$tool_dir/mobe/bin/python" -I -B -c 'import sys; print(sys._base_executable)') || fail 'Cannot find the old tool interpreter'
        replacement=$("$runtime" -I -B -S "$tmp/publish.py" prepare "$tool_dir" "$receipt_dir") || fail 'Cannot protect the existing mobe installation'
        [ -n "$replacement" ] || fail 'Missing private installation directory'
    fi
    if [ -z "$replacement" ]; then
        if [ -e "$tmp/before-download" ] || [ -e "$receipt_dir/.recovery-pending" ] || [ -e "$receipt_dir/.recovery-delegate" ] ||
            { [ -e "$receipt_dir/install.json" ] && [ ! -x "$tool_dir/mobe/bin/python" ]; }; then
            fail 'Installation incomplete. Run the original mobe command to recover, then retry.'
        fi
    fi
    uv_cache=$(uv cache dir) || uv_cache=''
    if [ -n "$uv_cache" ] && [ "$(uv cache dir)" = "$uv_cache" ]; then
        mkdir -p "$uv_cache" || fail "Cannot create the uv cache directory: $uv_cache"
        fetch_stage=$(mktemp -d "$uv_cache/mobe-install.XXXXXXXX") || fail "Cannot write to the uv cache directory: $uv_cache"
        printf 'Downloading the packages first; an installed mobe is not touched until they are complete\n'
        (
            replacement=''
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
            install_wheel || fail 'uv tool install failed; the installed mobe was not changed. Run the installer again when the network works.'
        fi
    else
        install_wheel || fail 'uv tool install failed; the installed mobe was not changed. Run the installer again when the network works.'
    fi
fi

version=${wheel#mobe-}
version=${version%%-*}
if [ -n "$local_seed" ]; then
    run_seed_uv "$seed/uv" tool dir > "$tmp/tool-dir" || fail 'Cannot read uv tool dir'
fi
tool_dir=$(awk 'NR == 1 { path = $0 } END { if (NR != 1 || path !~ /^\// || index(path, "\"") || index(path, "\\") || path ~ /[[:cntrl:]]/) exit 1; print path }' "$tmp/tool-dir") || fail 'uv tool dir must return exactly one JSON-safe absolute path'
tool_python="$tool_dir/mobe/bin/python"
if [ -n "$replacement" ]; then
    tool_python="$replacement/tools/mobe/bin/python"
fi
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
if [ -n "$replacement" ]; then
    "$runtime" -I -B -S "$tmp/publish.py" publish "$replacement" "$tmp/install.json" || fail 'Cannot publish mobe'
    tool_python="$tool_dir/mobe/bin/python"
else
receipt_tmp=$(mktemp "$receipt_dir/.install.XXXXXXXX") || fail 'Installed, but could not create receipt'
if ! cp "$tmp/install.json" "$receipt_tmp" || ! mv -f "$receipt_tmp" "$receipt_dir/install.json"; then
    rm -f "$receipt_tmp"
    fail 'Installed, but could not write receipt'
fi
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
