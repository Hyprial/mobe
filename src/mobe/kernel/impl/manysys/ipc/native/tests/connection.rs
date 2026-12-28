use crate::{CancellationToken, Error, LocalIpcStream};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use std::{
    fs,
    path::{Path, PathBuf},
    thread,
};

static NEXT_ID: AtomicU32 = AtomicU32::new(0);
pub(super) const LONG: Duration = Duration::from_secs(5);
const SHORT: Duration = Duration::from_millis(150);

pub(super) fn deadline(duration: Duration) -> Instant {
    Instant::now() + duration
}

fn unique_id() -> u128 {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    (now << 64)
        | (u128::from(std::process::id()) << 32)
        | u128::from(NEXT_ID.fetch_add(1, Ordering::Relaxed))
}

pub(super) struct TestDir(PathBuf);

impl TestDir {
    pub(super) fn new() -> Self {
        let root = if cfg!(unix) {
            PathBuf::from("/tmp")
        } else {
            std::env::temp_dir()
        };
        let path = root.join(format!("mobe-ipc-{:032x}", unique_id()));
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&path).unwrap();
        Self(path)
    }

    pub(super) fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TestDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[cfg(unix)]
pub(super) struct Fixture {
    pub(super) listener: std::os::unix::net::UnixListener,
    pub(super) endpoint: PathBuf,
    pub(super) dir: TestDir,
}

#[cfg(unix)]
impl Fixture {
    pub(super) fn new() -> Self {
        let dir = TestDir::new();
        let endpoint = dir.path().join("daemon.sock");
        let listener = std::os::unix::net::UnixListener::bind(&endpoint).unwrap();
        listener.set_nonblocking(true).unwrap();
        #[cfg(target_os = "linux")]
        {
            use std::os::fd::AsRawFd;
            assert_eq!(unsafe { libc::listen(listener.as_raw_fd(), 0) }, 0);
        }
        Self {
            listener,
            endpoint,
            dir,
        }
    }

    pub(super) fn accept(self) -> LocalIpcStream {
        let (stream, _) = self.listener.accept().unwrap();
        stream.set_nonblocking(true).unwrap();
        LocalIpcStream(crate::unix::Stream(stream))
    }
}

#[cfg(windows)]
pub(super) use pipe_fixture::Fixture;

#[cfg(windows)]
mod pipe_fixture {
    use super::*;
    use crate::windows::{Stream, process_sid};
    use std::io;
    use std::os::windows::io::{FromRawHandle, OwnedHandle};
    use std::ptr::null_mut;
    use windows_sys::Win32::Foundation::{INVALID_HANDLE_VALUE, LocalFree};
    use windows_sys::Win32::Security::Authorization::{
        ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
    };
    use windows_sys::Win32::Security::SECURITY_ATTRIBUTES;
    use windows_sys::Win32::Storage::FileSystem::{
        FILE_FLAG_FIRST_PIPE_INSTANCE, FILE_FLAG_OVERLAPPED, PIPE_ACCESS_DUPLEX,
    };
    use windows_sys::Win32::System::Pipes::{
        CreateNamedPipeW, PIPE_READMODE_BYTE, PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE, PIPE_WAIT,
    };

    pub(crate) struct Fixture {
        pub(crate) endpoint: PathBuf,
        pub(crate) name: String,
        pipe: OwnedHandle,
        _dir: TestDir,
    }

    fn account_sid() -> String {
        let sid = process_sid().unwrap();
        let mut wide = null_mut();
        assert_ne!(
            unsafe { ConvertSidToStringSidW(sid.as_ptr(), &mut wide) },
            0
        );
        let len = (0..)
            .find(|&index| unsafe { *wide.add(index) } == 0)
            .unwrap();
        let text = String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(wide, len) });
        unsafe { LocalFree(wide.cast()) };
        text
    }

    impl Fixture {
        pub(crate) fn new() -> Self {
            Self::with_acl(|sid| format!("(A;;GA;;;{sid})"))
        }

        pub(crate) fn with_acl(acl: impl FnOnce(&str) -> String) -> Self {
            let dir = TestDir::new();
            let name = format!(r"\\.\pipe\mobe-{:032x}", unique_id());
            let endpoint = dir.path().join("daemon.sock");
            let sid = account_sid();
            let sddl: Vec<_> = format!("O:{sid}D:{}", acl(&sid))
                .encode_utf16()
                .chain([0])
                .collect();
            let mut descriptor = null_mut();
            assert_ne!(
                unsafe {
                    ConvertStringSecurityDescriptorToSecurityDescriptorW(
                        sddl.as_ptr(),
                        1,
                        &mut descriptor,
                        null_mut(),
                    )
                },
                0
            );
            let attrs = SECURITY_ATTRIBUTES {
                nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
                lpSecurityDescriptor: descriptor,
                bInheritHandle: 0,
            };
            let wide_name: Vec<_> = name.encode_utf16().chain([0]).collect();
            let pipe = unsafe {
                CreateNamedPipeW(
                    wide_name.as_ptr(),
                    PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                    1,
                    65536,
                    65536,
                    0,
                    &attrs,
                )
            };
            let error = io::Error::last_os_error();
            unsafe { LocalFree(descriptor) };
            assert_ne!(pipe, INVALID_HANDLE_VALUE, "{error}");
            let pipe = unsafe { OwnedHandle::from_raw_handle(pipe) };
            let contents = serde_json::json!({"transport": "windows-pipe-v1", "pipe": name});
            fs::write(&endpoint, contents.to_string()).unwrap();
            Self {
                endpoint,
                name,
                pipe,
                _dir: dir,
            }
        }

        pub(crate) fn accept(self) -> LocalIpcStream {
            LocalIpcStream(Stream(self.pipe))
        }
    }
}

pub(super) fn connected(fixture: &Fixture) -> LocalIpcStream {
    LocalIpcStream::connect(
        &fixture.endpoint,
        deadline(LONG),
        &CancellationToken::new().unwrap(),
    )
    .unwrap()
}

pub(super) fn read_exact(stream: &LocalIpcStream, mut buffer: &mut [u8], until: Instant) {
    let token = CancellationToken::new().unwrap();
    while !buffer.is_empty() {
        let count = stream.read(buffer, until, &token).unwrap();
        buffer = &mut buffer[count..];
    }
}

#[test]
fn same_user_byte_stream_both_directions_then_disconnect() {
    let fixture = Fixture::new();
    let client = connected(&fixture);
    let server = fixture.accept();
    let token = CancellationToken::new().unwrap();
    let end = deadline(LONG);
    client.write_all(b"\x00\xffping", end, &token).unwrap();
    let mut request = [0; 6];
    read_exact(&server, &mut request, end);
    assert_eq!(&request, b"\x00\xffping");
    server.write_all(b"pong", end, &token).unwrap();
    let mut reply = [0; 4];
    read_exact(&client, &mut reply, end);
    assert_eq!(&reply, b"pong");
    drop(server);
    assert!(matches!(
        client.read(&mut reply, end, &token),
        Err(Error::Disconnected)
    ));
    let failure = client.write_all(b"x", end, &token).unwrap_err();
    assert!(matches!(failure.cause, Error::Disconnected));
    assert_eq!(failure.written, 0);
}

#[test]
fn read_timeout_and_cross_thread_cancel_leave_no_pending_read() {
    let fixture = Fixture::new();
    let client = connected(&fixture);
    let server = fixture.accept();
    let token = CancellationToken::new().unwrap();
    assert!(matches!(
        client.read(&mut [0], deadline(SHORT), &token),
        Err(Error::TimedOut)
    ));
    let (ready_tx, ready_rx) = mpsc::channel();
    let (result_tx, result_rx) = mpsc::channel();
    let stop = token.clone();
    let worker = thread::spawn(move || {
        ready_tx.send(()).unwrap();
        result_tx
            .send(client.read(&mut [0], deadline(LONG), &stop))
            .unwrap();
        client
    });
    ready_rx.recv_timeout(LONG).unwrap();
    assert!(matches!(
        result_rx.recv_timeout(Duration::from_millis(60)),
        Err(mpsc::RecvTimeoutError::Timeout)
    ));
    token.cancel().unwrap();
    assert!(matches!(
        result_rx.recv_timeout(Duration::from_secs(2)).unwrap(),
        Err(Error::Cancelled)
    ));
    let client = worker.join().unwrap();
    let end = deadline(LONG);
    server
        .write_all(b"fresh", end, &CancellationToken::new().unwrap())
        .unwrap();
    let mut fresh = [0; 5];
    read_exact(&client, &mut fresh, end);
    assert_eq!(&fresh, b"fresh");
}

#[test]
fn backpressured_write_reports_the_confirmed_prefix() {
    let fixture = Fixture::new();
    let client = connected(&fixture);
    let server = fixture.accept();
    let token = CancellationToken::new().unwrap();
    let data = vec![0x7e; 4 * 1024 * 1024];
    let error = client
        .write_all(&data, deadline(SHORT), &token)
        .unwrap_err();
    assert!(matches!(error.cause, Error::TimedOut), "{error:?}");
    assert!((1..data.len()).contains(&error.written), "{error:?}");
    let mut prefix = vec![0; error.written];
    read_exact(&server, &mut prefix, deadline(LONG));
    assert_eq!(prefix, data[..error.written]);
    #[cfg(unix)]
    {
        drop(client);
        assert!(!error.progress_uncertain);
        assert!(matches!(
            server.read(&mut [0], deadline(LONG), &token),
            Err(Error::Disconnected)
        ));
    }
}

#[test]
fn backpressured_write_can_be_cancelled_after_real_progress() {
    let fixture = Fixture::new();
    let client = connected(&fixture);
    let server = fixture.accept();
    let token = CancellationToken::new().unwrap();
    let stop = token.clone();
    let (done_tx, done_rx) = mpsc::channel();
    let worker = thread::spawn(move || {
        let data = vec![0x5b; 8 * 1024 * 1024];
        done_tx
            .send(client.write_all(&data, deadline(LONG), &stop))
            .unwrap();
        client
    });
    let mut prefix = [0; 4096];
    read_exact(&server, &mut prefix, deadline(LONG));
    assert_eq!(prefix, [0x5b; 4096]);
    token.cancel().unwrap();
    let error = done_rx
        .recv_timeout(Duration::from_secs(2))
        .unwrap()
        .unwrap_err();
    assert!(matches!(error.cause, Error::Cancelled), "{error:?}");
    assert!(
        (4096..8 * 1024 * 1024).contains(&error.written),
        "{error:?}"
    );
    drop(worker.join().unwrap());
}

#[cfg(any(target_os = "linux", windows))]
#[test]
fn busy_connection_uses_the_deadline_and_wakes_on_cancel() {
    let fixture = Fixture::new();
    let _occupied = connected(&fixture);
    let token = CancellationToken::new().unwrap();
    assert!(matches!(
        LocalIpcStream::connect(&fixture.endpoint, deadline(SHORT), &token),
        Err(Error::TimedOut)
    ));
    let (ready_tx, ready_rx) = mpsc::channel();
    let (result_tx, result_rx) = mpsc::channel();
    let endpoint = fixture.endpoint.clone();
    let stop = token.clone();
    let worker = thread::spawn(move || {
        ready_tx.send(()).unwrap();
        result_tx
            .send(LocalIpcStream::connect(endpoint, deadline(LONG), &stop))
            .unwrap();
    });
    ready_rx.recv_timeout(LONG).unwrap();
    assert!(matches!(
        result_rx.recv_timeout(Duration::from_millis(60)),
        Err(mpsc::RecvTimeoutError::Timeout)
    ));
    token.cancel().unwrap();
    assert!(matches!(
        result_rx.recv_timeout(Duration::from_secs(2)).unwrap(),
        Err(Error::Cancelled)
    ));
    worker.join().unwrap();
}

#[test]
fn expired_and_precancelled_connect_do_not_check_the_endpoint() {
    let directory = TestDir::new();
    let missing = directory.path().join("daemon.sock");
    let token = CancellationToken::new().unwrap();
    assert!(matches!(
        LocalIpcStream::connect(&missing, Instant::now(), &token),
        Err(Error::TimedOut)
    ));
    token.cancel().unwrap();
    assert!(matches!(
        LocalIpcStream::connect(missing, deadline(LONG), &token),
        Err(Error::Cancelled)
    ));
}
