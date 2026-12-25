# Stage placement choice (#2413):
# - Option (a), keeping a valid-named folder inside UV_TOOL_DIR, lets
#   `uv tool list` exit 0 with a warning, but makes `uv tool upgrade --all`
#   exit 1 and lets `uv tool uninstall --all` delete active/preserved stages.
# - Option (b), placing stages directly in `tool_dir.parent` on the same
#   volume (`st_dev` checked for atomic rename / directory exchange) with a
#   short scoped prefix `.ms-<4hex>-<8rand>` (17 chars, 11 chars shorter than
#   the old `tools/.mobe-upgrade-<8rand>` path so Windows stays under the
#   260-char MAX_PATH limit even for long wheel license paths), keeps
#   UV_TOOL_DIR completely clean for every uv command. Only when `tool_dir`
#   is a volume root, or `tool_dir.parent` is a link, different volume, or
#   unwritable, creation falls back to a PEP-508-valid name (`mobe-stage-*0`)
#   inside `tool_dir` so `uv tool list` still exits 0 (known fallback trade-off:
#   while that fallback directory exists, `uv tool upgrade --all` and
#   `uv tool uninstall --all` can see it).
# - Deletion removes payload entries first without following links/reparse
#   points, clears read-only attributes on regular files/real directories only
#   after PermissionError, and unlinks lock/owner markers last so a partial
#   Windows cleanup stays recognizable on retry. Empty or marker-only stage
#   stubs older than 10 minutes are pruned non-recursively so a crash before
#   marking or after removing `previous/` cannot leave a permanent orphan.
"""Publish a checked uv tool at the stable path used by launchers and the daemon."""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from mobe.kernel import (
    ProcessFileLock,
    file_modes_are_significant,
    is_directory_link,
    manysys,
    path_is_reparse,
    spawn_kwargs,
    terminate_process_tree,
    unlink_directory_link,
)


_STAGE_PREFIX = ".mobe-upgrade-"
_SIBLING_PREFIX = ".ms-"
_FALLBACK_STAGE_PREFIX = "mobe-stage-"
_OWNER = ".mobe-stage-owned"
_LOCK = ".mobe-stage.lock"
_PRESERVE = ".preserve"
_INSTALLING = ".mobe-stage-installing"
_INDEX_OPTIONS = ("index", "index-url", "extra-index-url", "find-links", "no-index")
_UV_STOP_SECONDS = 5.0
_KEEP_UNTIL_EMPTY = frozenset({_OWNER, _LOCK})
_STALE_EMPTY_AGE_SECONDS = 600.0
_NATIVE_MODULES = ("mobe._core.actors", "cryptography.hazmat.bindings._rust", "zenoh")
_KNOWN_PREVIOUS_CHILDREN = frozenset({
    "scripts",
    "lib",
    "lib64",
    "include",
    "bin",
    "pyvenv.cfg",
    "uv-receipt.toml",
    ".gitignore",
    "cachedir.tag",
    ".lock",
})
_ACTIVE_LOCKS: dict[Path, ProcessFileLock] = {}
_ACTIVE_LOCKS_GUARD = threading.Lock()
_LOGGER = logging.getLogger(__name__)


class RollbackError(OSError):
    """Keep the original installation available for recovery if rollback fails."""


def _is_link_or_reparse(info: os.stat_result) -> bool:
    return bool(stat.S_ISLNK(info.st_mode) or path_is_reparse(info))


def _is_real_dir(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not _is_link_or_reparse(info)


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


def _sibling_stage_prefix(root: Path) -> str:
    try:
        normalized = os.path.normcase(str(root.resolve()))
    except OSError:
        normalized = os.path.normcase(str(root.absolute()))
    tag = hashlib.sha256(os.fsencode(normalized)).hexdigest()[:4]
    return f"{_SIBLING_PREFIX}{tag}-"


def _can_use_sibling_parent(root: Path) -> bool:
    parent = root.parent
    if parent == root or is_directory_link(parent):
        return False
    try:
        root_stat = root.stat()
        parent_stat = parent.stat()
    except OSError:
        return False
    return root_stat.st_dev == parent_stat.st_dev


def _create_stage_dir(root: Path) -> Path:
    if _can_use_sibling_parent(root):
        try:
            return Path(tempfile.mkdtemp(prefix=_sibling_stage_prefix(root), dir=root.parent))
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix=_FALLBACK_STAGE_PREFIX, suffix="0", dir=root))


def _unlink_regular_file(path: Path) -> bool:
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        try:
            fresh = path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not stat.S_ISREG(fresh.st_mode) or _is_link_or_reparse(fresh):
            return False
        try:
            os.chmod(path, stat.S_IMODE(fresh.st_mode) | stat.S_IWRITE)
            os.unlink(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            return False
    except OSError:
        return False


def _make_real_dir_writable(path: Path) -> bool:
    try:
        fresh = path.lstat()
    except OSError:
        return False
    if not stat.S_ISDIR(fresh.st_mode) or _is_link_or_reparse(fresh):
        return False
    try:
        os.chmod(path, stat.S_IMODE(fresh.st_mode) | stat.S_IWRITE | stat.S_IRUSR | stat.S_IXUSR)
        return True
    except OSError:
        return False


def _rmdir_real_dir(path: Path) -> bool:
    try:
        os.rmdir(path)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        if not _make_real_dir_writable(path):
            return False
        try:
            os.rmdir(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            return False
    except OSError:
        return False


def _remove_entry_no_follow(path: Path) -> bool:
    """Remove a file, link, or directory subtree without following links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if _is_link_or_reparse(info):
        try:
            if stat.S_ISDIR(info.st_mode) or path_is_reparse(info):
                unlink_directory_link(path)
            else:
                os.unlink(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            try:
                os.unlink(path)
                return True
            except FileNotFoundError:
                return True
            except OSError:
                return False
    if not stat.S_ISDIR(info.st_mode):
        return _unlink_regular_file(path)
    made_writable = False
    try:
        with os.scandir(path) as iterator:
            children = [Path(entry.path) for entry in iterator]
    except FileNotFoundError:
        return True
    except PermissionError:
        if not _make_real_dir_writable(path):
            return False
        made_writable = True
        try:
            with os.scandir(path) as iterator:
                children = [Path(entry.path) for entry in iterator]
        except FileNotFoundError:
            return True
        except OSError:
            return False
    except OSError:
        return False
    cleared = True
    for child in children:
        if _remove_entry_no_follow(child):
            continue
        if not made_writable and _make_real_dir_writable(path):
            made_writable = True
            if _remove_entry_no_follow(child):
                continue
        cleared = False
    if not cleared:
        return False
    return _rmdir_real_dir(path)


def _remove_stage(stage: Path) -> bool:
    """Delete stage contents first, removing lock and ownership markers last."""
    if not _is_real_dir(stage):
        return not stage.exists()
    try:
        with os.scandir(stage) as iterator:
            entries = list(iterator)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    payload_cleared = True
    for entry in entries:
        if entry.name in _KEEP_UNTIL_EMPTY:
            continue
        if not _remove_entry_no_follow(Path(entry.path)):
            payload_cleared = False
    if not payload_cleared:
        return False
    for marker in (_LOCK, _OWNER):
        marker_path = stage / marker
        try:
            marker_info = marker_path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if _is_link_or_reparse(marker_info):
            return False
        if not _unlink_regular_file(marker_path):
            return False
    return _rmdir_real_dir(stage)


def _is_legacy_unmarked_leftover(stage: Path) -> bool:
    """Match unmarked `.mobe-upgrade-*` leftovers containing only a safe `previous/` tree."""
    if not _is_real_dir(stage):
        return False
    try:
        with os.scandir(stage) as iterator:
            top_entries = list(iterator)
    except OSError:
        return False
    if len(top_entries) != 1 or top_entries[0].name != "previous":
        return False
    previous = stage / "previous"
    if not _is_real_dir(previous):
        return False
    try:
        with os.scandir(previous) as iterator:
            prev_children = list(iterator)
    except OSError:
        return False
    if any(entry.name.lower() not in _KNOWN_PREVIOUS_CHILDREN for entry in prev_children):
        return False
    stack = [Path(entry.path) for entry in prev_children]
    while stack:
        current = stack.pop()
        try:
            info = current.lstat()
        except OSError:
            return False
        if _is_link_or_reparse(info):
            return False
        if stat.S_ISDIR(info.st_mode):
            try:
                with os.scandir(current) as iterator:
                    stack.extend(Path(entry.path) for entry in iterator)
            except OSError:
                return False
        elif not stat.S_ISREG(info.st_mode):
            return False
    return True


def _marker_stub_entries(stage: Path, cutoff: float) -> list[str] | None:
    try:
        with os.scandir(stage) as iterator:
            entries = list(iterator)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    names: list[str] = []
    for entry in entries:
        if entry.name not in _KEEP_UNTIL_EMPTY:
            return None
        path = Path(entry.path)
        try:
            if not _regular_file(path) or path.lstat().st_mtime > cutoff:
                return None
        except OSError:
            return None
        names.append(entry.name)
    return names


def _prune_stale_empty_or_marker_stub(stage: Path) -> bool | None:
    """Non-recursively remove a stage directory that is empty or marker-only and >= 10 min old."""
    try:
        info = stage.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or _is_link_or_reparse(info):
        return None
    cutoff = time.time() - _STALE_EMPTY_AGE_SECONDS
    if info.st_mtime > cutoff:
        return None
    names = _marker_stub_entries(stage, cutoff)
    if names is None:
        return None
    if not names:
        if _rmdir_real_dir(stage):
            return True
        _LOGGER.warning(
            "could not remove empty upgrade staging directory %s; will retry later",
            stage.name,
        )
        return False
    if _LOCK in names:
        try:
            with ProcessFileLock(stage / _LOCK) as lock:
                lock.acquire(timeout=0)
                rechecked = _marker_stub_entries(stage, cutoff)
                if rechecked is None:
                    return None
        except OSError:
            return None
        names = rechecked
    for marker in (_LOCK, _OWNER):
        if marker in names and not _unlink_regular_file(stage / marker):
            _LOGGER.warning(
                "could not remove stale upgrade staging marker in %s; will retry later",
                stage.name,
            )
            return False
    if _rmdir_real_dir(stage):
        return True
    _LOGGER.warning(
        "could not remove stale upgrade staging directory %s; will retry later",
        stage.name,
    )
    return False


def _prune_owned_stage(stage: Path) -> bool:
    try:
        if not _eligible(stage):
            return True
        with ProcessFileLock(stage / _LOCK) as lock:
            lock.acquire(timeout=0)
            removable = _eligible(stage)
        if removable and not _remove_stage(stage):
            _LOGGER.warning(
                "could not fully remove upgrade staging directory %s; will retry later",
                stage.name,
            )
            return False
    except OSError:
        return True
    return True


def _prune_owned_or_stub(stage: Path) -> bool:
    try:
        if _eligible(stage):
            return _prune_owned_stage(stage)
    except OSError:
        pass
    stub_outcome = _prune_stale_empty_or_marker_stub(stage)
    return True if stub_outcome is None else stub_outcome


def prune_staging(root: Path) -> int:
    """Remove abandoned owned stages, strictly matched legacy leftovers, and stale empty/marker stubs.

    Release the directory's lock before removal so Windows can unlink the
    lock file. Once the owner releases it, only cleanup can acquire it again.
    Returns the number of eligible stages that could not be fully removed yet.
    """
    remaining = 0
    if root.parent != root and _is_real_dir(root.parent):
        prefix = _sibling_stage_prefix(root)
        for stage in root.parent.glob(f"{prefix}*"):
            if not _prune_owned_or_stub(stage):
                remaining += 1
    if not _is_real_dir(root):
        return remaining
    for stage in root.glob(f"{_FALLBACK_STAGE_PREFIX}*0"):
        if not _prune_owned_or_stub(stage):
            remaining += 1
    for stage in root.glob(f"{_STAGE_PREFIX}*"):
        try:
            if _eligible(stage):
                if not _prune_owned_stage(stage):
                    remaining += 1
                continue
        except OSError:
            pass
        if _is_legacy_unmarked_leftover(stage):
            if not _remove_entry_no_follow(stage):
                _LOGGER.warning(
                    "could not fully remove legacy upgrade staging directory %s; will retry later",
                    stage.name,
                )
                remaining += 1
            continue
        stub_outcome = _prune_stale_empty_or_marker_stub(stage)
        if stub_outcome is False:
            remaining += 1
    return remaining


def prune_current_installation_staging() -> int:
    """Best-effort cleanup for the active uv tool installation, if any."""
    prefix = Path(sys.prefix)
    if prefix.name == "mobe":
        return prune_staging(prefix.parent)
    return 0


@contextmanager
def staging_directory(root: Path) -> Iterator[Path]:
    stage = _create_stage_dir(root)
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
            if not _remove_stage(stage):
                _LOGGER.warning(
                    "could not fully remove upgrade staging directory %s; will retry later",
                    stage.name,
                )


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


def run_owned(
    command: list[str], environment: dict[str, str], timeout: float, spawn_options: dict[str, Any]
) -> tuple[subprocess.CompletedProcess[str] | None, bool]:
    """Run ``command`` in its own process group and, unless it succeeds, end the whole group.

    The output goes to files: a child that outlives uv would keep a pipe open,
    and reading it would wait for that child.
    """

    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            command, stdout=stdout, stderr=stderr, env=environment,
            **spawn_kwargs(), **spawn_options,
        )
        ended = False
        try:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=timeout)
            code = process.poll()
        finally:
            if process.returncode != 0:
                ended = terminate_process_tree(
                    process, process.pid, stop_timeout=_UV_STOP_SECONDS, kill_timeout=_UV_STOP_SECONDS
                )
        if code is None:
            return None, ended
        output = []
        for stream in (stdout, stderr):
            stream.seek(0)
            output.append(stream.read().decode("utf-8", errors="replace"))
        return subprocess.CompletedProcess(command, code, *output), ended


def clear_attempt(stage: Path, wheel: Path) -> bool:
    """Empty ``stage`` for another ``uv`` run; False if anything of the last run is left."""
    kept = {_OWNER, _LOCK, _INSTALLING, wheel.name}
    try:
        entries = [entry for entry in stage.iterdir() if entry.name not in kept]
    except OSError:
        return False
    return all([_remove_entry_no_follow(entry) for entry in entries])


def records_index(receipt: Path) -> bool:
    """Whether uv's record of the tool in use names a package source, which is then the user's.

    ``forget_index`` keeps the sources that mobe chose out of it. A record that
    cannot be read counts as one, so that no user's choice is overruled.
    """
    try:
        options = tomllib.loads(receipt.read_text(encoding="utf-8")).get("tool", {}).get("options", {})
        return any(options.get(name) for name in _INDEX_OPTIONS)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError):
        return True


def forget_index(receipt: Path, index_url: str) -> None:
    """Take the source of one install out of uv's record, which ``uv tool upgrade`` would use again.

    Only a line that holds this one source and nothing else is removed.
    """
    try:
        text = receipt.read_text(encoding="utf-8")
        record = tomllib.loads(text)
        options = record.get("tool", {}).get("options", {})
        if "index" not in options:
            return
        (index,) = options.pop("index")
        lines = text.splitlines(keepends=True)
        kept = [line for line in lines if not line.startswith("index = [")]
        rest = "".join(kept)
        if index["url"] != index_url or len(kept) != len(lines) - 1 or tomllib.loads(rest) != record:
            raise ValueError("the record is not in the known form")
        temporary = receipt.with_name(f"{receipt.name}.new")
        temporary.write_text(rest, encoding="utf-8")
        os.replace(temporary, receipt)
    except FileNotFoundError:
        return
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        _LOGGER.warning("left the package source of this update in uv's record: %s", type(error).__name__)


def _check(prefix: Path, version: str) -> None:
    """Require the version answer, then load the native libraries the daemon needs.

    ``mobe version`` does not promise to load them.  macOS can refuse every
    library of an update, and then the daemon could not start (#2502).  The error
    names the library, so that a person can see why the old version stays.
    """

    from ..autoupdate.alert import run_self_check

    cli = prefix / ("bin/mobe" if file_modes_are_significant() else "Scripts/mobe.exe")
    if not run_self_check(executable=cli, expected_version=version).ok:
        raise OSError("mobe version self-check failed")
    python = prefix / ("bin/python" if file_modes_are_significant() else "Scripts/python.exe")
    try:
        loaded = subprocess.run(
            [str(python), "-I", "-c", f"import {', '.join(_NATIVE_MODULES)}"],
            capture_output=True, text=True, errors="replace", check=False, timeout=60,
        )
    except subprocess.TimeoutExpired as error:
        raise OSError("native library check timed out") from error
    if loaded.returncode:
        reason = (loaded.stderr.strip().splitlines() or ["no output"])[-1][:300]
        raise OSError(f"native library check failed: {reason}")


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
