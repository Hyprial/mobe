#!/usr/bin/env python3
# Decisions (KP-433; macOS DMG offline seed narrowed to aarch64-apple-darwin):
# - Stdlib-only so `uv run --no-project --python 3.12 python` runs without
#   installing project dependencies.
# - `inputs.json` pins the exact macOS arm64 python-build-standalone (PBS)
#   install_only_stripped archive and the exact macOS arm64 uv release archive
#   by HTTPS URL, byte size, and lowercase SHA-256. Unknown keys are refused.
# - The runtime wheel closure is resolved solely from the repository `uv.lock`
#   for CPython 3.12 on `aarch64-apple-darwin` without mobe optional extras,
#   dev dependencies, sdist fallbacks, harness SDKs, or non-PyPI/remote
#   sources. Transitive extras declared by required dependencies (such as
#   `mcp -> pyjwt[crypto]`) are followed faithfully.
# - Every wheel (the exact-source mobe wheel and each locked dependency wheel)
#   is verified for zip hygiene (no traversal, duplicates, symlinks, or
#   special files), METADATA Name/Version and no remote Requires-Dist URLs,
#   WHEEL Tag consistency, RECORD integrity, arm64 Mach-O presence (thin or
#   universal2), and absence of blocked archives (tar, gzip, bzip2, xz, zstd,
#   xar, ar/`.a`, or zip-with-Mach-O / unreadable zip).
# - The mobe wheel is additionally checked against `--source-commit` and its
#   built `mobe/_gui/release.json` manifest (schemaVersion, sourceCommit,
#   packageVersion, guiVersion, sourceRemote, and every listed GUI file hash
#   and size with no unlisted files).
"""Pinned inputs, uv.lock closure resolution, and wheel verification for macOS arm64 offline seed."""

from __future__ import annotations

import base64
import csv
import email.parser
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import stat
import struct
import tempfile
import tomllib
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

TARGET = "aarch64-apple-darwin"
SUPPORTED_TARGETS = frozenset({TARGET})
PBS_URL_PREFIX = "https://github.com/astral-sh/python-build-standalone/releases/download/"
UV_URL_PREFIX = "https://github.com/astral-sh/uv/releases/download/"
PYPI_REGISTRY = "https://pypi.org/simple"
PYPI_FILES_PREFIX = "https://files.pythonhosted.org/"

DEFAULT_PINS_PATH = Path(__file__).resolve().parent / "inputs.json"
DEFAULT_LOCK_PATH = Path(__file__).resolve().parents[3] / "uv.lock"
DEFAULT_CACHE_DIR = Path(tempfile.gettempdir()) / "mobe-offline-seed-cache"

ROOT_PIN_KEYS = frozenset({"version", "target", "python", "uv"})
PYTHON_PIN_KEYS = frozenset({"version", "pbsTag", "url", "sha256", "size", "wheelPlatform", "pythonPlatform"})
UV_PIN_KEYS = frozenset({"version", "url", "sha256", "size", "archiveMember"})

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
PYTHON_312_RE = re.compile(r"^3\.12\.\d+$")
PBS_TAG_RE = re.compile(r"^\d{8}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
MACOS_ARM64_PLAT_RE = re.compile(r"^macosx_(\d+)_(\d+)_arm64$")
MOBE_WHEEL_RE = re.compile(
    r"^mobe-([0-9][A-Za-z0-9.!+_]*)-(py3-none|cp312-abi3)-macosx_(\d+)_(\d+)_arm64\.whl$"
)
REMOTE_REQ_RE = re.compile(r"\s@\s*(?:https?://|git\+|file://|ssh://|ftp://)", re.IGNORECASE)
VERSION_TOKEN_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?$")

CPU_TYPE_ARM64 = 0x0100000C
THIN_MAGIC_BE = frozenset({b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf"})
THIN_MAGIC_LE = frozenset({b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"})
FAT_MAGIC_32 = b"\xca\xfe\xba\xbe"
FAT_MAGIC_64 = b"\xca\xfe\xba\xbf"
FAT_ARCH_LIMIT = 30

ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")
ZIP_SUFFIXES = frozenset({".zip", ".whl", ".jar", ".egg"})
OTHER_ARCHIVES = (
    (re.compile(rb"\A\x1f\x8b\x08"), "gzip"),
    (re.compile(rb"\ABZh[1-9](?:1AY&SY|\x17rE8P\x90)"), "bzip2"),
    (re.compile(rb"\A\xfd7zXZ\x00"), "xz"),
    (re.compile(rb"\A\x28\xb5\x2f\xfd"), "zstd"),
    (re.compile(rb"\Axar!"), "xar"),
    (re.compile(rb"\A!<arch>\n"), "ar"),
)
TAR_MAGICS = (b"ustar\x00", b"ustar  \x00")
TAR_OFFSET = 257

REQUIRED_CLOSURE_PACKAGES = frozenset({"mcp", "typesafe-sdk", "lark-oapi"})
FORBIDDEN_HARNESS_SDKS = frozenset(
    {
        "anthropic",
        "claude-agent-sdk",
        "claude-code-sdk",
        "codex-sdk",
        "google-genai",
        "google-generativeai",
        "litellm",
        "openai",
        "openai-agents",
    }
)
VERSION_MARKER_VARS = frozenset(
    {"python_version", "python_full_version", "implementation_version", "platform_release"}
)
MARKER_TOKEN_RE = re.compile(
    r"""
    \s*(?:
        (?P<lparen>\()
        | (?P<rparen>\))
        | (?P<op>===|==|!=|<=|>=|~=|<>|<|>)
        | (?P<squote>'[^']*')
        | (?P<dquote>"[^"]*")
        | (?P<word>[A-Za-z_][A-Za-z0-9_.-]*)
    )
    """,
    re.VERBOSE,
)


class SeedInputError(ValueError):
    """Raised when an offline seed input, pin, lock entry, or wheel fails verification."""


@dataclass(frozen=True)
class LockedWheel:
    package: str
    version: str
    filename: str
    url: str
    sha256: str
    size: int
    tags: tuple[str, ...]


@dataclass(frozen=True)
class MobeWheelInfo:
    filename: str
    version: str
    sha256: str
    size: int
    source_commit: str
    gui_version: str
    source_remote: str
    tags: tuple[str, ...]
    requires_dist: tuple[str, ...]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SeedInputError(message)


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def normalize_package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_safe_relative_posix_path(path: str) -> bool:
    if not path or path.startswith("/") or "\\" in path:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        return False
    parts = PurePosixPath(path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return False
    return True


def parse_macos_arm64_platform(platform_tag: str) -> tuple[int, int]:
    match = MACOS_ARM64_PLAT_RE.fullmatch(platform_tag)
    _require(match is not None, f"platform tag is not macOS arm64: {platform_tag!r}")
    assert match is not None
    return int(match.group(1)), int(match.group(2))


def validate_pins(pins: Any) -> dict[str, Any]:
    """Validate ``inputs.json`` pins strictly for macOS arm64."""

    _require(isinstance(pins, dict), "pins: root must be a JSON object")
    unknown = sorted(set(pins) - ROOT_PIN_KEYS)
    _require(not unknown, f"pins: unknown root keys {unknown}")
    missing = sorted(ROOT_PIN_KEYS - set(pins))
    _require(not missing, f"pins: missing root keys {missing}")
    _require(pins["version"] == 1 and not isinstance(pins["version"], bool), "pins: version must be 1")
    target = pins["target"]
    _require(isinstance(target, str) and target in SUPPORTED_TARGETS, f"pins: unsupported target {target!r}")

    py = pins["python"]
    _require(isinstance(py, dict), "pins.python must be an object")
    _require(not (set(py) - PYTHON_PIN_KEYS), f"pins.python unknown keys {sorted(set(py) - PYTHON_PIN_KEYS)}")
    _require(not (PYTHON_PIN_KEYS - set(py)), f"pins.python missing keys {sorted(PYTHON_PIN_KEYS - set(py))}")
    py_ver = py["version"]
    pbs_tag = py["pbsTag"]
    _require(isinstance(py_ver, str) and PYTHON_312_RE.fullmatch(py_ver) is not None, "pins.python.version must be 3.12.x")
    _require(isinstance(pbs_tag, str) and PBS_TAG_RE.fullmatch(pbs_tag) is not None, "pins.python.pbsTag must be YYYYMMDD")
    expected_pbs_url = f"{PBS_URL_PREFIX}{pbs_tag}/cpython-{py_ver}%2B{pbs_tag}-{target}-install_only_stripped.tar.gz"
    _require(py["url"] == expected_pbs_url, f"pins.python.url must equal {expected_pbs_url}")
    _require(isinstance(py["sha256"], str) and SHA256_RE.fullmatch(py["sha256"]) is not None, "pins.python.sha256 must be 64 lowercase hex")
    _require(_is_positive_int(py["size"]), "pins.python.size must be a positive integer")
    _require(isinstance(py["wheelPlatform"], str), "pins.python.wheelPlatform must be a string")
    parse_macos_arm64_platform(py["wheelPlatform"])
    _require(py["pythonPlatform"] == target, f"pins.python.pythonPlatform must equal {target}")

    uv = pins["uv"]
    _require(isinstance(uv, dict), "pins.uv must be an object")
    _require(not (set(uv) - UV_PIN_KEYS), f"pins.uv unknown keys {sorted(set(uv) - UV_PIN_KEYS)}")
    _require(not (UV_PIN_KEYS - set(uv)), f"pins.uv missing keys {sorted(UV_PIN_KEYS - set(uv))}")
    uv_ver = uv["version"]
    _require(isinstance(uv_ver, str) and SEMVER_RE.fullmatch(uv_ver) is not None, "pins.uv.version must be X.Y.Z")
    expected_uv_url = f"{UV_URL_PREFIX}{uv_ver}/uv-{target}.tar.gz"
    _require(uv["url"] == expected_uv_url, f"pins.uv.url must equal {expected_uv_url}")
    _require(isinstance(uv["sha256"], str) and SHA256_RE.fullmatch(uv["sha256"]) is not None, "pins.uv.sha256 must be 64 lowercase hex")
    _require(_is_positive_int(uv["size"]), "pins.uv.size must be a positive integer")
    member = uv["archiveMember"]
    _require(
        isinstance(member, str) and is_safe_relative_posix_path(member) and member == f"uv-{target}/uv",
        f"pins.uv.archiveMember must equal uv-{target}/uv",
    )
    return pins


def load_pins(path: Path = DEFAULT_PINS_PATH) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SeedInputError(f"pins: cannot read {path}: {error}") from error
    return validate_pins(raw)


def verify_pinned_file(path: Path, *, expected_sha256: str, expected_size: int, label: str) -> None:
    _require(path.exists() and not path.is_symlink() and path.is_file(), f"{label}: missing regular file {path}")
    actual_size = path.stat().st_size
    _require(actual_size == expected_size, f"{label}: size {actual_size} != expected {expected_size}")
    actual_sha = sha256_file(path)
    _require(actual_sha == expected_sha256, f"{label}: sha256 {actual_sha} != expected {expected_sha256}")


def fetch_pinned_asset(
    url: str,
    *,
    expected_sha256: str,
    expected_size: int,
    cache_dir: Path,
    filename: str,
    local_path: Path | None = None,
    offline: bool = False,
) -> Path:
    """Return a local path verified against ``expected_size`` and ``expected_sha256``."""

    if local_path is not None:
        resolved = Path(local_path)
        verify_pinned_file(resolved, expected_sha256=expected_sha256, expected_size=expected_size, label=filename)
        return resolved
    _require(url.startswith("https://"), f"{filename}: refusing non-HTTPS url {url!r}")
    _require(is_safe_relative_posix_path(filename) and "/" not in filename, f"unsafe asset filename: {filename!r}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached = cache_dir / filename
    if cached.is_file() and not cached.is_symlink():
        if cached.stat().st_size == expected_size and sha256_file(cached) == expected_sha256:
            return cached
        if offline:
            verify_pinned_file(cached, expected_sha256=expected_sha256, expected_size=expected_size, label=filename)
    _require(not offline, f"{filename}: missing verified asset in offline mode ({cached})")
    fd, part_name = tempfile.mkstemp(prefix=f".{filename}.", suffix=".part", dir=cache_dir)
    os.close(fd)
    partial = Path(part_name)
    try:
        with urllib.request.urlopen(url, timeout=300) as response, partial.open("wb") as sink:
            shutil.copyfileobj(response, sink)
        verify_pinned_file(partial, expected_sha256=expected_sha256, expected_size=expected_size, label=filename)
        partial.replace(cached)
        return cached
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def target_marker_env(python_version: str) -> dict[str, str]:
    _require(PYTHON_312_RE.fullmatch(python_version) is not None, f"python_version must be 3.12.x, got {python_version!r}")
    return {
        "os_name": "posix",
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_version": "3.12",
        "python_full_version": python_version,
        "implementation_version": python_version,
        "extra": "",
    }


def _parse_version_key(raw: str) -> tuple[tuple[int, ...], int, int, int, int]:
    match = VERSION_TOKEN_RE.fullmatch(raw.strip())
    _require(match is not None, f"unsupported version literal in marker: {raw!r}")
    assert match is not None
    release = tuple(int(part) for part in match.group(1).split("."))
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    pre_kind = match.group(2)
    pre_num = int(match.group(3)) if match.group(3) else 0
    post_num = int(match.group(4)) if match.group(4) else -1
    dev_num = int(match.group(5)) if match.group(5) else -1
    if pre_kind is not None:
        stage = {"a": 1, "b": 2, "rc": 3}[pre_kind]
    elif dev_num >= 0:
        stage = 0
    else:
        stage = 4
    return (release, stage, pre_num, post_num, dev_num)


def _tokenize_marker(marker: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    length = len(marker)
    while pos < length:
        if marker[pos].isspace():
            pos += 1
            continue
        match = MARKER_TOKEN_RE.match(marker, pos)
        _require(match is not None, f"invalid marker syntax near {marker[pos:pos + 24]!r}")
        assert match is not None
        kind = match.lastgroup
        assert kind is not None
        text = match.group(kind)
        if kind in {"squote", "dquote"}:
            tokens.append(("str", text[1:-1]))
        elif kind == "word":
            if text in {"and", "or", "in", "not"}:
                tokens.append((text, text))
            else:
                tokens.append(("var", text))
        else:
            tokens.append((kind, text))
        pos = match.end()
    merged: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        if tokens[idx][0] == "not" and idx + 1 < len(tokens) and tokens[idx + 1][0] == "in":
            merged.append(("op", "not in"))
            idx += 2
        elif tokens[idx][0] == "in":
            merged.append(("op", "in"))
            idx += 1
        else:
            merged.append(tokens[idx])
            idx += 1
    return merged


def _compare_marker_values(
    lhs_kind: str, lhs_val: str, op: str, rhs_kind: str, rhs_val: str, env: dict[str, str]
) -> bool:
    is_version = (lhs_kind == "var" and lhs_val in VERSION_MARKER_VARS) or (
        rhs_kind == "var" and rhs_val in VERSION_MARKER_VARS
    )
    if lhs_kind == "var":
        _require(lhs_val in env, f"unsupported marker variable: {lhs_val!r}")
        left = env[lhs_val]
    else:
        left = lhs_val
    if rhs_kind == "var":
        _require(rhs_val in env, f"unsupported marker variable: {rhs_val!r}")
        right = env[rhs_val]
    else:
        right = rhs_val

    if op == "in":
        return left in right
    if op == "not in":
        return left not in right
    if op == "===":
        return left == right
    if is_version:
        lv = _parse_version_key(left)
        rv = _parse_version_key(right)
        if op == "==":
            return lv == rv
        if op in {"!=", "<>"}:
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
        if op == "~=":
            return lv >= rv and lv[0][:-1] == rv[0][:-1]
    if op == "==":
        return left == right
    if op in {"!=", "<>"}:
        return left != right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    raise SeedInputError(f"unsupported marker operator: {op!r}")


def evaluate_marker(marker: str, env: dict[str, str]) -> bool:
    """Evaluate a PEP 508 environment marker strictly against ``env``."""

    tokens = _tokenize_marker(marker)
    _require(bool(tokens), "empty marker expression")
    cursor = [0]

    def peek() -> tuple[str, str] | None:
        return tokens[cursor[0]] if cursor[0] < len(tokens) else None

    def take(expected: str | None = None) -> tuple[str, str]:
        tok = peek()
        _require(tok is not None, f"unexpected end of marker: {marker!r}")
        assert tok is not None
        if expected is not None:
            _require(tok[0] == expected, f"expected {expected} in marker {marker!r}, got {tok!r}")
        cursor[0] += 1
        return tok

    def parse_or() -> bool:
        value = parse_and()
        while (tok := peek()) is not None and tok[0] == "or":
            take("or")
            rhs = parse_and()
            value = value or rhs
        return value

    def parse_and() -> bool:
        value = parse_atom()
        while (tok := peek()) is not None and tok[0] == "and":
            take("and")
            rhs = parse_atom()
            value = value and rhs
        return value

    def parse_atom() -> bool:
        tok = peek()
        _require(tok is not None, f"unexpected end of marker: {marker!r}")
        assert tok is not None
        if tok[0] == "lparen":
            take("lparen")
            value = parse_or()
            take("rparen")
            return value
        lhs_kind, lhs_val = take()
        _require(lhs_kind in {"var", "str"}, f"unexpected token {lhs_val!r} in marker {marker!r}")
        _, op = take("op")
        rhs_kind, rhs_val = take()
        _require(rhs_kind in {"var", "str"}, f"unexpected token {rhs_val!r} in marker {marker!r}")
        return _compare_marker_values(lhs_kind, lhs_val, op, rhs_kind, rhs_val, env)

    result = parse_or()
    _require(cursor[0] == len(tokens), f"trailing tokens in marker {marker!r}: {tokens[cursor[0]:]!r}")
    return result


def compatible_tags_arm64(python_version: str, max_macos: tuple[int, int] = (13, 0)) -> tuple[str, ...]:
    """Ordered PEP 425 tags for CPython 3.12 on macOS arm64 up to ``max_macos``."""

    _require(PYTHON_312_RE.fullmatch(python_version) is not None, f"unsupported python version {python_version!r}")
    max_major, max_minor = max_macos
    platforms: list[str] = []
    for major in range(max_major, 10, -1):
        start_minor = max_minor if major == max_major else 0
        for minor in range(start_minor, -1, -1):
            platforms.append(f"macosx_{major}_{minor}_arm64")
            platforms.append(f"macosx_{major}_{minor}_universal2")
    for minor in range(15, 3, -1):
        platforms.append(f"macosx_10_{minor}_universal2")

    tags: list[str] = []
    for plat in platforms:
        tags.append(f"cp312-cp312-{plat}")
    for plat in platforms:
        tags.append(f"cp312-abi3-{plat}")
    for py_minor in range(11, 1, -1):
        for plat in platforms:
            tags.append(f"cp3{py_minor}-abi3-{plat}")
    for plat in platforms:
        tags.append(f"cp312-none-{plat}")
    for plat in platforms:
        tags.append(f"py312-none-{plat}")
    for plat in platforms:
        tags.append(f"py3-none-{plat}")
    tags.extend(("py312-none-any", "py3-none-any"))
    return tuple(tags)


def parse_wheel_filename(filename: str) -> tuple[str, str, tuple[str, ...]]:
    _require(filename.endswith(".whl") and "/" not in filename and "\\" not in filename, f"invalid wheel filename: {filename!r}")
    parts = filename[: -len(".whl")].split("-")
    _require(len(parts) in (5, 6), f"invalid wheel filename parts: {filename!r}")
    dist = normalize_package_name(parts[0])
    version = parts[1]
    _require(bool(dist) and bool(version), f"empty name or version in wheel filename: {filename!r}")
    py_tag, abi_tag, plat_tag = parts[-3], parts[-2], parts[-1]
    tags = tuple(
        sorted(
            f"{py}-{abi}-{plat}"
            for py in py_tag.split(".")
            for abi in abi_tag.split(".")
            for plat in plat_tag.split(".")
        )
    )
    _require(all(t.count("-") == 2 for t in tags), f"malformed wheel tags in {filename!r}")
    return dist, version, tags


def _select_locked_package(
    entries: list[dict[str, Any]],
    *,
    name: str,
    version_hint: str | None,
    env: dict[str, str],
) -> dict[str, Any]:
    candidates = entries
    if version_hint is not None:
        candidates = [entry for entry in candidates if entry.get("version") == version_hint]
    matched: list[dict[str, Any]] = []
    for entry in candidates:
        marker = entry.get("marker")
        if marker is None or evaluate_marker(str(marker), env):
            matched.append(entry)
    _require(len(matched) == 1, f"uv.lock: expected 1 matching package entry for {name!r}, found {len(matched)}")
    return matched[0]


def resolve_lock_closure(
    lock_path: Path,
    *,
    python_version: str,
    target: str = TARGET,
    max_macos: tuple[int, int] = (13, 0),
    require_core_packages: bool = True,
) -> list[LockedWheel]:
    """Resolve the native macOS arm64 CPython 3.12 runtime wheel closure from ``uv.lock``."""

    _require(target in SUPPORTED_TARGETS, f"unsupported target {target!r}")
    try:
        data = tomllib.loads(Path(lock_path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise SeedInputError(f"uv.lock: cannot read {lock_path}: {error}") from error
    _require(data.get("version") == 1, f"uv.lock: unsupported version {data.get('version')!r}")
    packages = data.get("package")
    _require(isinstance(packages, list) and bool(packages), "uv.lock: missing package list")

    by_name: dict[str, list[dict[str, Any]]] = {}
    for entry in packages:
        _require(isinstance(entry, dict) and isinstance(entry.get("name"), str), "uv.lock: malformed package entry")
        by_name.setdefault(normalize_package_name(entry["name"]), []).append(entry)

    _require("mobe" in by_name and len(by_name["mobe"]) == 1, "uv.lock: expected unique root mobe package")
    root_pkg = by_name["mobe"][0]
    env = target_marker_env(python_version)

    selected: dict[str, dict[str, Any]] = {}
    visited_extras: set[tuple[str, str | None]] = set()
    queue: list[tuple[str, str | None, str | None]] = []
    for dep in root_pkg.get("dependencies", []):
        marker = dep.get("marker")
        if marker is not None and not evaluate_marker(str(marker), env):
            continue
        dep_name = normalize_package_name(str(dep["name"]))
        queue.append((dep_name, dep.get("version"), None))
        for extra_name in dep.get("extra", []):
            queue.append((dep_name, dep.get("version"), str(extra_name)))

    while queue:
        pkg_name, version_hint, extra_name = queue.pop(0)
        if (pkg_name, extra_name) in visited_extras:
            continue
        visited_extras.add((pkg_name, extra_name))
        _require(pkg_name != "mobe", "uv.lock: unexpected dependency cycle back to mobe")
        _require(pkg_name not in FORBIDDEN_HARNESS_SDKS, f"uv.lock: forbidden harness SDK in runtime closure: {pkg_name}")
        _require(pkg_name in by_name, f"uv.lock: missing package entry {pkg_name!r}")
        pkg = _select_locked_package(by_name[pkg_name], name=pkg_name, version_hint=version_hint, env=env)
        if pkg_name in selected:
            _require(
                selected[pkg_name].get("version") == pkg.get("version"),
                f"uv.lock: conflicting versions for {pkg_name}",
            )
        else:
            selected[pkg_name] = pkg
        if extra_name is None:
            deps = pkg.get("dependencies", [])
        else:
            opt_deps = pkg.get("optional-dependencies", {})
            _require(
                isinstance(opt_deps, dict) and extra_name in opt_deps,
                f"uv.lock: missing extra {extra_name!r} on {pkg_name!r}",
            )
            deps = opt_deps[extra_name]
        for dep in deps:
            marker = dep.get("marker")
            if marker is not None and not evaluate_marker(str(marker), env):
                continue
            child_name = normalize_package_name(str(dep["name"]))
            queue.append((child_name, dep.get("version"), None))
            for child_extra in dep.get("extra", []):
                queue.append((child_name, dep.get("version"), str(child_extra)))

    if require_core_packages:
        missing_core = sorted(REQUIRED_CLOSURE_PACKAGES - set(selected))
        _require(not missing_core, f"uv.lock: missing required runtime packages {missing_core}")

    compat = compatible_tags_arm64(python_version, max_macos=max_macos)
    tag_rank = {tag: idx for idx, tag in enumerate(compat)}

    resolved: list[LockedWheel] = []
    for pkg_name in sorted(selected):
        pkg = selected[pkg_name]
        source = pkg.get("source")
        _require(
            source == {"registry": PYPI_REGISTRY},
            f"uv.lock: refusing non-PyPI runtime dependency source for {pkg_name}: {source!r}",
        )
        version = pkg.get("version")
        _require(isinstance(version, str) and bool(version), f"uv.lock: missing version for {pkg_name}")
        wheels = pkg.get("wheels")
        _require(isinstance(wheels, list) and bool(wheels), f"uv.lock: no compatible wheel for {pkg_name}=={version} (sdist-only refused)")
        best: tuple[int, str, LockedWheel] | None = None
        for entry in wheels:
            _require(isinstance(entry, dict), f"uv.lock: malformed wheel entry for {pkg_name}")
            url = entry.get("url")
            raw_hash = entry.get("hash")
            size = entry.get("size")
            _require(
                isinstance(url, str) and url.startswith(PYPI_FILES_PREFIX),
                f"uv.lock: refusing non-PyPI wheel URL for {pkg_name}: {url!r}",
            )
            _require(
                isinstance(raw_hash, str) and raw_hash.startswith("sha256:") and SHA256_RE.fullmatch(raw_hash[7:]) is not None,
                f"uv.lock: invalid sha256 for {pkg_name} wheel {url!r}",
            )
            _require(_is_positive_int(size), f"uv.lock: invalid size for {pkg_name} wheel {url!r}")
            filename = url.rsplit("/", 1)[1]
            dist, wheel_ver, wheel_tags = parse_wheel_filename(filename)
            _require(dist == pkg_name, f"uv.lock: wheel {filename} does not match package {pkg_name}")
            _require(wheel_ver == version, f"uv.lock: wheel {filename} version != {version}")
            ranks = [tag_rank[tag] for tag in wheel_tags if tag in tag_rank]
            if not ranks:
                continue
            rank = min(ranks)
            candidate = LockedWheel(
                package=pkg_name,
                version=version,
                filename=filename,
                url=url,
                sha256=raw_hash[7:],
                size=size,
                tags=wheel_tags,
            )
            if best is None or (rank, filename) < (best[0], best[1]):
                best = (rank, filename, candidate)
        _require(best is not None, f"uv.lock: no compatible wheel for {pkg_name}=={version} on {target} cp312")
        assert best is not None
        resolved.append(best[2])
    return resolved


def macho_cpu_types(head: bytes) -> list[int] | None:
    """Return CPU types of a thin or fat Mach-O header, or None if not Mach-O."""

    if len(head) < 8:
        return None
    magic = head[:4]
    if magic in THIN_MAGIC_BE:
        return [struct.unpack(">I", head[4:8])[0]]
    if magic in THIN_MAGIC_LE:
        return [struct.unpack("<I", head[4:8])[0]]
    if magic == FAT_MAGIC_32:
        count = struct.unpack(">I", head[4:8])[0]
        if 0 < count < FAT_ARCH_LIMIT:
            _require(len(head) >= 8 + count * 20, "truncated 32-bit fat Mach-O header")
            return [struct.unpack(">I", head[8 + i * 20 : 12 + i * 20])[0] for i in range(count)]
    if magic == FAT_MAGIC_64:
        count = struct.unpack(">I", head[4:8])[0]
        if 0 < count < FAT_ARCH_LIMIT:
            _require(len(head) >= 8 + count * 32, "truncated 64-bit fat Mach-O header")
            return [struct.unpack(">I", head[8 + i * 32 : 12 + i * 32])[0] for i in range(count)]
    return None


def blocked_archive_kind(head: bytes) -> str | None:
    if any(head[TAR_OFFSET : TAR_OFFSET + len(magic)] == magic for magic in TAR_MAGICS):
        return "tar"
    return next((kind for pattern, kind in OTHER_ARCHIVES if pattern.match(head)), None)


def _check_nested_zip_bytes(data: bytes, *, member_name: str, container: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as nested:
            for info in nested.infolist():
                if info.is_dir():
                    continue
                if macho_cpu_types(nested.open(info).read(1024)) is not None:
                    raise SeedInputError(
                        f"{container}: blocked archive (zip with Mach-O {info.filename}) at {member_name}"
                    )
    except SeedInputError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError) as error:
        raise SeedInputError(f"{container}: blocked archive (unreadable zip) at {member_name}: {error}") from error


def inspect_wheel_archive(
    wheel_path: Path,
    *,
    expected_name: str,
    expected_version: str,
    compatible_tags: set[str],
    target_env: dict[str, str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Validate a wheel archive's metadata, tags, RECORD, Mach-O CPU types, and archive hygiene."""

    _require(wheel_path.is_file() and not wheel_path.is_symlink(), f"wheel missing: {wheel_path}")
    dist, filename_version, filename_tags = parse_wheel_filename(wheel_path.name)
    norm_expected = normalize_package_name(expected_name)
    _require(dist == norm_expected, f"{wheel_path.name}: distribution {dist!r} != {norm_expected!r}")
    _require(filename_version == expected_version, f"{wheel_path.name}: filename version {filename_version!r} != {expected_version!r}")
    _require(bool(set(filename_tags) & compatible_tags), f"{wheel_path.name}: tags {filename_tags} incompatible with arm64 cp312")

    try:
        zf = zipfile.ZipFile(wheel_path)
    except (zipfile.BadZipFile, OSError) as error:
        raise SeedInputError(f"{wheel_path.name}: unreadable wheel zip: {error}") from error

    with zf:
        infos = zf.infolist()
        seen_names: set[str] = set()
        file_bytes: dict[str, bytes] = {}
        dist_infos: set[str] = set()

        for info in infos:
            raw_name = info.filename
            if info.is_dir():
                clean = raw_name.rstrip("/")
                _require(is_safe_relative_posix_path(clean), f"{wheel_path.name}: unsafe directory path {raw_name!r}")
                continue
            _require(is_safe_relative_posix_path(raw_name), f"{wheel_path.name}: unsafe member path {raw_name!r}")
            normalized = posixpath.normpath(raw_name)
            _require(normalized == raw_name, f"{wheel_path.name}: non-canonical member path {raw_name!r}")
            _require(raw_name not in seen_names, f"{wheel_path.name}: duplicate archive member {raw_name!r}")
            seen_names.add(raw_name)

            mode_type = (info.external_attr >> 16) & 0o170000
            _require(mode_type != stat.S_IFLNK, f"{wheel_path.name}: symlink member refused: {raw_name}")
            _require(mode_type in (0, stat.S_IFREG), f"{wheel_path.name}: special file member refused: {raw_name}")

            top = raw_name.split("/", 1)[0]
            if "/" in raw_name and top.endswith(".dist-info"):
                dist_infos.add(top)

            raw = zf.read(info)
            file_bytes[raw_name] = raw

            kind = blocked_archive_kind(raw[:512])
            _require(kind is None, f"{wheel_path.name}: blocked archive ({kind}) at {raw_name}")
            if raw[:4] in ZIP_MAGIC or Path(raw_name).suffix.lower() in ZIP_SUFFIXES:
                _check_nested_zip_bytes(raw, member_name=raw_name, container=wheel_path.name)
            cpus = macho_cpu_types(raw[:4096])
            if cpus is not None:
                _require(
                    CPU_TYPE_ARM64 in cpus,
                    f"{wheel_path.name}: Mach-O {raw_name} lacks arm64 slice (cpus={[hex(c) for c in cpus]})",
                )

        _require(len(dist_infos) == 1, f"{wheel_path.name}: expected exactly one .dist-info directory, found {sorted(dist_infos)}")
        dist_info = next(iter(dist_infos))
        dist_info_stem = dist_info[: -len(".dist-info")]
        _require("-" in dist_info_stem, f"{wheel_path.name}: malformed dist-info directory {dist_info!r}")
        di_name, di_ver = dist_info_stem.rsplit("-", 1)
        _require(
            normalize_package_name(di_name) == norm_expected and di_ver == expected_version,
            f"{wheel_path.name}: dist-info {dist_info!r} does not match {norm_expected}=={expected_version}",
        )
        meta_path = f"{dist_info}/METADATA"
        wheel_hdr_path = f"{dist_info}/WHEEL"
        record_path = f"{dist_info}/RECORD"
        for required in (meta_path, wheel_hdr_path, record_path):
            _require(required in file_bytes, f"{wheel_path.name}: missing {required}")

        meta = email.parser.BytesParser().parsebytes(file_bytes[meta_path])
        meta_name = str(meta.get("Name", "")).strip()
        meta_ver = str(meta.get("Version", "")).strip()
        _require(
            normalize_package_name(meta_name) == norm_expected,
            f"{wheel_path.name}: METADATA Name {meta_name!r} != {norm_expected!r}",
        )
        _require(
            meta_ver == expected_version,
            f"{wheel_path.name}: METADATA Version {meta_ver!r} != {expected_version!r}",
        )

        active_requires: list[str] = []
        for req in meta.get_all("Requires-Dist") or []:
            req_str = str(req).strip()
            if ";" in req_str:
                spec_part, marker_part = req_str.split(";", 1)
                if not evaluate_marker(marker_part.strip(), target_env):
                    continue
            else:
                spec_part = req_str
            _require(
                REMOTE_REQ_RE.search(spec_part) is None,
                f"{wheel_path.name}: remote URL runtime dependency refused: {req_str!r}",
            )
            active_requires.append(req_str)

        wheel_hdr = email.parser.BytesParser().parsebytes(file_bytes[wheel_hdr_path])
        header_tags = tuple(sorted({str(tag).strip() for tag in (wheel_hdr.get_all("Tag") or []) if str(tag).strip()}))
        _require(
            bool(header_tags) and header_tags == filename_tags,
            f"{wheel_path.name}: WHEEL Tag headers {header_tags} do not match filename tags {filename_tags}",
        )

        try:
            record_text = file_bytes[record_path].decode("utf-8")
        except UnicodeDecodeError as error:
            raise SeedInputError(f"{wheel_path.name}: RECORD is not UTF-8: {error}") from error
        record_map: dict[str, tuple[str, str]] = {}
        for row in csv.reader(io.StringIO(record_text)):
            if not row:
                continue
            _require(len(row) == 3, f"{wheel_path.name}: malformed RECORD row {row!r}")
            entry_name, hash_spec, size_str = row
            _require(entry_name not in record_map, f"{wheel_path.name}: duplicate RECORD entry {entry_name!r}")
            record_map[entry_name] = (hash_spec, size_str)

        for member_name, raw in file_bytes.items():
            _require(member_name in record_map, f"{wheel_path.name}: member missing from RECORD: {member_name}")
            if member_name == record_path:
                continue
            hash_spec, size_str = record_map[member_name]
            if size_str:
                _require(
                    size_str.isdigit() and int(size_str) == len(raw),
                    f"{wheel_path.name}: RECORD size mismatch for {member_name}",
                )
            if hash_spec:
                _require(hash_spec.startswith("sha256="), f"{wheel_path.name}: RECORD non-sha256 hash for {member_name}")
                expected_b64 = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode("ascii")
                _require(
                    hash_spec[7:] == expected_b64,
                    f"{wheel_path.name}: RECORD digest mismatch for {member_name}",
                )

    return filename_tags, tuple(active_requires)


def validate_mobe_wheel(
    wheel_path: Path,
    *,
    source_commit: str,
    pins: dict[str, Any],
) -> MobeWheelInfo:
    """Verify the exact-source macOS arm64 mobe wheel, its tags, metadata, and GUI release manifest."""

    _require(isinstance(source_commit, str) and COMMIT_RE.fullmatch(source_commit) is not None, f"source_commit must be 40 lowercase hex: {source_commit!r}")
    _require(wheel_path.is_file() and not wheel_path.is_symlink(), f"mobe wheel missing: {wheel_path}")
    match = MOBE_WHEEL_RE.fullmatch(wheel_path.name)
    _require(
        match is not None,
        f"mobe wheel filename must match macOS arm64 cp312-abi3 or py3-none pattern: {wheel_path.name}",
    )
    assert match is not None
    version = match.group(1)
    wheel_macos = (int(match.group(3)), int(match.group(4)))
    max_macos = parse_macos_arm64_platform(pins["python"]["wheelPlatform"])
    _require(
        wheel_macos <= max_macos,
        f"mobe wheel macOS floor {wheel_macos} exceeds target {pins['python']['wheelPlatform']}",
    )

    py_ver = pins["python"]["version"]
    compat = set(compatible_tags_arm64(py_ver, max_macos=max_macos))
    target_env = target_marker_env(py_ver)
    tags, active_requires = inspect_wheel_archive(
        wheel_path,
        expected_name="mobe",
        expected_version=version,
        compatible_tags=compat,
        target_env=target_env,
    )

    with zipfile.ZipFile(wheel_path) as zf:
        names = {info.filename for info in zf.infolist() if not info.is_dir()}
        release_member = "mobe/_gui/release.json"
        _require(release_member in names, f"{wheel_path.name}: missing {release_member}")
        try:
            release = json.loads(zf.read(release_member).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SeedInputError(f"{wheel_path.name}: unreadable {release_member}: {error}") from error
        _require(isinstance(release, dict), f"{wheel_path.name}: {release_member} must be a JSON object")
        _require(
            release.get("schemaVersion") == 1 and not isinstance(release.get("schemaVersion"), bool),
            f"{wheel_path.name}: unsupported GUI release.json schemaVersion",
        )
        gui_commit = release.get("sourceCommit")
        _require(
            isinstance(gui_commit, str) and COMMIT_RE.fullmatch(gui_commit) is not None,
            f"{wheel_path.name}: GUI release.json missing valid 40-hex sourceCommit",
        )
        _require(
            gui_commit == source_commit,
            f"{wheel_path.name}: GUI release.json sourceCommit {gui_commit} != expected {source_commit}",
        )
        pkg_ver = release.get("packageVersion")
        _require(
            pkg_ver == version,
            f"{wheel_path.name}: GUI release.json packageVersion {pkg_ver!r} != wheel version {version!r}",
        )
        gui_version = release.get("guiVersion")
        source_remote = release.get("sourceRemote")
        _require(isinstance(gui_version, str) and bool(gui_version.strip()), f"{wheel_path.name}: GUI release.json missing guiVersion")
        _require(isinstance(source_remote, str) and bool(source_remote.strip()), f"{wheel_path.name}: GUI release.json missing sourceRemote")
        files_list = release.get("files")
        _require(isinstance(files_list, list) and bool(files_list), f"{wheel_path.name}: GUI release.json missing files list")

        listed_gui: set[str] = set()
        for entry in files_list:
            _require(isinstance(entry, dict), f"{wheel_path.name}: GUI release.json file entry must be object")
            rel = entry.get("path")
            digest = entry.get("sha256")
            size = entry.get("size")
            _require(isinstance(rel, str) and is_safe_relative_posix_path(rel), f"{wheel_path.name}: unsafe GUI path {rel!r}")
            _require(rel not in listed_gui, f"{wheel_path.name}: duplicate GUI file entry {rel!r}")
            _require(isinstance(digest, str) and SHA256_RE.fullmatch(digest) is not None, f"{wheel_path.name}: invalid GUI sha256 for {rel!r}")
            _require(isinstance(size, int) and not isinstance(size, bool) and size >= 0, f"{wheel_path.name}: invalid GUI size for {rel!r}")
            listed_gui.add(rel)
            member = f"mobe/_gui/{rel}"
            _require(member in names, f"{wheel_path.name}: GUI file listed in release.json missing from wheel: {member}")
            raw = zf.read(member)
            _require(len(raw) == size, f"{wheel_path.name}: GUI file size mismatch for {rel}")
            _require(hashlib.sha256(raw).hexdigest() == digest, f"{wheel_path.name}: GUI file sha256 mismatch for {rel}")

        _require("index.html" in listed_gui, f"{wheel_path.name}: GUI release.json missing index.html")
        actual_gui = {
            name[len("mobe/_gui/") :]
            for name in names
            if name.startswith("mobe/_gui/") and name != release_member
        }
        unlisted = sorted(actual_gui - listed_gui)
        _require(not unlisted, f"{wheel_path.name}: unlisted files under mobe/_gui/: {unlisted}")

    return MobeWheelInfo(
        filename=wheel_path.name,
        version=version,
        sha256=sha256_file(wheel_path),
        size=wheel_path.stat().st_size,
        source_commit=source_commit,
        gui_version=gui_version,
        source_remote=source_remote,
        tags=tags,
        requires_dist=active_requires,
    )
