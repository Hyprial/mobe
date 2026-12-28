"""Bind a client bundle to its build attempt and write its aggregate checksums."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

LEGACY_CHECKSUMS = "SHA256SUMS"
CLIENT_CHECKSUMS = "clients-SHA256SUMS"
CLIENT_MANIFEST = "clients-manifest.json"


def run_identity(env: Mapping[str, str], version: str) -> dict[str, int | str]:
    """Use the aggregation job's own identity even when it reuses platform artifacts."""

    identity: dict[str, int | str] = {"expectedVersion": version}
    for field, variable in (("runId", "GITHUB_RUN_ID"), ("runAttempt", "GITHUB_RUN_ATTEMPT")):
        value = env.get(variable, "")
        if not re.fullmatch(r"[1-9][0-9]*", value):
            sys.exit(f"{variable} must be a positive integer for a v2 client bundle")
        identity[field] = int(value)
    return identity


def check_package_name(name: str) -> None:
    """Keep filenames unambiguous in a flat bundle and its checksum table."""

    if (
        name in {"", ".", "..", LEGACY_CHECKSUMS, CLIENT_CHECKSUMS, CLIENT_MANIFEST}
        or name.startswith("manifest-")
        or re.search(r"[/\\:\x00-\x1f\x7f]", name)
    ):
        sys.exit(f"invalid client package filename: {name!r}")


def write_checksums(
    directory: Path, manifest: dict[str, Any], sha256_file: Callable[[Path], str], *, v2: bool
) -> None:
    """Write the table after the aggregate manifest and confirm the v2 staged contents."""

    paths = sorted(directory.iterdir())
    if v2:
        package_rows = {row["filename"]: row for row in manifest["files"]}
        manifests = {platform["manifestFile"] for platform in manifest["platforms"].values()}
        expected = set(package_rows) | manifests | {CLIENT_MANIFEST}
        if {path.name for path in paths if path.is_file()} != expected or len(paths) != len(expected):
            sys.exit("v2 client bundle contents differ from the combined manifest")
        checksums = {path.name: sha256_file(path) for path in paths}
        for path in paths:
            row = package_rows.get(path.name)
            if row is not None and (path.stat().st_size != row["bytes"] or checksums[path.name] != row["sha256"]):
                sys.exit(f"v2 client bundle staged file checksum/size mismatch: {path.name}")
        table = CLIENT_CHECKSUMS
    else:
        checksums = {path.name: sha256_file(path) for path in paths if path.is_file() and path.name != LEGACY_CHECKSUMS}
        table = LEGACY_CHECKSUMS
    (directory / table).write_text(
        "".join(f"{digest}  {name}\n" for name, digest in checksums.items()),
        encoding="utf-8",
        newline="\n" if v2 else None,
    )
