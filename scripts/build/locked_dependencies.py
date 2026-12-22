"""Project the locked base closure into release wheels and verify their dependencies."""

from __future__ import annotations

import argparse
from email.parser import BytesHeaderParser
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]
EXPORT = (
    "uv", "export", "--locked", "--offline", "--no-default-groups", "--no-emit-project",
    "--no-hashes", "--no-annotate", "--no-header",
)


class LockedDependencyError(ValueError):
    """A release cannot prove its locked dependency metadata or installation."""


def export_pins(root: Path) -> list[str]:
    """Return exact requirements from uv's universal base export, with markers intact."""
    if not (root / "uv.lock").is_file():
        raise LockedDependencyError("missing uv.lock for release dependencies")
    try:
        result = subprocess.run(EXPORT, cwd=root, capture_output=True, text=True, timeout=60)
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        raise LockedDependencyError("could not export runtime dependencies with uv") from error
    if result.returncode:
        raise LockedDependencyError("uv could not export a current uv.lock")
    pins = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not pins:
        raise LockedDependencyError("uv exported no runtime dependencies")
    try:
        for pin in pins:
            requirement = Requirement(pin)
            specifiers = list(requirement.specifier)
            if (requirement.url or len(specifiers) != 1 or specifiers[0].operator != "=="
                    or "*" in specifiers[0].version):
                raise LockedDependencyError("uv exported a dependency without an exact version")
    except InvalidRequirement as error:
        raise LockedDependencyError("uv exported an invalid runtime dependency") from error
    return pins


def _declared_requirements(root: Path) -> set[Requirement]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requirements = {Requirement(text) for text in project["dependencies"]}
    for extra, declarations in project.get("optional-dependencies", {}).items():
        name = canonicalize_name(extra)
        for text in declarations:
            dependency, separator, marker = text.partition(";")
            condition = f'extra == "{name}"'
            if separator:
                condition = f"({marker.strip()}) and {condition}"
            requirements.add(Requirement(f"{dependency.rstrip()} ; {condition}"))
    return requirements


def verify_wheels(root: Path, wheels: list[Path]) -> None:
    pins = {Requirement(pin) for pin in export_pins(root)}
    expected = _declared_requirements(root) | pins
    if not wheels:
        raise LockedDependencyError("no release wheels to check")
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            entries = [info for info in archive.infolist() if info.filename.endswith(".dist-info/METADATA")]
            if len(entries) != 1:
                raise LockedDependencyError(f"{wheel.name}: expected exactly one METADATA entry")
            metadata = BytesHeaderParser().parsebytes(archive.read(entries[0]))
        try:
            actual = {Requirement(text) for text in metadata.get_all("Requires-Dist", [])}
        except InvalidRequirement as error:
            raise LockedDependencyError(f"{wheel.name}: invalid Requires-Dist") from error
        if actual != expected:
            missing = sorted(map(str, expected - actual))
            unexpected = sorted(map(str, actual - expected))
            raise LockedDependencyError(
                f"{wheel.name}: Requires-Dist differs from the release source (missing={missing}, "
                f"unexpected={unexpected})"
            )
    print(f"Verified Requires-Dist in {len(wheels)} wheel(s) against {len(pins)} locked requirements")


def verify_installed(root: Path) -> None:
    checked = 0
    for pin in export_pins(root):
        requirement = Requirement(pin)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            installed = version(requirement.name)
        except PackageNotFoundError as error:
            raise LockedDependencyError(f"missing installed dependency: {requirement.name}") from error
        if installed != next(iter(requirement.specifier)).version:
            raise LockedDependencyError(f"installed {requirement.name} {installed} differs from {pin}")
        checked += 1
    print(f"Verified {checked} installed dependencies against uv.lock")


def _snapshot(root: Path, commit: str, destination: Path) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise LockedDependencyError("expected a full release source commit")
    for filename in ("pyproject.toml", "uv.lock", "VERSION"):
        try:
            data = subprocess.check_output(
                ["git", "show", f"{commit}:{filename}"], cwd=root, timeout=30,
            )
        except subprocess.SubprocessError as error:
            raise LockedDependencyError(f"could not read {filename} from the release commit") from error
        (destination / filename).write_bytes(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    wheels = commands.add_parser("wheels")
    wheels.add_argument("directory", type=Path)
    wheels.add_argument("--source-sha", required=True)
    installed = commands.add_parser("installed")
    installed.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        if args.command == "wheels":
            with tempfile.TemporaryDirectory(prefix="mobe-lock-") as directory:
                source = Path(directory)
                _snapshot(ROOT, args.source_sha, source)
                verify_wheels(source, sorted(args.directory.glob("*.whl")))
        else:
            verify_installed(args.root)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        print(f"locked dependencies: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
