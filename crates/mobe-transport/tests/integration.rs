#![cfg(unix)]

use std::sync::mpsc::{sync_channel, SyncSender};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use mobe_transport::{SampleKind, Sink, Transport, TransportConfig, TransportSample};

struct ChannelSink(SyncSender<TransportSample>);

impl Sink for ChannelSink {
    fn send(&self, sample: TransportSample) {
        let _ = self.0.send(sample);
    }
}

fn socket_path() -> std::path::PathBuf {
    let suffix = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    std::env::temp_dir().join(format!("mobe-transport-{suffix}.sock"))
}

fn unix_listener() -> (Transport, String, std::path::PathBuf) {
    let socket = socket_path();
    let endpoint = format!("unixsock-stream/{}", socket.display());
    let listener = Transport::new(TransportConfig {
        listen: vec![endpoint.clone()],
        ..TransportConfig::default()
    });
    (listener, endpoint, socket)
}

#[test]
fn unix_sessions_put_and_deliver_samples_with_generation() {
    let (listener, endpoint, socket) = unix_listener();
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
    let _ = std::fs::remove_file(socket);
}

#[test]
fn unix_sessions_query_a_single_reply_with_payload() {
    let (listener, endpoint, socket) = unix_listener();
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
        .query(
            "mobe/v1/org/request/node",
            b"request",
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
    let _ = std::fs::remove_file(socket);
}
