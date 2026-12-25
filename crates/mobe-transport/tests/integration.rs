#![cfg(unix)]

use std::fs::{self, DirBuilder};
use std::io::ErrorKind;
use std::os::unix::fs::DirBuilderExt;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{SyncSender, sync_channel};
use std::time::Duration;

use mobe_transport::{SampleKind, Sink, Transport, TransportConfig, TransportSample};

struct ChannelSink(SyncSender<TransportSample>);

impl Sink for ChannelSink {
    fn send(&self, sample: TransportSample) {
        let _ = self.0.send(sample);
    }
}

struct SocketDir(PathBuf);

impl SocketDir {
    fn new() -> Self {
        static NEXT_SOCKET: AtomicUsize = AtomicUsize::new(0);
        loop {
            let pid = std::process::id();
            let serial = NEXT_SOCKET.fetch_add(1, Ordering::Relaxed);
            let directory = PathBuf::from(format!("/tmp/mobe-r-{pid}-{serial}"));
            match DirBuilder::new().mode(0o700).create(&directory) {
                Ok(()) => return Self(directory),
                Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
                Err(error) => panic!("could not reserve {}: {error}", directory.display()),
            }
        }
    }
}

impl Drop for SocketDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn unix_listener() -> (SocketDir, Transport, String) {
    let directory = SocketDir::new();
    let socket = directory.0.join("s.sock");
    let endpoint = format!("unixsock-stream/{}", socket.display());
    let listener = Transport::new(TransportConfig {
        listen: vec![endpoint.clone()],
        ..TransportConfig::default()
    });
    (directory, listener, endpoint)
}

#[test]
fn unix_sessions_put_and_deliver_samples_with_generation() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let (sender, receiver) = sync_channel(1);
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/message",
            std::sync::Arc::new(ChannelSink(sender)),
            23,
        )
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });

    client
        .put("mobe/v1/inbox/actor/message", b"payload")
        .unwrap();
    let sample = receiver.recv_timeout(Duration::from_secs(5)).unwrap();

    assert_eq!(sample.key, "mobe/v1/inbox/actor/message");
    assert_eq!(sample.payload, b"payload");
    assert_eq!(sample.kind, SampleKind::Put);
    assert_eq!(sample.generation, 23);

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn unix_sessions_query_a_single_reply_with_payload() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let mut registration = listener
        .declare_queryable(
            "mobe/v1/org/request/node",
            Box::new(|key| {
                assert_eq!(key, "mobe/v1/org/request/node");
                Ok(Some(b"reply".to_vec()))
            }),
            31,
        )
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });

    let samples = client
        .get(
            "mobe/v1/org/request/node",
            Duration::from_secs(5),
            None,
            false,
        )
        .unwrap();

    assert_eq!(samples.len(), 1);
    assert_eq!(samples[0].key, "mobe/v1/org/request/node");
    assert_eq!(samples[0].payload, b"reply");
    assert_eq!(samples[0].kind, SampleKind::Put);

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn unix_sessions_query_multiple_intersecting_replies() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let mut registration = listener
        .declare_query_handler(
            "mobe/v1/org/fs/blob/*",
            Box::new(|key, payload| {
                assert_eq!(key, "mobe/v1/org/fs/blob/*");
                assert_eq!(payload, Some(b"request".as_slice()));
                Ok(vec![
                    ("mobe/v1/org/fs/blob/one".to_owned(), b"one".to_vec()),
                    ("mobe/v1/org/fs/blob/two".to_owned(), b"two".to_vec()),
                ])
            }),
            37,
        )
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });

    let samples = client
        .query(
            "mobe/v1/org/fs/blob/*",
            b"request",
            Duration::from_secs(5),
            None,
            true,
        )
        .unwrap();

    assert_eq!(samples.len(), 2);
    assert!(samples.iter().any(|sample| sample.payload == b"one"));
    assert!(samples.iter().any(|sample| sample.payload == b"two"));

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn unix_query_handler_error_replies_once_without_rerunning_handler() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let calls = Arc::new(AtomicUsize::new(0));
    let handler_calls = Arc::clone(&calls);
    let mut registration = listener
        .declare_queryable(
            "mobe/v1/org/request/node",
            Box::new(move |_| {
                handler_calls.fetch_add(1, Ordering::SeqCst);
                Err(mobe_transport::TransportError::Native(
                    "handler failed".to_owned(),
                ))
            }),
            43,
        )
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });
    let mut errors = Vec::new();

    let samples = client
        .get(
            "mobe/v1/org/request/node",
            Duration::from_secs(5),
            Some(&mut errors),
            false,
        )
        .unwrap();

    assert!(samples.is_empty());
    assert_eq!(errors, vec!["QUERY_HANDLER_FAILED"]);
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    assert_eq!(
        listener.event_count(mobe_transport::TransportEvent::QueryableCallbackFailed),
        1
    );

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn unix_query_handler_reports_disjoint_reply_after_valid_reply() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let mut registration = listener
        .declare_query_handler(
            "mobe/v1/org/fs/blob/*",
            Box::new(|_, _| {
                Ok(vec![
                    ("mobe/v1/org/fs/blob/one".to_owned(), b"one".to_vec()),
                    ("mobe/v1/org/request/node".to_owned(), b"wrong".to_vec()),
                ])
            }),
            47,
        )
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });
    let mut errors = Vec::new();

    let samples = client
        .query(
            "mobe/v1/org/fs/blob/*",
            b"request",
            Duration::from_secs(5),
            Some(&mut errors),
            true,
        )
        .unwrap();

    assert_eq!(samples.len(), 1);
    assert_eq!(samples[0].key, "mobe/v1/org/fs/blob/one");
    assert_eq!(samples[0].payload, b"one");
    assert_eq!(errors, vec!["QUERY_HANDLER_FAILED"]);
    assert_eq!(
        listener.event_count(mobe_transport::TransportEvent::QueryableCallbackFailed),
        1
    );

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn unix_liveliness_history_and_delete_events_keep_generation() {
    let (_socket_dir, listener, endpoint) = unix_listener();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });
    let mut token = client
        .declare_liveliness("mobe/v1/liveliness/actor/actor", 1)
        .unwrap();
    let (sender, receiver) = sync_channel(2);
    let mut observer = listener
        .observe_liveliness(
            "mobe/v1/liveliness/actor/*",
            std::sync::Arc::new(ChannelSink(sender)),
            true,
            42,
        )
        .unwrap();

    let appeared = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
    assert_eq!(appeared.key, "mobe/v1/liveliness/actor/actor");
    assert_eq!(appeared.kind, SampleKind::Put);
    assert_eq!(appeared.generation, 42);

    let current = listener
        .get_liveliness("mobe/v1/liveliness/actor/*", Duration::from_secs(5))
        .unwrap();
    assert!(
        current
            .iter()
            .any(|sample| sample.key == "mobe/v1/liveliness/actor/actor")
    );

    token.close();
    let disappeared = receiver.recv_timeout(Duration::from_secs(5)).unwrap();
    assert_eq!(disappeared.key, "mobe/v1/liveliness/actor/actor");
    assert_eq!(disappeared.kind, SampleKind::Delete);
    assert_eq!(disappeared.generation, 42);

    observer.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}
