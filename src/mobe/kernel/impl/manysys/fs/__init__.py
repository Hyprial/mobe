# Decision record (manysys/fs, W1-MANYSYS 2026-11-21):
# - Subpackage aggregating cross-platform filesystem durability, exclusive
#   locks, account/umask helpers, directory links, and private-access fences.
"""Cross-platform filesystem, locking, link, and private-access primitives."""

from __future__ import annotations

from mobe.kernel.impl.manysys.fs.account import (
    MachineIdentifier,
    MachineIdentityStatus,
    apply_private_umask,
    current_uid,
    fallback_host_machine_identifier,
    host_machine_identifier,
    MachineIdentity,
    log_machine_identity_change,
    machine_fallback_fingerprint,
    machine_identity,
    warn_changed_fallback,
    posix_metadata_enforced,
    reset_host_machine_identifier_cache,
)
from mobe.kernel.impl.manysys.fs.locality import local_filesystem
from mobe.kernel.impl.manysys.fs.durability import exchange_directories, fsync_directory
from mobe.kernel.impl.manysys.fs.file_lock import (
    FileLockBusy,
    ProcessFileLock,
    lock_exclusive,
    unlock,
)
from mobe.kernel.impl.manysys.fs.links import (
    create_relative_file_symlink,
    is_directory_link,
    link_directory,
    mark_executable,
    unlink_directory_link,
)
from mobe.kernel.impl.manysys.fs.private_access import (
    PrivateAccessUnsupported,
    append_private_file,
    harden_private_path,
    inspect_private_file,
    prepare_private_lock_file,
    mkdir_private_directory,
    open_private_file,
    path_is_reparse,
    private_access_supported,
    private_config_file_violation,
    file_metadata_matches_mode,
    private_metadata_violation,
    private_tree_violation,
    read_private_file,
    secure_private_directory,
    write_private_file_atomic,
)

__all__ = [
    "FileLockBusy",
    "MachineIdentifier",
    "MachineIdentityStatus",
    "PrivateAccessUnsupported",
    "ProcessFileLock",
    "append_private_file",
    "apply_private_umask",
    "create_relative_file_symlink",
    "current_uid",
    "exchange_directories",
    "fallback_host_machine_identifier",
    "fsync_directory",
    "harden_private_path",
    "host_machine_identifier",
    "MachineIdentity",
    "log_machine_identity_change",
    "machine_fallback_fingerprint",
    "machine_identity",
    "warn_changed_fallback",
    "inspect_private_file",
    "prepare_private_lock_file",
    "is_directory_link",
    "link_directory",
    "local_filesystem",
    "lock_exclusive",
    "mark_executable",
    "mkdir_private_directory",
    "open_private_file",
    "path_is_reparse",
    "posix_metadata_enforced",
    "private_access_supported",
    "reset_host_machine_identifier_cache",
    "private_config_file_violation",
    "file_metadata_matches_mode",
    "private_metadata_violation",
    "private_tree_violation",
    "read_private_file",
    "secure_private_directory",
    "unlink_directory_link",
    "unlock",
    "write_private_file_atomic",
]
