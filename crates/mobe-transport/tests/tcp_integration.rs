use std::net::{Ipv4Addr, TcpListener};
use std::sync::mpsc::{sync_channel, SyncSender};
use std::thread;
use std::time::Duration;

use mobe_transport::{SampleKind, SessionState, Sink, Transport, TransportConfig, TransportSample};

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

const BLOCKED: &str = "mobe/v1/msg/status/blocked";
const BLOCKED_QUERY: &str = "mobe/v1/org/fs/blob/blocked";
const OTHER: &str = "mobe/v1/msg/status/other";
const NESTED: &str = "mobe/v1/org/fs/blob/nested";
const MESSAGE: &str = "mobe/v1/inbox/actor/message";
const PROGRESS: Duration = Duration::from_secs(2);
const QUERY_TIMEOUT: Duration = Duration::from_secs(8);

fn check_outgoing_progress(replace: bool) {
    let (server, endpoint) = tcp_listener();
    let (entered, ready) = sync_channel(1);
    let (release, resume) = sync_channel::<()>(0);
    let resume = std::sync::Mutex::new(resume);
    let block = move || {
        let _ = entered.send(());
        let _ = resume.lock().unwrap().recv_timeout(QUERY_TIMEOUT);
        b"late".to_vec()
    };
    let _blocked = if replace {
        server.declare_queryable(BLOCKED, Box::new(move |_| Ok(Some(block()))), 1)
    } else {
        server.declare_query_handler(
            BLOCKED_QUERY,
            Box::new(move |key, _| Ok(vec![(key.to_owned(), block())])),
            1,
        )
    }
    .unwrap();
    let _other = server
        .declare_queryable(OTHER, Box::new(|_| Ok(Some(b"ready".to_vec()))), 1)
        .unwrap();
    let (sent, delivered) = sync_channel(1);
    let _subscriber = server
        .subscribe(MESSAGE, std::sync::Arc::new(ChannelSink(sent)), 1)
        .unwrap();
    let client = Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    });

    thread::scope(|scope| {
        let (answered, result) = sync_channel(1);
        let client = &client;
        scope.spawn(move || {
            let mut errors = Vec::new();
            let samples = if replace {
                client.get(BLOCKED, QUERY_TIMEOUT, Some(&mut errors), true)
            } else {
                client.query(
                    BLOCKED_QUERY,
                    b"request",
                    QUERY_TIMEOUT,
                    Some(&mut errors),
                    true,
                )
            };
            let _ = answered.send((samples, errors));
        });
        let outcome = (|| {
            ready.recv_timeout(PROGRESS)?;
            let (progress, done) = sync_channel(1);
            scope.spawn(move || {
                assert_eq!(client.health().state, SessionState::Open);
                assert_eq!(client.callback_overflow_count(), 0);
                client.query_status();
                client.link_diagnostic_counters();
                client.put(MESSAGE, b"sent while waiting").unwrap();
                let _declaration = client
                    .declare_queryable("mobe/v1/msg/status/new", Box::new(|_| Ok(None)), 83)
                    .unwrap();
                let samples = client.get(OTHER, PROGRESS, None, true).unwrap();
                assert_eq!(samples[0].payload, b"ready");
                assert_eq!(samples[0].generation, 1);
                let key = "mobe/v1/liveliness/actor/active";
                let _token = client.declare_liveliness(key, 83).unwrap();
                let live = client.get_liveliness(key, PROGRESS).unwrap();
                assert!(live
                    .iter()
                    .any(|sample| sample.key == key && sample.generation == 1));
                let _ = progress.send(());
            });
            done.recv_timeout(PROGRESS)?;
            assert_eq!(
                delivered.recv_timeout(PROGRESS)?.payload,
                b"sent while waiting"
            );

            let (changed, finished) = sync_channel(1);
            scope.spawn(move || {
                let change = if replace {
                    client.reconfigure_connect(Vec::new())
                } else {
                    client.close(Some(PROGRESS))
                };
                let _ = changed.send(change);
            });
            finished.recv_timeout(PROGRESS)?.unwrap();
            let (samples, errors) = result.recv_timeout(PROGRESS)?;
            assert!(samples.unwrap().is_empty());
            assert!(errors.is_empty());
            if replace {
                assert_eq!(client.health().generation, 1);
            } else {
                assert_eq!(client.health().state, SessionState::Closed);
            }
            Ok::<_, std::sync::mpsc::RecvTimeoutError>(())
        })();
        drop(release);
        outcome.expect("outgoing query still held up transport progress");
    });
}

#[test]
fn outgoing_query_does_not_block_operations_or_close() {
    check_outgoing_progress(false);
}

#[test]
fn outgoing_get_does_not_block_operations_or_reconfigure() {
    check_outgoing_progress(true);
}

#[test]
fn handler_can_query_and_publish_on_its_own_session() {
    let client = std::sync::Arc::new(Transport::new(TransportConfig::default()));
    let _other = client
        .declare_query_handler(
            NESTED,
            Box::new(|key, payload| {
                assert_eq!(payload, Some(&b"nested request"[..]));
                Ok(vec![(key.to_owned(), b"nested".to_vec())])
            }),
            1,
        )
        .unwrap();
    let (sent, delivered) = sync_channel(1);
    let _subscriber = client
        .subscribe(MESSAGE, std::sync::Arc::new(ChannelSink(sent)), 1)
        .unwrap();
    let reentrant = client.clone();
    let _handler = client
        .declare_queryable(
            BLOCKED,
            Box::new(move |_| {
                let answers = reentrant.query(NESTED, b"nested request", PROGRESS, None, true)?;
                reentrant.put(MESSAGE, b"published from handler")?;
                Ok(answers.into_iter().next().map(|sample| sample.payload))
            }),
            1,
        )
        .unwrap();
    let replies = client.get(BLOCKED, PROGRESS, None, true).unwrap();
    assert_eq!(
        replies.first().map(|reply| reply.payload.as_slice()),
        Some(&b"nested"[..])
    );
    assert_eq!(
        delivered.recv_timeout(PROGRESS).unwrap().payload,
        b"published from handler"
    );
}
