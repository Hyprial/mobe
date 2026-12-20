"""Build and verify an arm64 seed before the outer application signature.

The seed wheel is built for MOBE_RELEASE_TRACK (stable when unset): the formal
signed job builds it here rather than consuming wheel-macos, so a stable-only
local build would give an internal or nightly DMG a stable seed (#1598).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import inventory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "signing"))



def run(*args: str | Path, timeout: int = 120, **kwargs) -> None:
    subprocess.run(args, check=True, timeout=timeout, **kwargs)


def wheel_for(commit: str, scratch: Path) -> tuple[Path, str]:
    track = os.environ.get("MOBE_RELEASE_TRACK") or "stable"
    if track not in {"stable", "nightly", "internal"}:
        raise ValueError(f"unsupported MOBE_RELEASE_TRACK {track!r}")
    directory = os.environ.get("MOBE_SEED_WHEEL_DIR")
    if directory:
        folder = Path(directory)
    else:
        folder = scratch / "wheel"
        env = {**os.environ, "MOBE_RELEASE_TRACK": track, "MOBE_TAILCAT_TARGET": "darwin/arm64"}
        run("bash", ROOT / "scripts/build/build-wheel.sh", folder, timeout=3600, cwd=ROOT, env=env)
    wheels = list(folder.glob("*.whl"))
    if len(wheels) != 1 or wheels[0].is_symlink() or not wheels[0].is_file():
        raise ValueError("expected one regular arm64 mobe wheel")
    wheel = wheels[0]
    version = (ROOT / "VERSION").read_text().strip()
    if track != "stable":
        version += f"+g{commit[:7]}"
    if directory:
        data = json.loads((folder / "manifest.json").read_bytes())
        with wheel.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        actual = {"filename": wheel.name, "bytes": wheel.stat().st_size, "sha256": sha}
        if (data.get("file") != actual or data.get("sourceCommit") != commit
                or data.get("track") != track or data.get("version") != version
                or data.get("target") != "darwin/arm64" or data.get("kind") != "wheel"):
            raise ValueError("macOS wheel artifact does not match the selected release")
    if not wheel.name.startswith(f"mobe-{version}-") or not wheel.name.endswith("_arm64.whl"):
        raise ValueError("unexpected mobe wheel version or platform")
    return wheel, track


def check_code(root: Path, *, sign: bool) -> None:
    from archives import is_macho_header

    native = set()
    for path in sorted(root.rglob("*"), key=lambda p: -len(p.parts)):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if not is_macho_header(stream.read(8)):
                continue
        native.add(path.relative_to(root).as_posix())
        run("/usr/bin/lipo", path, "-verify_arch", "arm64")
        if sign:
            run("/usr/bin/codesign", "--force", "--sign", "-", path)
        run("/usr/bin/codesign", "--verify", "--strict", path)
    if not {"uv", inventory.PYTHON}.issubset(native) or not any(p.startswith("wheels/mobe-") for p in native):
        raise ValueError("native uv, CPython or mobe payload is absent")


def _sources(root: Path):
    for source in (root / "wheels").rglob("*.py"):
        yield source.relative_to(root).as_posix(), source.read_bytes()
    for path in (root / "wheels").glob("lark_oapi-*.whl/lark_oapi.zip"):
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".py"):
                    yield name, archive.read(name)


def check_imports(root: Path) -> None:
    for source, contents in _sources(root):
        for node in ast.walk(ast.parse(contents, filename=source)):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                modules = [node.module]
            else:
                continue
            if any(module.partition(".")[0] in {"tkinter", "_tkinter"} for module in modules):
                raise ValueError(f"wheel requires tkinter: {source}")


def smoke_install(seed: Path) -> None:
    profile = '(version 1)(allow default)(deny network-outbound)'
    sandbox = ["/usr/bin/sandbox-exec", "-p", profile]
    with tempfile.TemporaryDirectory(prefix="mobe-seed-test-") as work:
        home = Path(work).resolve()
        env = {
            "HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(home),
            "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"),
            "XDG_CACHE_HOME": str(home / "cache"), "UV_CACHE_DIR": str(home / "uv-cache"),
            "UV_TOOL_DIR": str(home / "tools"), "UV_TOOL_BIN_DIR": str(home / "bin"),
            "UV_INSTALL_DIR": str(home / "bin"), "UV_PYTHON_INSTALL_DIR": str(home / "python"),
            "MOBE_NETWORK_ISOLATED": "1",
        }
        with (ROOT / "install.sh").open("rb") as stream:
            run(*sandbox, "/bin/sh", "-s", "--", "--local-seed", seed, cwd=home,
                env=env, stdin=stream, timeout=600)
        receipt = json.loads((home / "config/mobe/install.json").read_bytes())["install"]
        manifest = json.loads((seed / "manifest.json").read_bytes())
        if (receipt["wheel_sha256"] != manifest["wheels"][manifest["wheel"]]
                or receipt["track"] != manifest["track"]
                or receipt["tool_dir"] != env["UV_TOOL_DIR"]):
            raise ValueError("offline receipt does not match release wheel and tool root")
        python = home / "tools/mobe/bin/python"
        if not python.resolve(strict=True).is_relative_to(home):
            raise ValueError("seed interpreter is still tied to the app or system")
        run(*sandbox, python, "-I", "-B", "-c",
            "import ssl, sqlite3, ctypes, zlib, sys, mobe, lark_oapi, zipimport; from mobe.cli import main; "
            "assert isinstance(lark_oapi.__loader__, zipimport.zipimporter); "
            "assert callable(main) and not {'tkinter', '_tkinter'}.intersection(sys.modules)",
            cwd=home, env=env)
        run(*sandbox, python, "-I", "-B", "-m", "mobe.cli", "version", "--json", cwd=home, env=env)


def stage(root: Path, commit: str) -> None:
    from archives import blocking, scan_archives

    with tempfile.TemporaryDirectory(dir=root.parent) as work:
        scratch = Path(work).resolve()
        staged = scratch / "offline-seed"
        wheel, track = wheel_for(commit, scratch)
        run(sys.executable, "-B", HERE / "stage.py", "--wheel", wheel, "--out", staged,
            "--source-commit", commit, "--track", track, timeout=2400)
        for directory in sorted(staged.rglob("*"), key=lambda p: -len(p.parts)):
            if directory.is_dir() and not directory.is_symlink() and not any(directory.iterdir()):
                directory.rmdir()
        inventory._tree(staged)
        check_imports(staged)
        version = json.loads((staged / "inputs.json").read_bytes())["uvVersion"]
        if version != "0.11.7":
            raise ValueError("missing release-matched uv notices")
        shutil.copytree(HERE / f"uv-{version}", staged / "uv-licenses")
        report = scan_archives(staged)
        if blocking(report):
            raise ValueError(f"blocked seed archives: {report['withMacho']}, {report['unreadable']}, {report['otherArchives']}")
        check_code(staged, sign=True)
        digest = inventory.seal(staged, commit)
        inventory.verify(staged, commit, digest)
        if root.exists():
            shutil.rmtree(root)
        staged.rename(root)


def verify_dmg(folder: Path, commit: str, digest: str) -> None:
    images = list(folder.glob("*.dmg"))
    if len(images) != 1:
        raise ValueError("expected exactly one candidate DMG")
    image = images[0]
    print(f"DMG {image.name} bytes={image.stat().st_size}", flush=True)
    mount = Path(tempfile.mkdtemp(prefix="mobe-verify-"))
    try:
        run("/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen", "-mountpoint", mount, image)
        try:
            app = mount / "mobe.app"
            run("/usr/bin/codesign", "--verify", "--strict", "--deep", app)
            root = app / "Contents/Resources/offline-seed"
            inventory.verify(root, commit, digest)
            check_code(root, sign=False)
            smoke_install(root)
        finally:
            run("/usr/bin/hdiutil", "detach", mount)
    finally:
        mount.rmdir()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stage", "verify", "mount"))
    parser.add_argument("path", type=Path)
    parser.add_argument("commit")
    parser.add_argument("digest", nargs="?")
    args = parser.parse_args()
    if build_path := os.environ.pop("MOBE_SEED_BUILD_PATH", None):
        os.environ["PATH"] = build_path
    if args.mode == "stage":
        stage(args.path, args.commit)
    elif args.mode == "verify":
        inventory.verify(args.path, args.commit, args.digest)
    else:
        verify_dmg(args.path, args.commit, args.digest)


if __name__ == "__main__":
    main()
