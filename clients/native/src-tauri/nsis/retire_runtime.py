"""Remove unchanged files from a displaced Windows runtime, retaining all other data."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


def _ordinary(info: os.stat_result) -> bool:
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _managed_directories(files: dict) -> set[str]:
    directories = set()
    for name in files:
        parent = name.rpartition("/")[0]
        while parent and parent not in directories:
            directories.add(parent)
            parent = parent.rpartition("/")[0]
    return directories


def _retire(directory: Path, prefix: str, files: dict, directories: set[str]) -> None:
    with os.scandir(directory) as entries:
        for entry in entries:
            name = prefix + entry.name
            try:
                info = entry.stat(follow_symlinks=False)
                if not _ordinary(info):
                    continue
                if stat.S_ISDIR(info.st_mode) and name in directories:
                    _retire(Path(entry.path), name + "/", files, directories)
                    os.rmdir(entry.path)
                elif stat.S_ISREG(info.st_mode) and isinstance(
                    record := files.get(name), dict
                ):
                    with open(entry.path, "rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if digest == record.get("sha256"):
                        os.unlink(entry.path)
            except OSError:
                continue


def main(root: Path) -> int:
    manifest = root / "runtime-manifest.json"
    if not re.fullmatch(r"mobe-previous-[1-9][0-9]*", root.name):
        return 1
    if not _ordinary(root.lstat()) or not _ordinary(manifest.lstat()):
        return 1
    data = json.loads(manifest.read_bytes())
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or data.get("target") != "x86_64-pc-windows-msvc"
        or not isinstance(data.get("files"), dict)
        or "python.exe" not in data["files"]
    ):
        return 1
    _retire(root, "", data["files"], _managed_directories(data["files"]))
    manifest.unlink()
    if not any(root.iterdir()):
        root.rmdir()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(Path(sys.argv[1])))
    except (OSError, ValueError):
        sys.exit(1)
