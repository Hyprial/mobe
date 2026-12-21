#!/usr/bin/env python3
# Decisions (KP-433; macOS DMG offline seed staging for aarch64-apple-darwin):
# - Stdlib-only CLI invoked as:
#     uv run --no-project --python 3.12 python packaging/clients/offline_seed/stage.py \
#         --wheel PATH --out PATH --source-commit SHA
# - Uses bare sibling imports (`inputs` and `wheels`) via script directory so
#   the module matches the packaging/clients/offline_seed/ contract.
# - Stages ONLY the raw seed layout: `uv`, `python/bin/python3.12` and its
#   relocatable pruned stdlib/dylibs (retaining shared libraries and
#   LICENSE.txt), expanded wheels under `wheels/<exactname.whl>/` via
#   `wheels.expand_wheel`, `inputs.json` with input provenance and exact
#   omitted PBS file records (path, size, sha256, reason), and verbatim copies
#   of sibling `wheels.py` and `inventory.py`. Signing, `manifest.json`, and
#   `SHA256SUMS` happen later.
# - `inputs.json` names the release track of the seed wheel (`--track`, default
#   stable). The sealed manifest copies it and install.sh --local-seed writes
#   it into the receipt, so an internal or nightly DMG opened on a machine
#   without the CLI keeps its own track (#1598).
# - Owner ruling (2026-12-12, KP-433): mobe does not use tkinter/Tcl/Tk.
#   Omit the entire Tcl/Tk suite (tcl*, tk*, itcl*, thread*, libtcl*, libtk*,
#   _tkinter*, tkinter, idlelib, turtledemo — including
#   `python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz` without
#   gunzip/repack) and all development static libraries (`*.a`) under `python/`,
#   recording every omitted regular file's path, size, and SHA-256 in
#   `inputs.json`. Retain shared libraries and licenses. Refuse any `.pyc` or
#   `__pycache__` in staged `python/` before and after the offline dry run.
# - Refuses any pre-existing `--out` path (file, directory, or symlink) and
#   assembles inside a temporary sibling directory swapped into place only
#   after full audit and stock-uv offline dry-run pass.
# - Rejects traversal, duplicate tar members, special files, escaping links,
#   blocked archives (including static libraries), and non-arm64 Mach-O files.
#   Internal links to retained regular files are materialized as regular copies
#   so zero symlinks or hardlinks remain in the staged output.
"""Stage the raw macOS arm64 offline-seed directory before signing and sealing."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

import inputs

HELPER_FILES = ("wheels.py", "inventory.py")
STAGED_INPUTS_NAME = "inputs.json"
UV_REL = "uv"
PYTHON_INTERPRETER_REL = "python/bin/python3.12"
FORBIDDEN_PRE_SEAL_FILES = frozenset({"manifest.json", "SHA256SUMS"})
TRACKS = frozenset({"stable", "nightly", "internal"})

PBS_TCL_TK_PATTERNS = (
    "lib/tcl*",
    "lib/tk*",
    "lib/itcl*",
    "lib/thread*",
    "lib/libtcl*",
    "lib/libtk*",
    "lib/python3.12/idlelib",
    "lib/python3.12/tkinter",
    "lib/python3.12/turtledemo",
    "lib/python3.12/lib-dynload/_tkinter*",
)
PBS_DEV_PATTERNS = (
    "include",
    "share",
    "lib/pkgconfig",
    "lib/python3.12/config-3.12-*",
)
PBS_TOOLING_PATTERNS = (
    "lib/python3.12/test",
    "lib/python3.12/ensurepip",
    "lib/python3.12/site-packages/*",
)
DRY_RUN_SPEC_RE = re.compile(r"^\s*\+\s+([A-Za-z0-9._-]+)(?:==([^\s]+)|\s+@\s+(file://\S+))$")


class StageError(RuntimeError):
    """Raised when offline-seed staging refuses inputs, layout, audit, or dry-run."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise StageError(message)


def _normalize_tar_path(name: str) -> str:
    stripped = name.rstrip("/")
    while stripped.startswith("./"):
        stripped = stripped[2:]
    _require(inputs.is_safe_relative_posix_path(stripped), f"unsafe tar member path: {name!r}")
    normalized = posixpath.normpath(stripped)
    _require(normalized == stripped, f"non-canonical tar member path: {name!r}")
    return normalized


def _resolve_tar_link(member_path: str, linkname: str, *, is_hardlink: bool, root_prefix: str) -> str:
    _require(bool(linkname) and "\\" not in linkname, f"unsafe link target for {member_path!r}: {linkname!r}")
    _require(
        not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in linkname),
        f"control char in link target for {member_path!r}",
    )
    if is_hardlink:
        target = _normalize_tar_path(linkname)
    else:
        _require(not linkname.startswith("/"), f"escaping absolute symlink at {member_path!r} -> {linkname!r}")
        parent = posixpath.dirname(member_path)
        joined = posixpath.normpath(posixpath.join(parent, linkname))
        _require(
            joined != "." and not joined.startswith("../") and joined != "..",
            f"escaping symlink at {member_path!r} -> {linkname!r}",
        )
        target = joined
    _require(
        target == root_prefix or target.startswith(f"{root_prefix}/"),
        f"escaping link outside {root_prefix}/ at {member_path!r} -> {linkname!r}",
    )
    return target


def _matches_any(parts: tuple[str, ...], patterns: tuple[str, ...]) -> bool:
    for depth in range(1, len(parts) + 1):
        prefix = "/".join(parts[:depth])
        if any(fnmatch.fnmatchcase(prefix, pattern) for pattern in patterns):
            return True
    return False


def _pbs_omit_reason(relative: str) -> str | None:
    parts = PurePosixPath(relative).parts
    if relative.endswith(".a"):
        return "static-library"
    if "__pycache__" in parts or relative.endswith((".pyc", ".pyo")):
        return "pycache"
    if _matches_any(parts, PBS_TCL_TK_PATTERNS):
        return "tcl-tk"
    if parts and parts[0] == "bin" and relative != "bin/python3.12" and len(parts) > 1:
        return "bin-helper"
    if _matches_any(parts, PBS_DEV_PATTERNS):
        return "dev-files"
    if _matches_any(parts, PBS_TOOLING_PATTERNS):
        return "bundled-tooling"
    return None


def extract_uv(archive: Path, destination: Path, uv_pin: dict[str, Any]) -> dict[str, Any]:
    """Validate the uv tarball and extract the pinned arm64 ``uv`` binary."""

    expected_member = uv_pin["archiveMember"]
    root_prefix = expected_member.split("/", 1)[0]
    try:
        tf = tarfile.open(archive, mode="r:gz")
    except (tarfile.TarError, OSError) as error:
        raise StageError(f"cannot open uv archive {archive}: {error}") from error

    with tf:
        members = tf.getmembers()
        seen: set[str] = set()
        uv_member: tarfile.TarInfo | None = None
        for member in members:
            norm = _normalize_tar_path(member.name)
            _require(norm not in seen, f"duplicate member in uv archive: {norm}")
            seen.add(norm)
            _require(
                norm == root_prefix or norm.startswith(f"{root_prefix}/"),
                f"unexpected member outside {root_prefix}/ in uv archive: {norm}",
            )
            _require(
                member.isfile() or member.isdir() or member.issym() or member.islnk(),
                f"special file in uv archive refused: {norm}",
            )
            if member.issym() or member.islnk():
                _resolve_tar_link(norm, member.linkname, is_hardlink=member.islnk(), root_prefix=root_prefix)
            if norm == expected_member:
                uv_member = member

        _require(uv_member is not None and uv_member.isfile(), f"uv archive missing regular member {expected_member}")
        assert uv_member is not None
        stream = tf.extractfile(uv_member)
        _require(stream is not None, f"unreadable uv member {expected_member}")
        assert stream is not None
        with stream:
            raw = stream.read()

    cpus = inputs.macho_cpu_types(raw[:4096])
    _require(
        cpus is not None and inputs.CPU_TYPE_ARM64 in cpus,
        f"staged uv binary is not an arm64 Mach-O (cpus={cpus!r})",
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    destination.chmod(0o755)
    return {"sha256": inputs.sha256_file(destination), "size": len(raw)}


def extract_python(archive: Path, destination: Path) -> list[dict[str, Any]]:
    """Validate PBS tarball, materialize internal retained links, omit Tcl/Tk & static .a, return omitted records."""

    try:
        tf = tarfile.open(archive, mode="r:gz")
    except (tarfile.TarError, OSError) as error:
        raise StageError(f"cannot open python archive {archive}: {error}") from error

    omitted: list[dict[str, Any]] = []
    with tf:
        members = tf.getmembers()
        by_path: dict[str, tarfile.TarInfo] = {}
        ordered: list[tuple[str, tarfile.TarInfo]] = []
        link_targets: dict[str, str] = {}

        for member in members:
            norm = _normalize_tar_path(member.name)
            _require(norm not in by_path, f"duplicate member in python archive: {norm}")
            _require(norm == "python" or norm.startswith("python/"), f"unexpected member outside python/: {norm}")
            _require(
                member.isfile() or member.isdir() or member.issym() or member.islnk(),
                f"special file in python archive refused: {norm}",
            )
            by_path[norm] = member
            ordered.append((norm, member))
            if member.issym() or member.islnk():
                link_targets[norm] = _resolve_tar_link(
                    norm, member.linkname, is_hardlink=member.islnk(), root_prefix="python"
                )

        def resolve_final_regular(start: str) -> tarfile.TarInfo:
            current = start
            trail: set[str] = set()
            while current in link_targets:
                _require(current not in trail, f"link cycle in python archive at {start}")
                trail.add(current)
                current = link_targets[current]
            target_member = by_path.get(current)
            _require(
                target_member is not None and target_member.isfile(),
                f"link {start} does not resolve to an internal regular file ({current})",
            )
            assert target_member is not None
            return target_member

        destination.mkdir(parents=True, exist_ok=True)
        for norm, member in ordered:
            if norm == "python":
                continue
            relative = norm[len("python/") :]
            omit_reason = _pbs_omit_reason(relative)
            if omit_reason is not None:
                if member.isfile():
                    stream = tf.extractfile(member)
                    _require(stream is not None, f"unreadable omitted member {member.name}")
                    assert stream is not None
                    digest = hashlib.sha256()
                    size = 0
                    with stream:
                        for chunk in iter(lambda: stream.read(1 << 20), b""):
                            digest.update(chunk)
                            size += len(chunk)
                    omitted.append(
                        {
                            "path": norm,
                            "reason": omit_reason,
                            "sha256": digest.hexdigest(),
                            "size": size,
                        }
                    )
                continue
            out_path = destination / relative
            if member.isdir():
                out_path.mkdir(parents=True, exist_ok=True)
                continue
            source_member = resolve_final_regular(norm) if (member.issym() or member.islnk()) else member
            stream = tf.extractfile(source_member)
            _require(stream is not None, f"unreadable python archive member {source_member.name}")
            assert stream is not None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with stream, out_path.open("wb") as sink:
                shutil.copyfileobj(stream, sink)
            out_path.chmod(0o755 if source_member.mode & 0o111 else 0o644)

    (destination / "lib" / "python3.12" / "site-packages").mkdir(parents=True, exist_ok=True)
    interpreter = destination / "bin" / "python3.12"
    _require(interpreter.is_file() and not interpreter.is_symlink(), "python archive missing regular bin/python3.12")
    cpus = inputs.macho_cpu_types(interpreter.read_bytes()[:4096])
    _require(
        cpus is not None and inputs.CPU_TYPE_ARM64 in cpus,
        f"staged python3.12 is not an arm64 Mach-O (cpus={cpus!r})",
    )
    omitted.sort(key=lambda row: row["path"])
    return omitted


def audit_staged_tree(root: Path) -> None:
    """Enforce regular-files-only, no links, no blocked archives, arm64 Mach-O, and clean modes."""

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for name in dirnames:
            dpath = current / name
            rel = dpath.relative_to(root).as_posix()
            _require(inputs.is_safe_relative_posix_path(rel), f"unsafe staged directory path: {rel!r}")
            _require(
                not (rel.startswith("python/") and name == "__pycache__"),
                f"bytecode directory written inside staged python tree: {rel}",
            )
            dstat = dpath.lstat()
            _require(not stat.S_ISLNK(dstat.st_mode), f"symlink retained in staged tree: {rel}")
            _require(stat.S_ISDIR(dstat.st_mode), f"special directory entry in staged tree: {rel}")
            dpath.chmod(0o755)
        for name in filenames:
            fpath = current / name
            rel = fpath.relative_to(root).as_posix()
            _require(inputs.is_safe_relative_posix_path(rel), f"unsafe staged file path: {rel!r}")
            _require(
                not (rel.startswith("python/") and fpath.suffix in {".pyc", ".pyo"}),
                f"bytecode file written inside staged python tree: {rel}",
            )
            _require(rel not in FORBIDDEN_PRE_SEAL_FILES, f"unexpected seal artifact in raw staging: {rel}")
            fstat = fpath.lstat()
            _require(not stat.S_ISLNK(fstat.st_mode), f"symlink retained in staged tree: {rel}")
            _require(stat.S_ISREG(fstat.st_mode), f"special file in staged tree: {rel}")
            _require(fstat.st_nlink == 1, f"hardlink retained in staged tree: {rel} (nlink={fstat.st_nlink})")
            fpath.chmod(0o755 if fstat.st_mode & 0o111 else 0o644)

            with fpath.open("rb") as stream:
                head = stream.read(4096)
            kind = inputs.blocked_archive_kind(head[:512])
            _require(kind is None, f"blocked archive ({kind}) in staged tree: {rel}")
            if head[:4] in inputs.ZIP_MAGIC or fpath.suffix.lower() in inputs.ZIP_SUFFIXES:
                inputs._check_nested_zip_bytes(fpath.read_bytes(), member_name=rel, container="staged-tree")
            cpus = inputs.macho_cpu_types(head)
            if cpus is not None:
                _require(
                    inputs.CPU_TYPE_ARM64 in cpus,
                    f"non-arm64 Mach-O in staged tree: {rel} (cpus={[hex(c) for c in cpus]})",
                )


def _load_wheels_helper(helpers_dir: Path) -> Any:
    wheels_path = helpers_dir / "wheels.py"
    _require(
        wheels_path.exists() and not wheels_path.is_symlink() and wheels_path.is_file(),
        f"missing sibling helper wheels.py at {wheels_path}",
    )
    if helpers_dir.resolve() == Path(__file__).resolve().parent:
        import wheels as sibling_wheels

        return sibling_wheels
    spec = importlib.util.spec_from_file_location("_offline_seed_wheels_helper", wheels_path)
    _require(spec is not None and spec.loader is not None, f"cannot load wheels helper: {wheels_path}")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_offline_uv_dry_run(
    *,
    uv_bin: Path,
    python_bin: Path,
    find_links_dir: Path,
    mobe_wheel: Path,
    expected_packages: dict[str, str],
    uv_version: str,
    python_version: str,
) -> dict[str, Any]:
    """Prove stock staged ``uv`` resolves the exact closure offline against staged CPython 3.12."""

    with tempfile.TemporaryDirectory(prefix="mobe-seed-dryrun-") as td:
        work = Path(td)
        priv_home = work / "home"
        priv_home.mkdir(mode=0o700)
        priv_cache = work / "uv-cache"
        dry_target = work / "target"
        env = {
            "HOME": str(priv_home),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(work),
            "PYTHONDONTWRITEBYTECODE": "1",
            "UV_CACHE_DIR": str(priv_cache),
            "UV_NO_CONFIG": "1",
            "UV_OFFLINE": "1",
            "UV_NO_PYTHON_DOWNLOADS": "1",
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
        }

        ver_uv = subprocess.run(
            [str(uv_bin), "--version"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        _require(
            ver_uv.returncode == 0 and ver_uv.stdout.strip().startswith(f"uv {uv_version}"),
            f"staged uv --version failed: rc={ver_uv.returncode} out={ver_uv.stdout!r} err={ver_uv.stderr!r}",
        )

        ver_py = subprocess.run(
            [str(python_bin), "-I", "-B", "-S", "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        _require(
            ver_py.returncode == 0 and ver_py.stdout.strip() == python_version,
            f"staged python3.12 version check failed: rc={ver_py.returncode} out={ver_py.stdout!r} err={ver_py.stderr!r}",
        )

        cmd = [
            str(uv_bin),
            "pip",
            "install",
            "--dry-run",
            "--offline",
            "--no-index",
            "--no-config",
            "--no-python-downloads",
            "--no-build-isolation",
            "--only-binary",
            ":all:",
            "--no-cache",
            "--find-links",
            str(find_links_dir),
            "--python",
            str(python_bin),
            "--target",
            str(dry_target),
            str(mobe_wheel),
        ]
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180, check=False)
        _require(
            result.returncode == 0,
            f"dry offline uv resolution failed ({result.returncode}):\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}",
        )

        resolved: dict[str, str] = {}
        for line in (result.stdout + "\n" + result.stderr).splitlines():
            match = DRY_RUN_SPEC_RE.match(line)
            if match is None:
                continue
            pkg_name = inputs.normalize_package_name(match.group(1))
            if match.group(2) is not None:
                resolved[pkg_name] = match.group(2)
            else:
                file_url = match.group(3)
                parsed_path = Path(unquote(urlsplit(file_url).path)).resolve()
                _require(
                    pkg_name == "mobe" and parsed_path == mobe_wheel.resolve(),
                    f"dry offline uv resolved unexpected direct URL for {pkg_name}: {file_url}",
                )
                resolved[pkg_name] = expected_packages["mobe"]

        _require(
            set(resolved) == set(expected_packages),
            f"dry offline uv package mismatch: extra={sorted(set(resolved) - set(expected_packages))}, missing={sorted(set(expected_packages) - set(resolved))}",
        )
        version_mismatches = [
            f"{pkg}: {resolved[pkg]} != {expected_packages[pkg]}"
            for pkg in sorted(expected_packages)
            if resolved[pkg] != expected_packages[pkg]
        ]
        _require(not version_mismatches, f"dry offline uv version mismatches: {version_mismatches[:10]}")
        return {
            "ok": True,
            "resolvedCount": len(resolved),
            "uvVersion": ver_uv.stdout.strip(),
            "pythonVersion": ver_py.stdout.strip(),
        }


def stage(
    *,
    wheel: Path,
    out: Path,
    source_commit: str,
    track: str = "stable",
    target: str = inputs.TARGET,
    pins_path: Path = inputs.DEFAULT_PINS_PATH,
    lock_path: Path = inputs.DEFAULT_LOCK_PATH,
    cache_dir: Path | None = None,
    uv_archive: Path | None = None,
    python_archive: Path | None = None,
    wheels_dir: Path | None = None,
    helpers_dir: Path | None = None,
    offline: bool = False,
    require_core_packages: bool = True,
    dry_run_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Stage raw macOS arm64 offline-seed tree into ``out`` and return ``inputs.json``."""

    _require(track in TRACKS, f"unsupported track {track!r}; use one of {sorted(TRACKS)}")
    _require(target in inputs.SUPPORTED_TARGETS, f"unsupported target {target!r}; only {inputs.TARGET} is supported")
    out_path = Path(out).absolute()
    _require(not out_path.exists() and not out_path.is_symlink(), f"output path already exists: {out_path}")

    resolved_helpers = Path(helpers_dir).resolve() if helpers_dir is not None else Path(__file__).resolve().parent
    for helper_name in HELPER_FILES:
        helper_path = resolved_helpers / helper_name
        _require(
            helper_path.exists() and not helper_path.is_symlink() and helper_path.is_file(),
            f"missing sibling helper {helper_name} at {helper_path}",
        )
    wheels_helper = _load_wheels_helper(resolved_helpers)

    try:
        pins = inputs.load_pins(pins_path)
        _require(pins["target"] == target, f"pins target {pins['target']!r} != {target!r}")
        mobe_wheel = Path(wheel).resolve()
        mobe_info = inputs.validate_mobe_wheel(mobe_wheel, source_commit=source_commit, pins=pins)

        max_macos = inputs.parse_macos_arm64_platform(pins["python"]["wheelPlatform"])
        py_ver = pins["python"]["version"]
        uv_ver = pins["uv"]["version"]
        locked_wheels = inputs.resolve_lock_closure(
            lock_path,
            python_version=py_ver,
            target=target,
            max_macos=max_macos,
            require_core_packages=require_core_packages,
        )

        effective_cache = Path(cache_dir) if cache_dir is not None else inputs.DEFAULT_CACHE_DIR
        uv_filename = f"uv-{uv_ver}-{target}.tar.gz"
        uv_tar = inputs.fetch_pinned_asset(
            pins["uv"]["url"],
            expected_sha256=pins["uv"]["sha256"],
            expected_size=pins["uv"]["size"],
            cache_dir=effective_cache / "downloads",
            filename=uv_filename,
            local_path=uv_archive,
            offline=offline,
        )
        pbs_filename = pins["python"]["url"].rsplit("/", 1)[1].replace("%2B", "+")
        pbs_tar = inputs.fetch_pinned_asset(
            pins["python"]["url"],
            expected_sha256=pins["python"]["sha256"],
            expected_size=pins["python"]["size"],
            cache_dir=effective_cache / "downloads",
            filename=pbs_filename,
            local_path=python_archive,
            offline=offline,
        )

        compat_tags = set(inputs.compatible_tags_arm64(py_ver, max_macos=max_macos))
        target_env = inputs.target_marker_env(py_ver)
        fetched_wheels: list[tuple[inputs.LockedWheel, Path]] = []
        for item in locked_wheels:
            local_wheel = Path(wheels_dir) / item.filename if wheels_dir is not None else None
            wheel_file = inputs.fetch_pinned_asset(
                item.url,
                expected_sha256=item.sha256,
                expected_size=item.size,
                cache_dir=effective_cache / "wheels",
                filename=item.filename,
                local_path=local_wheel,
                offline=offline,
            )
            inputs.inspect_wheel_archive(
                wheel_file,
                expected_name=item.package,
                expected_version=item.version,
                compatible_tags=compat_tags,
                target_env=target_env,
            )
            fetched_wheels.append((item, wheel_file))
    except inputs.SeedInputError as error:
        raise StageError(str(error)) from error

    out_path.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{out_path.name}.staging-", dir=out_path.parent))
    find_links_scratch = Path(tempfile.mkdtemp(prefix="mobe-seed-findlinks-"))
    try:
        uv_facts = extract_uv(uv_tar, staging / UV_REL, pins["uv"])
        omitted_python = extract_python(pbs_tar, staging / "python")

        wheels_root = staging / "wheels"
        wheels_root.mkdir(mode=0o755)
        all_wheel_paths: list[Path] = [mobe_wheel, *(path for _, path in fetched_wheels)]
        seen_wheel_names: set[str] = set()
        for wheel_file in all_wheel_paths:
            _require(wheel_file.name not in seen_wheel_names, f"duplicate wheel filename: {wheel_file.name}")
            seen_wheel_names.add(wheel_file.name)
            dest = wheels_root / wheel_file.name
            _require(not dest.exists() and not dest.is_symlink(), f"expanded wheel destination exists: {dest}")
            wheels_helper.expand_wheel(wheel_file, dest)
            dry_run_wheel = find_links_scratch / wheel_file.name
            if wheel_file.name.startswith("lark_oapi-"):
                compact = Path(__file__).resolve().parents[1] / "compact_runtime.py"
                env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
                result = subprocess.run(
                    [sys.executable, "-B", "-S", str(compact), str(dest)],
                    env={**env, "PYTHONHASHSEED": "0"}, capture_output=True, text=True, check=False,
                )
                _require(result.returncode == 0, f"Lark ZIP staging failed: {result.stderr[-1000:]}")
                wheels_helper.rebuild_wheel(dest, dry_run_wheel)
            else:
                shutil.copy2(wheel_file, dry_run_wheel)

        for helper_name in HELPER_FILES:
            target_helper = staging / helper_name
            shutil.copyfile(resolved_helpers / helper_name, target_helper)
            target_helper.chmod(0o644)

        wheel_provenance = [
            {
                "name": mobe_info.filename,
                "package": "mobe",
                "version": mobe_info.version,
                "origin": "local-wheel",
                "size": mobe_info.size,
                "sha256": mobe_info.sha256,
                "tags": list(mobe_info.tags),
            }
        ]
        for item, _ in fetched_wheels:
            wheel_provenance.append(
                {
                    "name": item.filename,
                    "package": item.package,
                    "version": item.version,
                    "origin": item.url,
                    "size": item.size,
                    "sha256": item.sha256,
                    "tags": list(item.tags),
                }
            )
        wheel_provenance.sort(key=lambda row: row["name"])

        staged_inputs: dict[str, Any] = {
            "version": 1,
            "target": target,
            "sourceCommit": source_commit,
            "track": track,
            "pythonVersion": py_ver,
            "uvVersion": uv_ver,
            "wheel": mobe_info.filename,
            "provenance": {
                "uv": {
                    "name": uv_filename,
                    "version": uv_ver,
                    "origin": pins["uv"]["url"],
                    "archiveSize": pins["uv"]["size"],
                    "archiveSha256": pins["uv"]["sha256"],
                    "binarySize": uv_facts["size"],
                    "binarySha256": uv_facts["sha256"],
                },
                "python": {
                    "name": pbs_filename,
                    "version": py_ver,
                    "pbsTag": pins["python"]["pbsTag"],
                    "origin": pins["python"]["url"],
                    "size": pins["python"]["size"],
                    "sha256": pins["python"]["sha256"],
                    "wheelPlatform": pins["python"]["wheelPlatform"],
                    "pythonPlatform": pins["python"]["pythonPlatform"],
                    "omitted": omitted_python,
                },
                "mobeWheel": {
                    "name": mobe_info.filename,
                    "version": mobe_info.version,
                    "size": mobe_info.size,
                    "sha256": mobe_info.sha256,
                    "sourceCommit": mobe_info.source_commit,
                    "guiVersion": mobe_info.gui_version,
                    "sourceRemote": mobe_info.source_remote,
                    "tags": list(mobe_info.tags),
                },
                "wheels": wheel_provenance,
            },
        }
        inputs_text = json.dumps(staged_inputs, indent=2, sort_keys=True) + "\n"
        for leak in (str(staging), str(out_path), str(mobe_wheel.parent), str(find_links_scratch)):
            _require(leak not in inputs_text, f"build path leaked into staged inputs.json: {leak}")
        staged_inputs_path = staging / STAGED_INPUTS_NAME
        staged_inputs_path.write_text(inputs_text, encoding="utf-8")
        staged_inputs_path.chmod(0o644)

        audit_staged_tree(staging)

        expected_packages = {"mobe": mobe_info.version, **{item.package: item.version for item, _ in fetched_wheels}}
        runner = dry_run_runner or verify_offline_uv_dry_run
        dry_run_report = runner(
            uv_bin=staging / UV_REL,
            python_bin=staging / PYTHON_INTERPRETER_REL,
            find_links_dir=find_links_scratch,
            mobe_wheel=find_links_scratch / mobe_info.filename,
            expected_packages=expected_packages,
            uv_version=uv_ver,
            python_version=py_ver,
        )
        _require(
            isinstance(dry_run_report, dict) and dry_run_report.get("ok") is True,
            f"dry offline uv verification failed: {dry_run_report!r}",
        )

        audit_staged_tree(staging)
        _require(not out_path.exists() and not out_path.is_symlink(), f"output path appeared during staging: {out_path}")
        staging.rename(out_path)
        return staged_inputs
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(find_links_scratch, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage the raw macOS arm64 offline seed directory.")
    parser.add_argument("--wheel", type=Path, required=True, help="path to the built mobe arm64 wheel")
    parser.add_argument("--out", type=Path, required=True, help="output offline-seed directory (must not exist)")
    parser.add_argument("--source-commit", required=True, help="40-char lowercase hex git commit SHA")
    parser.add_argument("--track", default="stable", choices=sorted(TRACKS), help="release track of the seed wheel")
    parser.add_argument("--target", default=inputs.TARGET, help="target triple (only aarch64-apple-darwin supported)")
    parser.add_argument("--pins", type=Path, default=inputs.DEFAULT_PINS_PATH, help="path to inputs.json pin file")
    parser.add_argument("--lock", type=Path, default=inputs.DEFAULT_LOCK_PATH, help="path to uv.lock")
    parser.add_argument("--cache-dir", type=Path, help="download cache directory")
    parser.add_argument("--uv-archive", type=Path, help="local verified copy of the pinned uv archive")
    parser.add_argument("--python-archive", type=Path, help="local verified copy of the pinned PBS archive")
    parser.add_argument("--wheels-dir", type=Path, help="local directory holding verified dependency wheels")
    parser.add_argument("--helpers-dir", type=Path, help="directory containing sibling wheels.py and inventory.py")
    parser.add_argument("--offline", action="store_true", help="refuse any network download during staging")
    args = parser.parse_args(argv)
    try:
        staged = stage(
            wheel=args.wheel,
            out=args.out,
            source_commit=args.source_commit,
            track=args.track,
            target=args.target,
            pins_path=args.pins,
            lock_path=args.lock,
            cache_dir=args.cache_dir,
            uv_archive=args.uv_archive,
            python_archive=args.python_archive,
            wheels_dir=args.wheels_dir,
            helpers_dir=args.helpers_dir,
            offline=args.offline,
        )
    except (StageError, inputs.SeedInputError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(args.out),
                "target": staged["target"],
                "sourceCommit": staged["sourceCommit"],
                "track": staged["track"],
                "pythonVersion": staged["pythonVersion"],
                "uvVersion": staged["uvVersion"],
                "wheel": staged["wheel"],
                "wheelsCount": len(staged["provenance"]["wheels"]),
                "dryRun": {"ok": True, "resolvedCount": len(staged["provenance"]["wheels"])},
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
