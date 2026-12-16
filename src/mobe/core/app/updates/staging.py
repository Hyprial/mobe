"""Publish a checked uv tool at the stable path used by launchers and the daemon."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from mobe.kernel import file_modes_are_significant, is_directory_link, manysys


class RollbackError(OSError):
    """Keep the original installation available for recovery if rollback fails."""


@contextmanager
def staging_directory(root: Path) -> Iterator[Path]:
    stage = Path(tempfile.mkdtemp(prefix=".mobe-upgrade-", dir=root))
    preserve = False
    try:
        yield stage
    except RollbackError:
        preserve = True
        raise
    finally:
        if not preserve:
            shutil.rmtree(stage, ignore_errors=True)


def _check(prefix: Path, version: str) -> None:
    from ..autoupdate.alert import run_self_check

    cli = prefix / ("bin/mobe" if file_modes_are_significant() else "Scripts/mobe.exe")
    if not run_self_check(executable=cli, expected_version=version).ok:
        raise OSError("mobe version self-check failed")


def _entrypoint(receipt: str) -> str:
    try:
        entries = tomllib.loads(receipt)["tool"]["entrypoints"]
        (entry,) = entries
        path = entry["install-path"]
        if isinstance(path, str) and Path(path).name in {"mobe", "mobe.exe"}:
            return path
    except (KeyError, TypeError, ValueError):
        pass
    raise ValueError("invalid uv tool entry point")


def _relocate(staged: Path, live: Path) -> None:
    """Keep uv's original public link and rebase generated scripts before the switch."""
    receipt = staged / "uv-receipt.toml"
    text = receipt.read_text(encoding="utf-8")
    public = _entrypoint((live / receipt.name).read_text(encoding="utf-8"))
    temporary = _entrypoint(text)
    target = json.dumps(public, ensure_ascii=False)
    text = text.replace(json.dumps(temporary, ensure_ascii=False), target)
    if _entrypoint(text) == temporary:
        text = text.replace(f"'{temporary}'", target)
    if _entrypoint(text) != public:
        raise ValueError("could not retain the public uv entry point")
    receipt.write_text(text, encoding="utf-8")
    if not file_modes_are_significant():
        shutil.copyfile(live / "Scripts/mobe.exe", staged / "Scripts/mobe.exe")
        return
    for script in (staged / "bin").iterdir():
        if script.is_symlink() or not script.is_file():
            continue
        content = script.read_bytes()
        if b"\0" in content:
            continue
        changed = content.replace(os.fsencode(staged), os.fsencode(live))
        if changed != content:
            mode = script.stat().st_mode
            script.unlink()
            script.write_bytes(changed)
            script.chmod(mode)


@contextmanager
def _switched(live: Path, staged: Path) -> Iterator[None]:
    if file_modes_are_significant():
        manysys.exchange_directories(live, staged)
        backup = staged
    else:
        backup = staged.parent / "previous"
        live.rename(backup)
    try:
        if backup != staged:
            staged.rename(live)
        yield
    except BaseException:
        try:
            if backup == staged:
                manysys.exchange_directories(live, staged)
            else:
                if live.exists():
                    live.rename(staged)
                backup.rename(live)
        except OSError as error:
            raise RollbackError(
                f"restore failed, original tool retained at {backup}"
            ) from error
        importlib.invalidate_caches()
        raise


@contextmanager
def activate(staged: Path, live: Path, version: str) -> Iterator[None]:
    """Keep the old environment until the active check and receipt write both succeed."""
    if is_directory_link(live) or is_directory_link(staged):
        raise OSError("refusing to switch linked tool directories")
    _check(staged, version)
    _relocate(staged, live)
    with _switched(live, staged):
        importlib.invalidate_caches()
        _check(live, version)
        yield
