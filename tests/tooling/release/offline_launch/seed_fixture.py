"""Throwaway macOS offline-seed app bundle fixtures for installer tests.

Decisions:
- Fixtures build genuine ad-hoc signed macOS .app bundles in throwaway paths
  without touching production homes, keychains or signing credentials.
- Both lightweight spy-tool seeds (to prove fail-closed pre-execution checks)
  and full stock-uv + CPython 3.12 seeds (to prove real offline install,
  persistence outside the app and subsequent upgrade compatibility) implement
  the exact offline-seed layout and inventory/wheels contracts.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[4]
INSTALL_SH = ROOT / "install.sh"
SOURCE_COMMIT = "b3ab591a0ae8be9f05a5064b7ef205f87f25b445"

SEED_MODULES = ROOT / "packaging/clients/offline_seed"
WHEELS_PY_SOURCE = (SEED_MODULES / "wheels.py").read_text(encoding="utf-8")
INVENTORY_PY_SOURCE = (SEED_MODULES / "inventory.py").read_text(encoding="utf-8")


@dataclass(frozen=True)
class SeedBundle:
    """Paths inside a throwaway signed macOS .app offline-seed fixture."""

    app_bundle: Path
    seed_dir: Path
    wheel_name: str
    spy_marker: Path | None = None


def build_test_wheel(
    dest_dir: Path,
    *,
    package: str,
    version: str,
    abi: str = "py3-none",
    platform_tag: str = "any",
    requires: tuple[str, ...] = (),
    extra_files: dict[str, bytes] | None = None,
) -> Path:
    """Write a deterministic pure-Python wheel file for offline install tests."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = f"{package}-{version}-{abi}-{platform_tag}.whl"
    out = dest_dir / name
    dist_info = f"{package}-{version}.dist-info"
    meta_lines = [
        "Metadata-Version: 2.1",
        f"Name: {package}",
        f"Version: {version}",
    ]
    for req in requires:
        meta_lines.append(f"Requires-Dist: {req}")
    files: dict[str, bytes] = {
        f"{dist_info}/METADATA": ("\n".join(meta_lines) + "\n").encode("utf-8"),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\n"
            "Generator: offline-launch-fixture\n"
            f"Root-Is-Purelib: {'true' if platform_tag == 'any' else 'false'}\n"
            f"Tag: {abi}-{platform_tag}\n"
        ).encode("utf-8"),
    }
    if extra_files:
        files.update(extra_files)
    rows: list[str] = []
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel in sorted(files):
            data = files[rel]
            info = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
            digest = base64.urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode("ascii")
            rows.append(f"{rel},sha256={digest},{len(data)}")
        rows.append(f"{dist_info}/RECORD,,")
        rec_info = zipfile.ZipInfo(f"{dist_info}/RECORD", date_time=(2026, 1, 1, 0, 0, 0))
        rec_info.compress_type = zipfile.ZIP_DEFLATED
        rec_info.external_attr = 0o644 << 16
        archive.writestr(rec_info, ("\n".join(rows) + "\n").encode("utf-8"))
    return out


def _expand_wheel_to_dir(wheel_path: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(wheel_path, "r") as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            out = target_dir / member.filename
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(archive.read(member.filename))


def _write_app_shell(app_bundle: Path) -> None:
    macos_dir = app_bundle / "Contents/MacOS"
    macos_dir.mkdir(parents=True, exist_ok=True)
    executable = macos_dir / "mobe"
    shutil.copyfile("/bin/echo", executable)
    executable.chmod(0o755)
    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>\n'
        "<key>CFBundleIdentifier</key><string>org.example.mobe.test</string>\n"
        "<key>CFBundleName</key><string>mobe</string>\n"
        "<key>CFBundleExecutable</key><string>mobe</string>\n"
        "<key>CFBundlePackageType</key><string>APPL</string>\n"
        "<key>CFBundleVersion</key><string>0.5.6</string>\n"
        "</dict></plist>\n"
    )
    (app_bundle / "Contents/Info.plist").write_text(plist, encoding="utf-8")


def seal_seed(seed_dir: Path, source_commit: str = SOURCE_COMMIT) -> str:
    """Seal manifest.json and SHA256SUMS using the seed's inventory module."""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            (
                "import pathlib, sys; "
                "seed = pathlib.Path(sys.argv[1]); "
                "sys.path.insert(0, str(seed)); "
                "import inventory; "
                "print(inventory.seal(seed, sys.argv[2]))"
            ),
            str(seed_dir),
            source_commit,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def codesign_app(app_bundle: Path) -> None:
    """Ad-hoc sign a throwaway macOS .app bundle deeply without touching keychains."""
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app_bundle)],
        capture_output=True,
        text=True,
        check=True,
    )


def create_spy_seed_bundle(
    base_dir: Path,
    *,
    app_name: str = "mobe.app",
    target: str = "aarch64-apple-darwin",
    platform_tag: str = "macosx_13_0_arm64",
    sign: bool = True,
    inventory_source: str = INVENTORY_PY_SOURCE,
    track: str = "stable",
) -> SeedBundle:
    """Create a fast signed bundle whose seed tools record any execution."""
    app_bundle = base_dir / app_name
    _write_app_shell(app_bundle)
    seed_dir = app_bundle / "Contents/Resources/offline-seed"
    (seed_dir / "python/bin").mkdir(parents=True)
    (seed_dir / "wheels").mkdir(parents=True)
    spy_marker = base_dir / "tool-executed.marker"
    spy_script = f"#!/bin/sh\necho executed >> '{spy_marker}'\nexit 99\n"
    for tool_path in (seed_dir / "uv", seed_dir / "python/bin/python3.12"):
        tool_path.write_text(spy_script, encoding="utf-8")
        tool_path.chmod(0o755)
    staging = base_dir / "wheel-staging"
    mobe_whl = build_test_wheel(
        staging,
        package="mobe",
        version="0.5.6",
        abi="cp312-abi3",
        platform_tag=platform_tag,
        extra_files={
            "mobe/__init__.py": b'__version__ = "0.5.6"\n',
            "mobe/cli.py": b"def main():\n    print('ok')\n",
            "mobe-0.5.6.dist-info/entry_points.txt": b"[console_scripts]\nmobe = mobe.cli:main\n",
        },
    )
    _expand_wheel_to_dir(mobe_whl, seed_dir / "wheels" / mobe_whl.name)
    (seed_dir / "wheels.py").write_text(WHEELS_PY_SOURCE, encoding="utf-8")
    (seed_dir / "inventory.py").write_text(inventory_source, encoding="utf-8")
    inputs = {
        "sourceCommit": SOURCE_COMMIT,
        "target": target,
        "track": track,
        "pythonVersion": "3.12.13",
        "uvVersion": "0.11.7",
        "wheel": mobe_whl.name,
    }
    (seed_dir / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n", encoding="utf-8")
    seal_seed(seed_dir)
    if sign:
        codesign_app(app_bundle)
    return SeedBundle(
        app_bundle=app_bundle,
        seed_dir=seed_dir,
        wheel_name=mobe_whl.name,
        spy_marker=spy_marker,
    )


def _copy_regular_tree(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for current, dirs, files in os.walk(src, followlinks=False):
        rel_dir = Path(current).relative_to(src)
        target_dir = dst / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for dirname in list(dirs):
            if dirname == "__pycache__":
                dirs.remove(dirname)
                continue
            candidate = Path(current) / dirname
            if candidate.is_symlink():
                dirs.remove(dirname)
                resolved = candidate.resolve()
                if resolved.is_dir():
                    _copy_regular_tree(resolved, target_dir / dirname)
        for filename in files:
            if filename.endswith(".pyc"):
                continue
            src_file = Path(current) / filename
            out_file = target_dir / filename
            if src_file.is_symlink():
                resolved = src_file.resolve()
                if not resolved.is_file():
                    continue
                shutil.copyfile(resolved, out_file)
                out_file.chmod(resolved.stat().st_mode & 0o777)
            elif src_file.is_file():
                shutil.copyfile(src_file, out_file)
                out_file.chmod(src_file.stat().st_mode & 0o777)


def create_real_seed_bundle(
    base_dir: Path,
    *,
    app_name: str = "mobe.app",
    version: str = "0.5.6",
    target: str = "aarch64-apple-darwin",
    platform_tag: str = "macosx_13_0_arm64",
    include_dep: bool = True,
    require_dep: bool = True,
    sign: bool = True,
    read_only: bool = False,
    track: str = "stable",
) -> SeedBundle:
    """Create a real ad-hoc signed bundle with stock uv and CPython 3.12."""
    uv_bin = shutil.which("uv")
    assert uv_bin, "host uv is required for offline seed tests"
    python_root = Path(sys.base_prefix).resolve()
    assert (python_root / "bin/python3.12").is_file(), f"missing python3.12 under {python_root}"
    app_bundle = base_dir / app_name
    _write_app_shell(app_bundle)
    seed_dir = app_bundle / "Contents/Resources/offline-seed"
    seed_dir.mkdir(parents=True)
    uv_dst = seed_dir / "uv"
    shutil.copyfile(Path(uv_bin).resolve(), uv_dst)
    uv_dst.chmod(0o755)
    _copy_regular_tree(python_root, seed_dir / "python")
    for path in sorted((seed_dir / "python").rglob("*"), key=lambda path: -len(path.parts)):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    (seed_dir / "wheels").mkdir(parents=True)
    staging = base_dir / "wheel-staging"
    dep_whl = build_test_wheel(
        staging,
        package="mobe_offline_dep",
        version="1.2.3",
        extra_files={"mobe_offline_dep/__init__.py": b'VALUE = "offline-dep-ok"\n'},
    )
    if include_dep:
        _expand_wheel_to_dir(dep_whl, seed_dir / "wheels" / dep_whl.name)
    mobe_requires = ("mobe-offline-dep==1.2.3",) if require_dep else ()
    mobe_whl = build_test_wheel(
        staging,
        package="mobe",
        version=version,
        abi="cp312-abi3",
        platform_tag=platform_tag,
        requires=mobe_requires,
        extra_files={
            "mobe/__init__.py": f'__version__ = "{version}"\n'.encode("utf-8"),
            "mobe/cli.py": (
                "import sys\n"
                "import mobe_offline_dep\n"
                "def main():\n"
                f"    print('{version}:' + mobe_offline_dep.VALUE)\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            ).encode("utf-8"),
            "mobe/__main__.py": b"from mobe.cli import main\nmain()\n",
            f"mobe-{version}.dist-info/entry_points.txt": b"[console_scripts]\nmobe = mobe.cli:main\n",
        },
    )
    _expand_wheel_to_dir(mobe_whl, seed_dir / "wheels" / mobe_whl.name)
    (seed_dir / "wheels.py").write_text(WHEELS_PY_SOURCE, encoding="utf-8")
    (seed_dir / "inventory.py").write_text(INVENTORY_PY_SOURCE, encoding="utf-8")
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    inputs = {
        "sourceCommit": SOURCE_COMMIT,
        "target": target,
        "track": track,
        "pythonVersion": py_ver,
        "uvVersion": "0.11.7",
        "wheel": mobe_whl.name,
    }
    (seed_dir / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n", encoding="utf-8")
    seal_seed(seed_dir)
    if sign:
        codesign_app(app_bundle)
    if read_only:
        make_tree_read_only(app_bundle)
    return SeedBundle(app_bundle=app_bundle, seed_dir=seed_dir, wheel_name=mobe_whl.name)


def make_tree_read_only(root: Path) -> None:
    """Remove write bits bottom-up to simulate a mounted read-only DMG app."""
    for current, dirs, files in os.walk(root, topdown=False, followlinks=False):
        for name in files:
            path = Path(current) / name
            mode = path.stat().st_mode
            path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        for name in dirs:
            path = Path(current) / name
            mode = path.stat().st_mode
            path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    root_mode = root.stat().st_mode
    root.chmod(root_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def make_tree_writable(root: Path) -> None:
    """Restore owner write bits top-down so throwaway cleanup succeeds."""
    if not root.exists():
        return
    root.chmod(root.stat().st_mode | stat.S_IWUSR)
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        for name in dirs:
            path = Path(current) / name
            path.chmod(path.stat().st_mode | stat.S_IWUSR)
        for name in files:
            path = Path(current) / name
            path.chmod(path.stat().st_mode | stat.S_IWUSR)


def run_local_seed_installer(
    seed_arg: str | Path,
    *,
    home: Path,
    extra_env: dict[str, str] | None = None,
    extra_args: tuple[str, ...] = (),
    deny_network: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    """Run embedded install.sh via /bin/sh -s -- --local-seed with clean throwaway env."""
    scratch = home / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    env = {
        "HOME": str(home),
        "TMPDIR": str(scratch),
        "XDG_CONFIG_HOME": str(home / "xdg-config"),
        "XDG_DATA_HOME": str(home / "xdg-data"),
        "UV_TOOL_DIR": str(home / "uv-tools"),
        "UV_TOOL_BIN_DIR": str(home / "uv-bin"),
        "UV_PYTHON_INSTALL_DIR": str(home / "uv-python"),
        "UV_INSTALL_DIR": str(home / "local-bin"),
        "PATH": "/usr/bin:/bin",
        "MOBE_TRACK": "stable",
    }
    if extra_env:
        env.update(extra_env)
    cmd = ["/bin/sh", "-s", "--", "--local-seed", str(seed_arg), *extra_args]
    if deny_network:
        cmd = [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network-outbound)",
            *cmd,
        ]
    return subprocess.run(
        cmd,
        input=INSTALL_SH.read_bytes(),
        env=env,
        capture_output=True,
        timeout=120,
    )
