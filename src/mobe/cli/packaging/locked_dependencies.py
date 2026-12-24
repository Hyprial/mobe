"""Export the universal, precisely pinned base closure for a release wheel."""

from __future__ import annotations

from pathlib import Path
import subprocess

from packaging.requirements import InvalidRequirement, Requirement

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
