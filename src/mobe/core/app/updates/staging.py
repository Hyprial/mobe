"""Publish a checked uv tool at the stable path used by launchers and the daemon."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import tempfile
import threading
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from mobe.kernel import ProcessFileLock, file_modes_are_significant, is_directory_link, manysys, path_is_reparse


_STAGE_PREFIX = ".mobe-upgrade-"
_OWNER = ".mobe-stage-owned"
_LOCK = ".mobe-stage.lock"
_PRESERVE = ".preserve"
_INSTALLING = ".mobe-stage-installing"
_ACTIVE_LOCKS: dict[Path, ProcessFileLock] = {}
_ACTIVE_LOCKS_GUARD = threading.Lock()


class RollbackError(OSError):
    """Keep the original installation available for recovery if rollback fails."""


def _regular_file(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path_is_reparse(info)


def _preserved(stage: Path) -> bool:
    try:
        (stage / _PRESERVE).lstat()
    except FileNotFoundError:
        return False
    return True


def _installing(stage: Path) -> bool:
    try:
        (stage / _INSTALLING).lstat()
    except FileNotFoundError:
        return False
    return True


def _eligible(stage: Path) -> bool:
    return (
        not is_directory_link(stage)
        and stat.S_ISDIR(stage.lstat().st_mode)
        and _regular_file(stage / _OWNER)
        and _regular_file(stage / _LOCK)
        and not _preserved(stage)
        and not _installing(stage)
    )


def prune_staging(root: Path) -> None:
    """Remove only abandoned stages. Each owner creates a fresh directory.

    Release the directory's lock before removal so Windows can unlink the
    lock file. Once the owner releases it, only cleanup can acquire it again.
    """
    for stage in root.glob(f"{_STAGE_PREFIX}*"):
        try:
            if not _eligible(stage):
                continue
            with ProcessFileLock(stage / _LOCK) as lock:
                lock.acquire(timeout=0)
                removable = _eligible(stage)
            if removable:
                shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            continue


@contextmanager
def staging_directory(root: Path) -> Iterator[Path]:
    stage = Path(tempfile.mkdtemp(prefix=_STAGE_PREFIX, dir=root))
    try:
        with ProcessFileLock(stage / _LOCK) as lock:
            lock.acquire(timeout=0)
            (stage / _OWNER).touch(exist_ok=False)
            with _ACTIVE_LOCKS_GUARD:
                _ACTIVE_LOCKS[stage] = lock
            try:
                yield stage
            finally:
                with _ACTIVE_LOCKS_GUARD:
                    _ACTIVE_LOCKS.pop(stage, None)
    finally:
        if not _preserved(stage) and not _installing(stage):
            shutil.rmtree(stage, ignore_errors=True)


@contextmanager
def install_guard(stage: Path) -> Iterator[dict[str, tuple[int, ...]]]:
    """Keep ``stage`` protected while ``uv`` runs: inherited POSIX lock, or marker on Windows."""
    with _ACTIVE_LOCKS_GUARD:
        lock = _ACTIVE_LOCKS.get(stage)
    kwargs = lock.inherit_kwargs() if file_modes_are_significant() and lock is not None else {}
    if kwargs:
        yield kwargs
        return
    marker = stage / _INSTALLING
    marker.touch(exist_ok=False)
    try:
        yield {}
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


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


def _original_still_live(live: Path, backup: Path, original: os.stat_result) -> bool:
    """Prove a failed first rename left the original at the live path."""
    try:
        try:
            backup.lstat()
        except FileNotFoundError:
            return os.path.samestat(original, live.lstat())
    except OSError:
        pass
    return False


@contextmanager
def _switched(live: Path, staged: Path) -> Iterator[None]:
    exchange = file_modes_are_significant()
    backup = staged if exchange else staged.parent / "previous"
    original = None if exchange else live.lstat()
    preserve = staged.parent / _PRESERVE
    preserve.touch(exist_ok=False)
    safe_to_remove = False
    try:
        try:
            if exchange:
                manysys.exchange_directories(live, staged)
            else:
                live.rename(backup)
        except OSError:
            safe_to_remove = exchange or (original is not None and _original_still_live(live, backup, original))
            raise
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
            safe_to_remove = True
            importlib.invalidate_caches()
            raise
        else:
            safe_to_remove = True
    finally:
        if safe_to_remove:
            try:
                preserve.unlink()
            except OSError:
                pass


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
