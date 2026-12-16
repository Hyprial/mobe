"""Create deliberately nonprivate permissions on isolated test files and directories."""

from pathlib import Path

from mobe.kernel import posix_metadata_enforced


def make_nonprivate(path: Path, *, writable: bool = False) -> None:
    if posix_metadata_enforced():
        mode = 0o755 if path.is_dir() else 0o644
        path.chmod(mode | (0o022 if writable else 0))
        return
    import win32con
    import win32security

    info = win32security.DACL_SECURITY_INFORMATION
    descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info)
    dacl = descriptor.GetSecurityDescriptorDacl()
    access = win32con.GENERIC_READ
    if writable:
        access |= win32con.GENERIC_WRITE
    dacl.AddAccessAllowedAce(
        win32security.ACL_REVISION, access,
        win32security.CreateWellKnownSid(win32security.WinWorldSid, None),
    )
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT, info, None, None, dacl, None,
    )
