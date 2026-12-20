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

#[test]
fn unix_sessions_put_and_deliver_samples_with_generation() {
    let socket = socket_path();
    let endpoint = format!("unixsock-stream/{}", socket.display());
    let listener_config = TransportConfig {
        listen: vec![endpoint.clone()],
        ..TransportConfig::default()
    };
    let client_config = TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    };
    let listener = Transport::new(listener_config);
    let (sender, receiver) = sync_channel(1);
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/message",
            std::sync::Arc::new(ChannelSink(sender)),
            23,
        )
        .unwrap();
    let client = Transport::new(client_config);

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
