"""Create deliberately nonprivate permissions on isolated test files and directories."""

from pathlib import Path

from mobe.kernel import posix_metadata_enforced


def make_nonprivate(path: Path) -> None:
    if posix_metadata_enforced():
        path.chmod(0o755 if path.is_dir() else 0o644)
        return
    import win32con
    import win32security

    info = win32security.DACL_SECURITY_INFORMATION
    descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info)
    dacl = descriptor.GetSecurityDescriptorDacl()
    dacl.AddAccessAllowedAce(
        win32security.ACL_REVISION, win32con.GENERIC_READ,
        win32security.CreateWellKnownSid(win32security.WinWorldSid, None),
    )
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT, info, None, None, dacl, None,
    )
