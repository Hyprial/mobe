use crate::connection_tests::{Fixture, LONG, deadline};
use crate::{CancellationToken, Error, LocalIpcStream, admit};

fn saw_zero_application_bytes(server: LocalIpcStream) {
    let mut byte = [0];
    let result = server.read(
        &mut byte,
        deadline(LONG),
        &CancellationToken::new().unwrap(),
    );
    assert!(matches!(result, Err(Error::Disconnected)), "{result:?}");
}

#[cfg(unix)]
#[test]
fn mismatched_unix_user_closes_the_connected_handle_without_sending() {
    use crate::unix::{Stream, effective_uid, same_user};
    use std::os::unix::net::UnixStream;

    let fixture = Fixture::new();
    let stream = Stream(UnixStream::connect(&fixture.endpoint).unwrap());
    let expected = if effective_uid() == 0 { 1 } else { 0 };
    assert!(matches!(
        admit(stream, |stream| same_user(stream, expected)),
        Err(Error::IdentityMismatch)
    ));
    saw_zero_application_bytes(fixture.accept());
}

#[cfg(unix)]
#[test]
fn unconnected_socket_credentials_are_not_a_verified_identity() {
    use crate::unix::{Stream, effective_uid, same_user};
    use socket2::{Domain, Socket, Type};
    use std::os::fd::OwnedFd;
    use std::os::unix::net::UnixStream;

    let fd: OwnedFd = Socket::new(Domain::UNIX, Type::STREAM, None)
        .unwrap()
        .into();
    let stream = Stream(UnixStream::from(fd));
    assert!(matches!(
        admit(stream, |stream| same_user(stream, effective_uid())),
        Err(Error::IdentityUnknown(_))
    ));
}

#[cfg(unix)]
#[test]
fn directory_access_denial_is_not_an_identity_verdict() {
    use std::fs::{Permissions, set_permissions};
    use std::os::unix::fs::PermissionsExt;

    assert_ne!(
        crate::unix::effective_uid(),
        0,
        "run the permission check as an ordinary user"
    );
    let fixture = Fixture::new();
    set_permissions(fixture.dir.path(), Permissions::from_mode(0o000)).unwrap();
    let result = LocalIpcStream::connect(
        &fixture.endpoint,
        deadline(LONG),
        &CancellationToken::new().unwrap(),
    );
    set_permissions(fixture.dir.path(), Permissions::from_mode(0o700)).unwrap();
    assert!(
        matches!(result, Err(Error::PermissionDenied(_))),
        "{result:?}"
    );
    assert_eq!(
        fixture.listener.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
}

#[cfg(windows)]
#[test]
fn denied_pipe_dacl_is_not_an_identity_verdict() {
    let fixture = Fixture::with_acl(|_| "(D;;GA;;;WD)".to_owned());
    let result = LocalIpcStream::connect(
        &fixture.endpoint,
        deadline(LONG),
        &CancellationToken::new().unwrap(),
    );
    assert!(
        matches!(result, Err(Error::PermissionDenied(_))),
        "{result:?}"
    );
}

#[cfg(windows)]
#[test]
fn matching_owner_with_nonexclusive_instance_rights_is_not_verified() {
    let fixture = Fixture::with_acl(|sid| format!("(A;;GA;;;{sid})(A;;0x4;;;WD)"));
    let result = LocalIpcStream::connect(
        &fixture.endpoint,
        deadline(LONG),
        &CancellationToken::new().unwrap(),
    );
    assert!(
        matches!(result, Err(Error::IdentityUnknown(_))),
        "{result:?}"
    );
    saw_zero_application_bytes(fixture.accept());
}

#[cfg(windows)]
#[test]
fn foreign_sid_rejects_the_connected_handle_without_sending() {
    use crate::windows::{open_pipe, same_user};
    use std::ptr::null_mut;
    use windows_sys::Win32::Security::{CreateWellKnownSid, WinWorldSid};
    use windows_sys::Win32::Storage::FileSystem::{FILE_GENERIC_READ, FILE_WRITE_DATA};

    let fixture = Fixture::new();
    let stream = open_pipe(&fixture.name, FILE_GENERIC_READ | FILE_WRITE_DATA).unwrap();
    let mut other = [0usize; 32];
    let other_sid = other.as_mut_ptr().cast();
    let mut size = std::mem::size_of_val(&other) as u32;
    assert_ne!(
        unsafe { CreateWellKnownSid(WinWorldSid, null_mut(), other_sid, &mut size) },
        0
    );
    let result = admit(stream, |stream| unsafe { same_user(stream, other_sid) });
    assert!(matches!(result, Err(Error::IdentityMismatch)), "{result:?}");
    saw_zero_application_bytes(fixture.accept());
}

#[cfg(windows)]
#[test]
fn unreadable_pipe_owner_rejects_the_connected_handle_without_sending() {
    use crate::windows::{open_pipe, process_sid, same_user};
    use windows_sys::Win32::Storage::FileSystem::{FILE_READ_DATA, FILE_WRITE_DATA, SYNCHRONIZE};

    let fixture = Fixture::new();
    let stream = open_pipe(
        &fixture.name,
        FILE_READ_DATA | FILE_WRITE_DATA | SYNCHRONIZE,
    )
    .unwrap();
    let sid = process_sid().unwrap();
    let result = admit(stream, |stream| unsafe { same_user(stream, sid.as_ptr()) });
    assert!(
        matches!(result, Err(Error::IdentityUnknown(_))),
        "{result:?}"
    );
    saw_zero_application_bytes(fixture.accept());
}

#[cfg(windows)]
#[test]
fn win32_server_cannot_open_an_identifying_client_token() {
    use crate::connection_tests::{connected, read_exact};
    use std::os::windows::io::AsRawHandle;
    use std::ptr::null_mut;
    use windows_sys::Win32::Foundation::{
        CloseHandle, ERROR_CANNOT_IMPERSONATE, ERROR_CANT_OPEN_ANONYMOUS,
    };
    use windows_sys::Win32::Security::{RevertToSelf, TOKEN_QUERY};
    use windows_sys::Win32::System::Pipes::ImpersonateNamedPipeClient;
    use windows_sys::Win32::System::Threading::{GetCurrentThread, OpenThreadToken};

    let fixture = Fixture::new();
    let client = connected(&fixture);
    let server = fixture.accept();
    let end = deadline(LONG);
    client
        .write_all(b"x", end, &CancellationToken::new().unwrap())
        .unwrap();
    let mut received = [0];
    read_exact(&server, &mut received, end);
    assert_eq!(received, [b'x']);
    if unsafe { ImpersonateNamedPipeClient(server.0.0.as_raw_handle()) } == 0 {
        let error = std::io::Error::last_os_error();
        assert_eq!(error.raw_os_error(), Some(ERROR_CANNOT_IMPERSONATE as i32));
        return;
    }
    let mut token = null_mut();
    let opened = unsafe { OpenThreadToken(GetCurrentThread(), TOKEN_QUERY, 1, &mut token) };
    let error = std::io::Error::last_os_error();
    let reverted = unsafe { RevertToSelf() };
    if opened != 0 {
        unsafe { CloseHandle(token) };
    }
    assert_ne!(reverted, 0);
    assert_eq!(opened, 0, "server obtained a client token");
    assert_eq!(error.raw_os_error(), Some(ERROR_CANT_OPEN_ANONYMOUS as i32));
}
