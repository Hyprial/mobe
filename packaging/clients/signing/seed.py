#!/usr/bin/env python3
# Decisions:
# - Formal offline-seed precheck, re-sealing and verification for
#   packaging/clients/sign_bundle.py and packaging/clients/signing/modes.py
#   (KP-433, macOS arm64 only). Kept in its own module under
#   packaging/clients/signing/ to keep sign_bundle.py under the 1000-line limit.
# - Signing never imports bundled payload code or executes bundled seed
#   binaries. Re-sealing and verification always load the repository's
#   packaging/clients/offline_seed/inventory.py module directly and refuse any
#   inventory path inside a .app bundle.
# - Enforces regular files and directories only under Contents/Resources/
#   offline-seed/, rejects backslashes and control characters, refuses
#   Contents/Resources/runtime, refuses any unexpanded .whl regular file,
#   checks arm64 slices on thin and universal Mach-O binaries inside the seed,
#   checks macOS arm64/universal2/any platform tags on expanded wheel
#   directories, and verifies inputs.json provenance stays unchanged across
#   nested signing.
"""Offline-seed precheck, repository re-sealing and inventory verification (macOS arm64)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

SEED_DIR_NAME = "offline-seed"
TARGET = "aarch64-apple-darwin"
BOOTSTRAP_FIELDS = {"sourceCommit", "track", "installerSha256", "seedSha256", "target"}
TRACKS = frozenset({"stable", "nightly", "internal"})
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
WHEEL_PLATFORM_ARM64 = re.compile(r"^macosx_\d+_\d+_(arm64|universal2)$")
CPU_TYPE_ARM64 = 0x0100000C
FAT_ARCH_LIMIT = 30
REQUIRED_FILES = (
    "uv",
    "python/bin/python3.12",
    "inputs.json",
    "wheels.py",
    "inventory.py",
    "manifest.json",
    "SHA256SUMS",
)
REQUIRED_UNSEALED_FILES = (
    "uv",
    "python/bin/python3.12",
    "inputs.json",
    "wheels.py",
    "inventory.py",
)
REQUIRED_DIRS = ("python", "wheels")
REPO_INVENTORY_PATH = Path(__file__).resolve().parent.parent / "offline_seed" / "inventory.py"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_bootstrap_manifest(path: Path, installer: Path) -> tuple[bytes, dict[str, Any]]:
    """Read and validate the exact five-field bootstrap metadata, target, seed digest format and installer pin."""

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing regular bootstrap manifest: {path}")
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ValueError(f"unreadable bootstrap manifest: {error}") from error
    try:
        source = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid bootstrap manifest JSON: {error}") from error
    if not isinstance(source, dict) or set(source) != BOOTSTRAP_FIELDS:
        raise ValueError(f"bootstrap manifest must contain exactly {sorted(BOOTSTRAP_FIELDS)}")
    if not isinstance(source["sourceCommit"], str) or not source["sourceCommit"].strip():
        raise ValueError("bootstrap manifest sourceCommit must be a nonempty string")
    if source["track"] not in TRACKS:
        raise ValueError("bootstrap manifest track must be stable, nightly or internal")
    if source["target"] != TARGET:
        raise ValueError(f"bootstrap manifest target must be {TARGET}")
    if not isinstance(source["seedSha256"], str) or not SHA256_PATTERN.match(source["seedSha256"]):
        raise ValueError("bootstrap manifest seedSha256 must be a 64-hex lowercase SHA-256")
    if installer.is_symlink() or not installer.is_file():
        raise ValueError(f"repository installer is missing or not a regular file: {installer}")
    if source["installerSha256"] != _sha256_file(installer):
        raise ValueError("bootstrap manifest installerSha256 does not match the repository install.sh")
    return raw, source


def format_bootstrap_manifest(source: dict[str, Any]) -> bytes:
    """Serialize the exact five-field bootstrap manifest deterministically."""

    payload = {key: source[key] for key in sorted(BOOTSTRAP_FIELDS)}
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def load_inventory_module(path: Path | None = None) -> Any:
    """Load the repository offline_seed/inventory.py module; refuses bundled or missing paths."""

    target = REPO_INVENTORY_PATH if path is None else Path(path)
    if target.is_symlink() or not target.is_file():
        raise ValueError(f"missing repository offline_seed/inventory.py: {target}")
    resolved = target.resolve()
    if any(part.endswith(".app") for part in resolved.parts):
        raise ValueError(f"refusing to load bundled inventory.py from inside an app bundle: {resolved}")
    spec = importlib.util.spec_from_file_location("_mobe_repo_offline_seed_inventory", resolved)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load repository inventory.py: {resolved}")
    module = importlib.util.module_from_spec(spec)
    script_dir = str(resolved.parent)
    added = script_dir not in sys.path
    if added:
        sys.path.insert(0, script_dir)
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            try:
                sys.path.remove(script_dir)
            except ValueError:
                pass
    if not callable(getattr(module, "seal", None)) or not callable(getattr(module, "verify", None)):
        raise ValueError(f"repository inventory.py missing required seal/verify API: {resolved}")
    return module


def seed_root(app: Path) -> Path:
    """Validate and return ``<app>/Contents/Resources/offline-seed`` strictly beneath Resources."""

    contents = app / "Contents"
    resources = contents / "Resources"
    for directory in (contents, resources):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"invalid app resource directory: {directory}")
    if os.path.lexists(resources / "runtime"):
        raise ValueError(f"app contains legacy runtime directory alongside offline-seed: {resources / 'runtime'}")
    root = resources / SEED_DIR_NAME
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"missing regular offline-seed directory: {root}")
    resolved_resources = resources.resolve()
    resolved_root = root.resolve()
    if not resolved_root.is_relative_to(resolved_resources) or resolved_root == resolved_resources:
        raise ValueError(f"offline-seed escapes app Resources: {root}")
    return root


def macho_cpu_types(path: Path) -> list[int] | None:
    """Return Mach-O CPU types for ``path``, or None when not Mach-O; raises ValueError if malformed."""

    with path.open("rb") as stream:
        head = stream.read(8)
        if len(head) < 4:
            return None
        magic = head[:4]
        if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
            if len(head) < 8:
                raise ValueError(f"truncated Mach-O header: {path}")
            return [int.from_bytes(head[4:8], "little")]
        if magic in (b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"):
            if len(head) < 8:
                raise ValueError(f"truncated Mach-O header: {path}")
            return [int.from_bytes(head[4:8], "big")]
        if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            if len(head) < 8:
                return None
            count = int.from_bytes(head[4:8], "big")
            if not (0 < count < FAT_ARCH_LIMIT):
                return None
            entry_size = 20 if magic == b"\xca\xfe\xba\xbe" else 32
            body = stream.read(count * entry_size)
            if len(body) < count * entry_size:
                raise ValueError(f"truncated fat Mach-O header: {path}")
            return [int.from_bytes(body[i * entry_size : i * entry_size + 4], "big") for i in range(count)]
        return None


def _validate_wheel_platform_tag(wheel_name: str) -> None:
    if not wheel_name.endswith(".whl") or "/" in wheel_name or "\\" in wheel_name:
        raise ValueError(f"invalid expanded wheel directory name: {wheel_name}")
    parts = wheel_name[:-4].split("-")
    if len(parts) < 5:
        raise ValueError(f"malformed wheel filename: {wheel_name}")
    platform_tags = parts[-1].split(".")
    if not any(tag == "any" or WHEEL_PLATFORM_ARM64.match(tag) for tag in platform_tags):
        raise ValueError(f"unsupported wheel platform tag for {TARGET}: {wheel_name}")


def _validate_relpath(rel: str) -> None:
    if "\\" in rel or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in rel):
        raise ValueError(f"forbidden path characters in offline-seed: {rel!r}")
    parts = rel.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"forbidden path traversal in offline-seed: {rel!r}")


def validate_seed_tree(
    app: Path,
    *,
    expected_source_commit: str | None = None,
    require_sealed: bool = True,
) -> dict[str, Any]:
    """Check offline-seed structure, regular-files-only hygiene, arm64 Mach-Os, tags, and metadata."""

    root = seed_root(app)
    machos: list[str] = []
    regular_files: set[str] = set()
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in dirnames:
            path = base / name
            mode = path.lstat().st_mode
            if not stat.S_ISDIR(mode):
                raise ValueError(f"offline-seed must contain regular files and directories only: {path}")
            _validate_relpath(path.relative_to(root).as_posix())
        for name in filenames:
            path = base / name
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise ValueError(f"offline-seed must contain regular files and directories only: {path}")
            rel = path.relative_to(root).as_posix()
            _validate_relpath(rel)
            if path.suffix.lower() == ".whl":
                raise ValueError(f"unexpanded .whl archive is forbidden inside offline-seed: {rel}")
            cpu_types = macho_cpu_types(path)
            if cpu_types is not None:
                if CPU_TYPE_ARM64 not in cpu_types:
                    raise ValueError(f"offline-seed Mach-O lacks arm64 slice ({cpu_types}): {rel}")
                machos.append(rel)
            regular_files.add(rel)

    for rel_dir in REQUIRED_DIRS:
        candidate = root / rel_dir
        if candidate.is_symlink() or not candidate.is_dir():
            raise ValueError(f"offline-seed missing required directory: {rel_dir}")
    required = REQUIRED_FILES if require_sealed else REQUIRED_UNSEALED_FILES
    for rel_file in required:
        if rel_file not in regular_files:
            raise ValueError(f"offline-seed missing required regular file: {rel_file}")

    for tool_rel in ("uv", "python/bin/python3.12"):
        if tool_rel not in machos:
            raise ValueError(f"offline-seed {tool_rel} must be an arm64 Mach-O binary")

    wheels_dir = root / "wheels"
    wheel_dirs: list[str] = []
    for entry in sorted(wheels_dir.iterdir(), key=lambda item: item.name.encode("utf-8")):
        if entry.is_symlink() or not entry.is_dir():
            raise ValueError(f"offline-seed wheels/ must contain expanded .whl directories only: {entry.name}")
        _validate_wheel_platform_tag(entry.name)
        wheel_dirs.append(entry.name)
    if not wheel_dirs:
        raise ValueError("offline-seed wheels/ directory is empty")

    inputs_path = root / "inputs.json"
    try:
        inputs = json.loads(inputs_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"invalid offline-seed inputs.json: {error}") from error
    if not isinstance(inputs, dict):
        raise ValueError("offline-seed inputs.json must be a JSON object")
    if not isinstance(inputs.get("sourceCommit"), str) or not inputs["sourceCommit"].strip():
        raise ValueError("offline-seed inputs.json sourceCommit must be a nonempty string")
    if expected_source_commit is not None and inputs["sourceCommit"] != expected_source_commit:
        raise ValueError("offline-seed inputs.json sourceCommit does not match bootstrap manifest")
    if inputs.get("target") != TARGET:
        raise ValueError(f"offline-seed inputs.json target must be {TARGET}")
    if not isinstance(inputs.get("pythonVersion"), str) or not inputs["pythonVersion"].startswith("3.12."):
        raise ValueError("offline-seed inputs.json pythonVersion must be 3.12.x")
    if not isinstance(inputs.get("uvVersion"), str) or not inputs["uvVersion"].strip():
        raise ValueError("offline-seed inputs.json uvVersion must be a nonempty string")
    if inputs.get("track") not in TRACKS:
        raise ValueError("offline-seed inputs.json track must be stable, nightly or internal")
    wheel = inputs.get("wheel")
    if not isinstance(wheel, str) or wheel not in wheel_dirs:
        raise ValueError("offline-seed inputs.json wheel does not match an expanded wheel under wheels/")

    result: dict[str, Any] = {
        "root": root,
        "inputs": inputs,
        "inputsSha256": _sha256_file(inputs_path),
        "track": inputs["track"],
        "wheel": wheel,
        "wheelDirs": wheel_dirs,
        "machos": sorted(machos),
    }
    if require_sealed:
        manifest_path = root / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid offline-seed manifest.json: {error}") from error
        if not isinstance(manifest, dict):
            raise ValueError("offline-seed manifest.json must be a JSON object")
        if manifest.get("target") != TARGET:
            raise ValueError(f"offline-seed manifest.json target must be {TARGET}")
        if manifest.get("sourceCommit") != inputs["sourceCommit"]:
            raise ValueError("offline-seed manifest.json sourceCommit mismatch")
        if manifest.get("wheel") != wheel:
            raise ValueError("offline-seed manifest.json wheel mismatch")
        wheels_map = manifest.get("wheels")
        if not isinstance(wheels_map, dict) or set(wheels_map) != set(wheel_dirs):
            raise ValueError("offline-seed manifest.json wheels map does not match expanded wheels/")
        for name, digest in wheels_map.items():
            if not isinstance(digest, str) or not SHA256_PATTERN.match(digest):
                raise ValueError(f"offline-seed manifest.json invalid wheel digest for {name}")
        result["manifest"] = manifest
        result["seedSha256"] = _sha256_file(root / "SHA256SUMS")
    return result


def verify_seed(
    app: Path,
    source_commit: str,
    expected_digest: str,
    *,
    inventory_path: Path | None = None,
) -> dict[str, Any]:
    """Verify offline-seed tree hygiene and repository inventory.py integrity against ``expected_digest``."""

    if not isinstance(expected_digest, str) or not SHA256_PATTERN.match(expected_digest):
        raise ValueError("expected seedSha256 must be a 64-hex lowercase SHA-256")
    info = validate_seed_tree(app, expected_source_commit=source_commit, require_sealed=True)
    if info["seedSha256"] != expected_digest:
        raise ValueError("offline-seed SHA256SUMS digest does not match expected seedSha256")
    module = load_inventory_module(inventory_path)
    module.verify(info["root"], source_commit, expected_digest)
    return info


def seal_seed(
    app: Path,
    source_commit: str,
    *,
    expected_inputs_sha256: str,
    inventory_path: Path | None = None,
) -> dict[str, Any]:
    """Re-seal offline-seed via repository inventory.py after nested signing and verify the result."""

    info = validate_seed_tree(app, expected_source_commit=source_commit, require_sealed=False)
    if info["inputsSha256"] != expected_inputs_sha256:
        raise ValueError("offline-seed inputs.json changed after staging")
    module = load_inventory_module(inventory_path)
    final_digest = module.seal(info["root"], source_commit)
    if not isinstance(final_digest, str) or not SHA256_PATTERN.match(final_digest):
        raise ValueError(f"repository inventory.seal returned invalid SHA256SUMS digest: {final_digest!r}")
    verified = verify_seed(app, source_commit, final_digest, inventory_path=inventory_path)
    return {**verified, "finalSeedSha256": final_digest}
