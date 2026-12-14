"""Compact verified desktop dependencies in a disposable staging directory.

Only the pure-Python Lark tree is eligible for zipimport. Keep dist-info, license
texts and native files on disk. A plain relative .pth works with python -I.
Compile with the same hash mode as stage_runtime, but put bytecode beside source
inside the ZIP, where zipimport looks for it. Run under PYTHONHASHSEED=0.
Use stored entries so NSIS and the DMG compressor can compress the entire SDK.
"""

from __future__ import annotations

import argparse
import base64
import compileall
import csv
import hashlib
import py_compile
import shutil
import sys
import zipfile
from pathlib import Path

WINDOWS_EXAMPLES = (
    "win32/Demos", "win32/test", "win32com/test", "win32com/demos",
    "pythonwin/pywin/Demos", "jsonschema/tests", "jsonschema/benchmarks",
    "colorama/tests", "referencing/tests", "adodbapi/test", "adodbapi/examples",
    "isapi/samples",
)
SAMPLE_SUFFIXES = {
    ".py", ".pyw", ".pyi", ".bmp", ".ico", ".h", ".rc", ".idl", ".vbs", ".sct",
    ".js", ".xsl", ".json",
}


def _record_entry(site: Path, path: Path) -> list[str]:
    digest = hashlib.sha256(path.read_bytes()).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return [path.relative_to(site).as_posix(), f"sha256={encoded}", str(path.stat().st_size)]


def _rewrite_record(record: Path, prefixes: tuple[str, ...], added: tuple[Path, ...] = ()) -> None:
    with record.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.reader(stream))
    directories = tuple(name for name in prefixes if name.endswith("/"))
    kept = [row for row in rows if row[0] not in prefixes and not row[0].startswith(directories)]
    if len(kept) == len(rows):
        if added:
            raise ValueError(f"missing package in {record}")
        return
    if any(record.with_suffix(ext).exists() for ext in (".jws", ".p7s")):
        raise ValueError(f"cannot change a signed wheel RECORD: {record}")
    kept.extend(_record_entry(record.parent.parent, path) for path in added)
    with record.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(kept)


def _shorten_notices(site: Path) -> None:
    """Remove repeated Go module names in the Windows installation only."""
    for info in site.glob("mobe-*.dist-info"):
        legal = info / "licenses/packaging/legal/wheel"
        index = legal / "third-party-notices.md"
        metadata = info / "METADATA"
        moves = {}
        for path in sorted((legal / "third-party/go").glob("*/*")):
            prefix = path.parent.name + "__"
            if path.name.startswith(prefix):
                target = path.with_name(path.name.removeprefix(prefix))
                if not path.is_file() or path.is_symlink() or target.exists() or target.is_symlink():
                    raise ValueError(f"unsafe or conflicting license path: {path}")
                moves[path] = target
        if not moves:
            continue
        for catalog in (index, metadata):
            data = catalog.read_bytes()
            for source, target in moves.items():
                before = source.relative_to(legal).as_posix().encode()
                after = target.relative_to(legal).as_posix().encode()
                if before not in data:
                    raise ValueError(f"unlisted license in {catalog}: {before!r}")
                data = data.replace(before, after)
            catalog.write_bytes(data)
        for source, target in moves.items():
            source.rename(target)
        replaced = tuple(p.relative_to(site).as_posix() for p in (*moves, index, metadata))
        _rewrite_record(info / "RECORD", replaced, (*moves.values(), index, metadata))


def _prune_examples(site: Path) -> None:
    """Also drop stale RECORD entries for the console wrappers removed by install()."""
    removed = [name for name in ("bin/", "Scripts/") if not (site / name).exists()]
    for name in WINDOWS_EXAMPLES:
        path = site / name
        if not path.is_dir():
            continue
        if path.resolve() != site.resolve() / name or path.is_symlink():
            raise ValueError(f"linked sample directory: {name}")
        for file in path.rglob("*"):
            known = file.suffix.lower() in SAMPLE_SUFFIXES or file.name.lower() == "readme.txt"
            if file.is_symlink() or not (file.is_dir() or file.is_file() and known):
                raise ValueError(f"unexpected sample payload: {file}")
        removed.append(name + "/")
        shutil.rmtree(path)
    if removed:
        for record in sorted(site.glob("*.dist-info/RECORD")):
            _rewrite_record(record, tuple(removed))


def _archive_lark(site: Path) -> None:
    package = site / "lark_oapi"
    records = list(site.glob("lark_oapi-*.dist-info/RECORD"))
    if not package.exists() and not records:
        return
    if len(records) != 1 or not (package / "__init__.py").is_file() or package.is_symlink():
        raise ValueError("incomplete or ambiguous lark_oapi installation")
    archive, pointer = site / "lark_oapi.zip", site / "lark_oapi.pth"
    if archive.exists() or pointer.exists():
        raise ValueError("refusing to overwrite an existing Lark archive or path file")
    for path in package.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file() and path.suffix == ".py"):
            raise ValueError(f"unexpected non-Python SDK payload: {path}")
    if not compileall.compile_dir(
        package, legacy=True, stripdir=str(site), force=True, quiet=1, workers=1,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    ):
        raise ValueError("Lark SDK compilation failed")
    with zipfile.ZipFile(archive, "x") as output:
        for path in sorted(package.rglob("*")):
            if path.is_file():
                entry = zipfile.ZipInfo(path.relative_to(site).as_posix())
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                output.writestr(entry, path.read_bytes(), compress_type=zipfile.ZIP_STORED)
    with pointer.open("xb") as stream:
        stream.write(b"lark_oapi.zip\n")
    _rewrite_record(records[0], ("lark_oapi/",), (archive, pointer))
    shutil.rmtree(package)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("--windows", action="store_true")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12):
        raise ValueError("desktop bytecode requires Python 3.12")
    if args.windows:
        _shorten_notices(args.site)
        _prune_examples(args.site)
    _archive_lark(args.site)


if __name__ == "__main__":
    main()
