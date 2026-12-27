# Decision record (manysys/fs/account, W1-MANYSYS & W2B-1 2026-11-21):
# - Migrated from kernel/impl/platform/privacy/account.py into manysys/fs and
#   extended with apply_private_umask and host_machine_identifier.
# - apply_private_umask sets os.umask(mask) on POSIX and returns 0 as a no-op
#   on Windows (where CRT umask bits do not express multi-user ACL privacy).
# - host_machine_identifier centralizes OS machine identity discovery (Linux
#   /etc/machine-id and /var/lib/dbus/machine-id, Darwin IOPlatformUUID via
#   ioreg, Windows MachineGuid via winreg, plus an explicit absent result).
# - others_can_write (#2884, t1rd ruling, 2026-12-25): with the default umask
#   0002 of Debian and Ubuntu a directory that another program made is
#   group-writable for the user's own group, and nobody else can write to it.
#   That one case is accepted.  The rule is the one of Debian's OpenSSH patch
#   user-group-modes.patch (the group may hold only the owner, and users who
#   have it as their primary group count as members), stricter in four points:
#   the group must be the primary group and carry the user's name; every group
#   entry with the same number counts, and so does the one a lookup by number
#   returns; a system whose accounts come from anywhere but local files and
#   systemd is refused, because a directory service need not list all its
#   members; and an access list is refused,
#   because the group bits are then only its mask.  Whatever cannot be read is
#   refused.  Ubuntu Desktop names sss as an account source by default without
#   configuring it, so sss alone is no reason to refuse: it adds no accounts
#   while there is neither sssd.conf nor a file in conf.d, the condition under
#   which SSSD's own sssd.service does not start.
"""Current OS account facts, machine identifier, and process umask seam."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import logging
import os
from pathlib import Path
import platform
import re
import socket
import stat
import subprocess
import sys
import threading
import uuid


_LOG = logging.getLogger("mobe.machine-identity")


class MachineIdentityStatus(StrEnum):
    KNOWN = "known"
    UNREADABLE = "unreadable"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class MachineIdentifier:
    status: MachineIdentityStatus
    source: str
    value: str | None = None


@dataclass(frozen=True, slots=True)
class MachineIdentity:
    """Digested reading: what a record may store and compare."""

    status: str
    source: str
    fingerprint: str | None


_ACCOUNT_SOURCES = Path("/etc/nsswitch.conf")
_SSSD_CONFIG = Path("/etc/sssd")
_unreadable_warning_emitted = False
_fallback_warning_emitted = False
_machine_identity_cache: MachineIdentifier | None = None
_machine_identity_cache_lock = threading.Lock()


def current_uid() -> int:
    """Return this process's uid, or 0 where the platform has no ``os.getuid``.

    Windows has no POSIX uids: ``os.getuid`` does not exist and ``stat``
    reports uid 0 for every path.  Callers keep their ownership fences on
    POSIX; this function only removes the attribute-lookup failure.
    """
    getuid = getattr(os, "getuid", None)
    return 0 if getuid is None else getuid()


def posix_metadata_enforced() -> bool:
    """Whether ``stat`` uid and permission bits describe access control here.

    Windows synthesises ``st_mode`` bits (0o777 directories, 0o666 files) and
    ignores ``chmod``, so equality checks against POSIX modes are meaningless
    there; the account ACLs enforce access instead.  A platform without
    ``os.getuid`` cannot compare ownership either, so it is never enforced.
    """
    return os.name != "nt" and getattr(os, "getuid", None) is not None


def others_can_write(directory: Path, info: os.stat_result) -> bool:
    """Whether anyone but the owner may be able to change this directory."""

    if info.st_mode & stat.S_IWOTH:
        return True
    if not info.st_mode & stat.S_IWGRP:
        return False
    try:
        return _has_access_list(directory) or not _group_is_only_this_user(info.st_gid)
    except (KeyError, OSError, UnicodeError):
        return True


def _has_access_list(directory: Path) -> bool:
    names = getattr(os, "listxattr", None)
    return names is None or any(
        name.startswith("system.") and "acl" in name for name in names(directory)
    )


def _group_is_only_this_user(gid: int) -> bool:
    import grp
    import pwd

    user = pwd.getpwuid(current_uid())
    if user.pw_gid != gid or grp.getgrgid(gid).gr_name != user.pw_name:
        return False
    if not _all_accounts_are_listed():
        return False
    groups = (grp.getgrgid(gid), *grp.getgrall())
    members = {name for group in groups if group.gr_gid == gid for name in group.gr_mem}
    primary = {account.pw_uid for account in pwd.getpwall() if account.pw_gid == gid}
    return members <= {user.pw_name} and primary == {user.pw_uid}


def _sssd_is_not_configured() -> bool:
    try:
        os.lstat(_SSSD_CONFIG / "sssd.conf")
        return False
    except FileNotFoundError:
        pass
    try:
        return not os.listdir(_SSSD_CONFIG / "conf.d")
    except FileNotFoundError:
        return True


def _all_accounts_are_listed() -> bool:
    """Whether the system reads accounts only from places that list every one."""

    sources: dict[str, set[str]] = {}
    for line in _ACCOUNT_SOURCES.read_text(encoding="utf-8").splitlines():
        database, separator, rest = line.partition("#")[0].partition(":")
        if separator:
            words = re.sub(r"\[[^]]*\]", " ", rest).split()
            sources.setdefault(database.strip(), set()).update(words)
    listed = {"files", "systemd"} | ({"sss"} if _sssd_is_not_configured() else set())
    return all("files" in sources.get(name, ()) for name in ("passwd", "group")) and all(
        sources.get(name, set()) <= listed for name in ("passwd", "group", "initgroups")
    )


def apply_private_umask(mask: int = 0o077) -> int:
    """Apply ``mask`` via ``os.umask`` on POSIX; return ``0`` no-op on Windows."""
    if os.name == "nt" or sys.platform == "win32":
        return 0
    return os.umask(mask)


def fallback_host_machine_identifier() -> str:
    """Return the legacy hostname and hardware-node identity input."""
    return f"{socket.gethostname()}\0{uuid.getnode():012x}\0{os.name}"


def _absent() -> MachineIdentifier:
    return MachineIdentifier(
        MachineIdentityStatus.ABSENT,
        "fallback-host-node",
        fallback_host_machine_identifier(),
    )


def _unreadable(source: str) -> MachineIdentifier:
    global _unreadable_warning_emitted
    if not _unreadable_warning_emitted:
        _LOG.warning("machine identity is unreadable; retrying")
        _unreadable_warning_emitted = True
    return MachineIdentifier(MachineIdentityStatus.UNREADABLE, source)


def _cache_known(reading: MachineIdentifier) -> MachineIdentifier:
    if reading.status == MachineIdentityStatus.KNOWN:
        global _machine_identity_cache
        with _machine_identity_cache_lock:
            _machine_identity_cache = reading
    return reading


def host_machine_identifier() -> MachineIdentifier:
    """Return a typed platform machine-identity reading without normal exceptions."""
    with _machine_identity_cache_lock:
        if _machine_identity_cache is not None:
            return _machine_identity_cache
    system = platform.system().lower()
    if system == "linux":
        unreadable = False
        for path in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
            try:
                value = path.read_text("utf-8").strip()
            except FileNotFoundError:
                continue
            except OSError:
                unreadable = True
                break
            if value:
                if "uninitialized" in value.lower():
                    return _unreadable("linux-machine-id")
                return _cache_known(MachineIdentifier(
                    MachineIdentityStatus.KNOWN, "linux-machine-id", value
                ))
        if unreadable:
            return _unreadable("linux-machine-id")
        return _absent()

    if system == "darwin":
        try:
            completed = subprocess.run(
                ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                capture_output=True,
                check=False,
                timeout=3,
                text=True,
            )
        except (OSError, subprocess.SubprocessError):
            return _unreadable("darwin-platform-uuid")
        if completed.returncode != 0 or not isinstance(completed.stdout, str):
            return _unreadable("darwin-platform-uuid")
        match = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', completed.stdout)
        if match is None:
            return _unreadable("darwin-platform-uuid")
        value = match.group(1)
        try:
            uuid.UUID(value)
        except (ValueError, AttributeError):
            return _unreadable("darwin-platform-uuid")
        return _cache_known(MachineIdentifier(
            MachineIdentityStatus.KNOWN, "darwin-platform-uuid", value
        ))

    if system == "windows":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
            ) as key:
                value, _kind = winreg.QueryValueEx(key, "MachineGuid")
        except (ImportError, OSError) as error:
            if isinstance(error, FileNotFoundError) or getattr(error, "winerror", None) == 2:
                return _absent()
            return _unreadable("windows-machine-guid")
        if not isinstance(value, str) or not value:
            return _unreadable("windows-machine-guid")
        return _cache_known(MachineIdentifier(
            MachineIdentityStatus.KNOWN, "windows-machine-guid", value
        ))

    return _absent()


def reset_host_machine_identifier_cache() -> None:
    """Clear the successful machine-identity cache for isolated tests."""
    global _machine_identity_cache, _unreadable_warning_emitted
    with _machine_identity_cache_lock:
        _machine_identity_cache = None
    _unreadable_warning_emitted = False


def _fingerprint(source: str, value: str) -> str:
    """Digest one identifier; every stored record depends on these exact bytes."""

    return hashlib.sha256(f"{source}\0{value}".encode("utf-8")).hexdigest()


def machine_identity() -> MachineIdentity:
    """Read this machine's identity; the fingerprint is ``None`` when unreadable."""

    reading = host_machine_identifier()
    if reading.value is None:
        return MachineIdentity(reading.status.value, reading.source, None)
    return MachineIdentity(
        reading.status.value, reading.source, _fingerprint(reading.source, reading.value)
    )


def machine_fallback_fingerprint() -> str:
    """Digest of the hostname and node input used where no identifier exists."""

    return _fingerprint("fallback-host-node", fallback_host_machine_identifier())


def log_machine_identity_change(action: str, old_source: str | None, new_source: str) -> None:
    allowed = {
        "linux-machine-id", "darwin-platform-uuid", "windows-machine-guid",
        "fallback-host-node", "unknown",
    }
    old = old_source if old_source in allowed else "unknown"
    new = new_source if new_source in allowed else "unknown"
    _LOG.warning("machine identity %s: %s -> %s", action, old, new)


def warn_changed_fallback() -> None:
    global _fallback_warning_emitted
    if not _fallback_warning_emitted:
        _LOG.warning("fallback machine identity changed; keeping existing identity")
        _fallback_warning_emitted = True
