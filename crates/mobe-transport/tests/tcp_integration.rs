use std::net::{Ipv4Addr, TcpListener};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::time::Duration;

use mobe_transport::{SampleKind, Sink, Transport, TransportConfig, TransportSample};

struct ChannelSink(SyncSender<TransportSample>);

impl Sink for ChannelSink {
    fn send(&self, sample: TransportSample) {
        let _ = self.0.send(sample);
    }
}

fn tcp_listener() -> (Transport, String) {
    let probe = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);
    let endpoint = format!("tcp/{LOCALHOST}:{port}", LOCALHOST = Ipv4Addr::LOCALHOST);
    let listener = Transport::new(TransportConfig {
        listen: vec![endpoint.clone()],
        ..TransportConfig::default()
    });
    (listener, endpoint)
}

#[test]
fn tcp_sessions_put_and_deliver_samples_with_generation() {
    let (listener, endpoint) = tcp_listener();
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
