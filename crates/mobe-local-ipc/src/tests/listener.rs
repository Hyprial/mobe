//! One-peer test listeners with the smallest queue each platform offers. The
//! Windows pipe names the current user as owner, as the daemon does; an
//! elevated process would otherwise create it owned by Administrators.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

pub(super) use imp::{alter, Listener, Peer, NO_HANDLE};

#[cfg(windows)]
pub(super) use imp::hint;

struct Directory(PathBuf);

impl Directory {
    fn new() -> Self {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let serial = NEXT.fetch_add(1, Ordering::Relaxed);
        let name = format!("mobe-ipc-{}-{serial}", std::process::id());
        let path = std::env::temp_dir().join(name);
        std::fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn endpoint(&self) -> PathBuf {
        self.0.join("s")
    }
}

impl Drop for Directory {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[cfg(unix)]
mod imp {
    use super::{Directory, Path, PathBuf};
    use crate::Connection;
    use std::os::fd::{AsRawFd, RawFd};
    use std::os::unix::net::{UnixListener, UnixStream};

    pub(crate) type Peer = UnixStream;
    pub(crate) const NO_HANDLE: RawFd = -1;

    pub(crate) fn alter(identity: &mut u32) {
        *identity ^= 1;
    }

    pub(crate) struct Listener {
        socket: UnixListener,
        endpoint: PathBuf,
        _directory: Directory,
    }

    impl Listener {
        pub(crate) fn new() -> Self {
            let directory = Directory::new();
            let endpoint = directory.endpoint();
            let socket = UnixListener::bind(&endpoint).unwrap();
            assert_eq!(unsafe { libc::listen(socket.as_raw_fd(), 1) }, 0);
            Self {
                socket,
                endpoint,
                _directory: directory,
            }
        }

        pub(crate) fn endpoint(&self) -> &Path {
            &self.endpoint
        }

        pub(crate) fn accept(&self) -> Peer {
            self.socket.accept().unwrap().0
        }

        pub(crate) fn release(&mut self, held: Vec<Connection>) {
            for client in held {
                drop(self.accept());
                drop(client);
            }
        }
    }
}

#[cfg(windows)]
mod imp {
    use super::{Directory, Path, PathBuf};
    use crate::{platform, Connection};
    use std::fs::File;
    use std::io;
    use std::os::windows::io::{AsRawHandle, FromRawHandle};
    use std::ptr::null_mut;
    use std::sync::Mutex;
    use windows_sys::Win32::Foundation::{
        ERROR_NO_DATA, ERROR_PIPE_CONNECTED, HANDLE, INVALID_HANDLE_VALUE,
    };
    use windows_sys::Win32::Security::{
        InitializeSecurityDescriptor, SetSecurityDescriptorDacl, SetSecurityDescriptorOwner,
        SECURITY_ATTRIBUTES, SECURITY_DESCRIPTOR,
    };
    use windows_sys::Win32::Storage::FileSystem::PIPE_ACCESS_DUPLEX;
    use windows_sys::Win32::System::Pipes::{ConnectNamedPipe, CreateNamedPipeW};

    pub(crate) type Peer = File;
    pub(crate) const NO_HANDLE: HANDLE = null_mut();

    pub(crate) fn alter(identity: &mut Vec<u8>) {
        *identity.last_mut().unwrap() ^= 1;
    }

    pub(crate) fn hint(nonce: &str) -> String {
        format!(r#"{{"transport": "windows-pipe-v1", "pipe": "\\\\.\\pipe\\mobe-{nonce}"}}"#)
    }

    pub(crate) struct Listener {
        pipe: Mutex<Option<File>>,
        name: String,
        endpoint: PathBuf,
        _directory: Directory,
    }

    impl Listener {
        pub(crate) fn new() -> Self {
            let directory = Directory::new();
            let endpoint = directory.endpoint();
            let nonce = format!("{:032x}", endpoint_number(&directory.0));
            std::fs::write(&endpoint, hint(&nonce)).unwrap();
            let name = format!(r"\\.\pipe\mobe-{nonce}");
            Self {
                pipe: Mutex::new(Some(create(&name))),
                name,
                endpoint,
                _directory: directory,
            }
        }

        pub(crate) fn endpoint(&self) -> &Path {
            &self.endpoint
        }

        pub(crate) fn accept(&self) -> Peer {
            let pipe = self.pipe.lock().unwrap().take().unwrap();
            if unsafe { ConnectNamedPipe(pipe.as_raw_handle(), null_mut()) } == 0 {
                let code = io::Error::last_os_error().raw_os_error().unwrap() as u32;
                assert!(
                    matches!(code, ERROR_PIPE_CONNECTED | ERROR_NO_DATA),
                    "{code}"
                );
            }
            pipe
        }

        pub(crate) fn release(&mut self, held: Vec<Connection>) {
            drop(held);
            let pipe = self.pipe.get_mut().unwrap();
            drop(pipe.take());
            *pipe = Some(create(&self.name));
        }
    }

    fn endpoint_number(directory: &Path) -> u128 {
        let name = directory.file_name().unwrap().to_str().unwrap();
        name.split('-')
            .filter_map(|part| part.parse::<u128>().ok())
            .fold(0, |number, part| (number << 64) | part)
    }

    fn create(name: &str) -> File {
        let wide: Vec<u16> = name.encode_utf16().chain([0]).collect();
        let mut owner = platform::own_identity().unwrap();
        let mut descriptor = SECURITY_DESCRIPTOR::default();
        let pointer = (&raw mut descriptor).cast();
        let pipe = unsafe {
            assert_ne!(InitializeSecurityDescriptor(pointer, 1), 0);
            let sid = owner.as_mut_ptr().cast();
            assert_ne!(SetSecurityDescriptorOwner(pointer, sid, 0), 0);
            assert_ne!(SetSecurityDescriptorDacl(pointer, 1, null_mut(), 0), 0);
            let attributes = SECURITY_ATTRIBUTES {
                nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
                lpSecurityDescriptor: pointer,
                bInheritHandle: 0,
            };
            CreateNamedPipeW(
                wide.as_ptr(),
                PIPE_ACCESS_DUPLEX,
                0,
                1,
                65536,
                65536,
                0,
                &attributes,
            )
        };
        let error = io::Error::last_os_error();
        assert_ne!(pipe, INVALID_HANDLE_VALUE, "{error}");
        unsafe { File::from_raw_handle(pipe) }
    }
}
