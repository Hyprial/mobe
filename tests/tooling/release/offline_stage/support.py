"""Helpers and local sibling mocks for offline seed staging tests."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import stat
import struct
import sys
import tarfile
import warnings
import zipfile
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[4]
OFFLINE_SEED_DIR = ROOT / "packaging" / "clients" / "offline_seed"
PINS_PATH = OFFLINE_SEED_DIR / "inputs.json"
LOCK_PATH = ROOT / "uv.lock"

TARGET = "aarch64-apple-darwin"
COMMIT = "a" * 40
WHEEL_VERSION = "0.5.6"
MACHO_ARM64 = b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C) + b"\x00" * 24
MACHO_X86_64 = b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x01000007) + b"\x00" * 24
MACHO_UNIVERSAL2 = (
    b"\xca\xfe\xba\xbe"
    + struct.pack(">I", 2)
    + struct.pack(">IIIII", 0x01000007, 3, 4096, 16, 12)
    + struct.pack(">IIIII", 0x0100000C, 0, 8192, 16, 12)
)
MACHO_FAT_X86_ONLY = (
    b"\xca\xfe\xba\xbe"
    + struct.pack(">I", 1)
    + struct.pack(">IIIII", 0x01000007, 3, 4096, 16, 12)
)

MOCK_WHEELS_PY = '''"""Local test mock for sibling wheels.py."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path


def expand_wheel(wheel: Path, destination: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"destination already exists: {destination}")
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            if info.is_dir():
                (destination / info.filename).mkdir(parents=True, exist_ok=True)
                continue
            target = destination / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))
            unix_mode = (info.external_attr >> 16) & 0o777
            target.chmod(0o755 if unix_mode & 0o111 else 0o644)


def rebuild_wheel(expanded: Path, output: Path) -> str:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(expanded.rglob("*")):
            if path.is_file():
                archive.writestr(path.relative_to(expanded).as_posix(), path.read_bytes())
    return hashlib.sha256(output.read_bytes()).hexdigest()
'''

MOCK_INVENTORY_PY = '''"""Local test mock for sibling inventory.py."""

from __future__ import annotations

from pathlib import Path


def seal(root: Path, source_commit: str) -> str:
    raise NotImplementedError("test mock")


def verify(root: Path, source_commit: str, digest: str) -> None:
    raise NotImplementedError("test mock")
'''


def load_offline_module(name: str) -> ModuleType:
    """Load a module from ``packaging/clients/offline_seed`` with bare sibling import support."""

    seed_dir = str(OFFLINE_SEED_DIR)
    if seed_dir not in sys.path:
        sys.path.insert(0, seed_dir)
    path = OFFLINE_SEED_DIR / f"{name}.py"
    if not path.is_file():
        raise FileNotFoundError(f"missing module: {path}")
    module_name = name
    if module_name in sys.modules:
        loaded = sys.modules[module_name]
        loaded_file = getattr(loaded, "__file__", None)
        if loaded_file and Path(loaded_file).resolve() == path.resolve():
            return loaded
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"sha256={digest}"


def write_mock_helpers(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "wheels.py").write_text(MOCK_WHEELS_PY, encoding="utf-8")
    (directory / "inventory.py").write_text(MOCK_INVENTORY_PY, encoding="utf-8")
    return directory


def add_tar_member(
    archive: tarfile.TarFile,
    name: str,
    *,
    data: bytes = b"",
    mode: int = 0o644,
    kind: bytes = tarfile.REGTYPE,
    link: str = "",
) -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = mode
    info.mtime = 0
    info.linkname = link
    if kind == tarfile.REGTYPE:
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    else:
        archive.addfile(info)


def make_uv_tarball(
    path: Path,
    *,
    uv_bytes: bytes = MACHO_ARM64,
    extra: list[tuple[str, bytes, bytes, str]] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        add_tar_member(tar, "uv-aarch64-apple-darwin", kind=tarfile.DIRTYPE, mode=0o755)
        add_tar_member(tar, "uv-aarch64-apple-darwin/uv", data=uv_bytes, mode=0o755)
        add_tar_member(tar, "uv-aarch64-apple-darwin/uvx", data=MACHO_ARM64, mode=0o755)
        for name, data, kind, link in extra or []:
            add_tar_member(tar, name, data=data, kind=kind, link=link, mode=0o755 if kind == tarfile.REGTYPE else 0o777)
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


def make_pbs_tarball(
    path: Path,
    *,
    python_bytes: bytes = MACHO_ARM64,
    extra: list[tuple[str, bytes, bytes, str]] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for directory in (
            "python",
            "python/bin",
            "python/lib",
            "python/lib/python3.12",
            "python/lib/python3.12/lib-dynload",
            "python/lib/python3.12/site-packages",
            "python/include",
            "python/share",
        ):
            add_tar_member(tar, directory, kind=tarfile.DIRTYPE, mode=0o755)
        add_tar_member(tar, "python/bin/python3.12", data=python_bytes, mode=0o755)
        add_tar_member(tar, "python/bin/python3", kind=tarfile.SYMTYPE, link="python3.12", mode=0o777)
        add_tar_member(tar, "python/bin/pip3", data=b"#!/bin/sh\n", mode=0o755)
        add_tar_member(tar, "python/lib/libpython3.12.dylib", data=MACHO_ARM64, mode=0o755)
        add_tar_member(tar, "python/lib/libpython-alias.dylib", kind=tarfile.SYMTYPE, link="libpython3.12.dylib", mode=0o777)
        add_tar_member(tar, "python/lib/python3.12/os.py", data=b"NAME = 'posix'\n")
        add_tar_member(tar, "python/lib/python3.12/LICENSE.txt", data=b"PSF License\n")
        add_tar_member(tar, "python/lib/python3.12/__pycache__/os.cpython-312.pyc", data=b"stale")
        add_tar_member(tar, "python/lib/python3.12/lib-dynload/_json.cpython-312-darwin.so", data=MACHO_ARM64, mode=0o755)
        add_tar_member(tar, "python/lib/python3.12/lib-dynload/_tkinter.cpython-312-darwin.so", data=MACHO_ARM64, mode=0o755)
        add_tar_member(tar, "python/lib/python3.12/tkinter/__init__.py", data=b"TK = 1\n")
        add_tar_member(tar, "python/lib/libtcl9.0.dylib", data=MACHO_ARM64, mode=0o755)
        add_tar_member(tar, "python/lib/libtcl9tk9.0.dylib", data=MACHO_ARM64, mode=0o755)
        add_tar_member(tar, "python/lib/itcl4.3.8/libitclstub.a", data=b"!<arch>\nfake-ar")
        add_tar_member(tar, "python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz", data=b"\x1f\x8b\x08\x00fake-gz")
        add_tar_member(tar, "python/lib/python3.12/ensurepip/_bundled/pip-26.3-py3-none-any.whl", data=b"PK\x03\x04fake")
        add_tar_member(tar, "python/lib/python3.12/site-packages/pip/__init__.py", data=b"")
        add_tar_member(tar, "python/include/python3.12/Python.h", data=b"")
        add_tar_member(tar, "python/share/man/man1/python3.12.1", data=b"")
        for name, data, kind, link in extra or []:
            add_tar_member(tar, name, data=data, kind=kind, link=link, mode=0o644)
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


def make_wheel(
    directory: Path,
    name: str,
    version: str,
    files: dict[str, bytes],
    *,
    tag: str = "py3-none-any",
    wheel_tags: list[str] | None = None,
    requires_dist: list[str] | None = None,
    metadata_name: str | None = None,
    metadata_version: str | None = None,
    corrupt_record: bool = False,
    symlink_entries: dict[str, str] | None = None,
    duplicate_entry: tuple[str, bytes] | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}-{version}-{tag}.whl"
    dist_info = f"{name}-{version}.dist-info"
    entries = dict(files)
    meta_lines = [
        "Metadata-Version: 2.1",
        f"Name: {metadata_name or name}",
        f"Version: {metadata_version or version}",
    ]
    for req in requires_dist or []:
        meta_lines.append(f"Requires-Dist: {req}")
    entries[f"{dist_info}/METADATA"] = ("\n".join(meta_lines) + "\n").encode("utf-8")
    py_part, abi_part, plat_part = tag.split("-")
    expanded_tags = wheel_tags if wheel_tags is not None else [
        f"{p}-{a}-{pl}"
        for p in py_part.split(".")
        for a in abi_part.split(".")
        for pl in plat_part.split(".")
    ]
    wheel_lines = [
        "Wheel-Version: 1.0",
        "Generator: test",
        f"Root-Is-Purelib: {'true' if plat_part == 'any' else 'false'}",
    ] + [f"Tag: {item}" for item in expanded_tags]
    entries[f"{dist_info}/WHEEL"] = ("\n".join(wheel_lines) + "\n").encode("utf-8")
    record_rows = []
    for key in sorted(entries):
        data = entries[key]
        digest = "sha256=AAAA" if corrupt_record else record_hash(data)
        record_rows.append(f"{key},{digest},{len(data)}\n")
    record_rows.append(f"{dist_info}/RECORD,,\n")
    entries[f"{dist_info}/RECORD"] = "".join(record_rows).encode("utf-8")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for key in sorted(entries):
            zi = zipfile.ZipInfo(key, (2024, 1, 1, 0, 0, 0))
            zi.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(zi, entries[key])
        for sym_name, target in (symlink_entries or {}).items():
            zi = zipfile.ZipInfo(sym_name, (2024, 1, 1, 0, 0, 0))
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, target.encode("utf-8"))
        if duplicate_entry is not None:
            zi = zipfile.ZipInfo(duplicate_entry[0], (2024, 1, 1, 0, 0, 0))
            zi.external_attr = (stat.S_IFREG | 0o644) << 16
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                zf.writestr(zi, duplicate_entry[1])
    return path


def make_mobe_wheel(
    directory: Path,
    *,
    version: str = WHEEL_VERSION,
    commit: str = COMMIT,
    tag: str = "cp312-abi3-macosx_13_0_arm64",
    requires_dist: list[str] | None = None,
    extra_files: dict[str, bytes] | None = None,
    release_overrides: dict[str, object] | None = None,
    omit_release: bool = False,
    wheel_tags: list[str] | None = None,
    metadata_version: str | None = None,
) -> Path:
    index_html = b"<!doctype html><title>mobe</title>\n"
    files: dict[str, bytes] = {
        "mobe/__init__.py": b"__version__ = '0.5.6'\n",
        "mobe/_core/actors.abi3.so": MACHO_ARM64,
        "mobe/_bin/mobe-tailcat": MACHO_ARM64,
        "mobe/_gui/index.html": index_html,
        f"mobe-{version}.dist-info/licenses/LICENSE": b"Apache-2.0\n",
    }
    if not omit_release:
        release: dict[str, object] = {
            "schemaVersion": 1,
            "packageVersion": version,
            "sourceCommit": commit,
            "sourceRemote": "https://example.org/example/mobe.git",
            "guiVersion": version,
            "files": [
                {
                    "path": "index.html",
                    "sha256": sha256_bytes(index_html),
                    "size": len(index_html),
                }
            ],
        }
        if release_overrides:
            release.update(release_overrides)
        files["mobe/_gui/release.json"] = json.dumps(release, sort_keys=True).encode("utf-8")
    if extra_files:
        files.update(extra_files)
    return make_wheel(
        directory,
        "mobe",
        version,
        files,
        tag=tag,
        wheel_tags=wheel_tags,
        requires_dist=requires_dist if requires_dist is not None else ["mcp==2.0.0", "typesafe-sdk==0.7.0", "lark-oapi==1.7.3"],
        metadata_version=metadata_version,
    )


def write_synthetic_lock(path: Path, packages_toml: str) -> Path:
    text = 'version = 1\nrevision = 3\nrequires-python = ">=3.12"\n\n' + packages_toml
    path.write_text(text, encoding="utf-8")
    return path
