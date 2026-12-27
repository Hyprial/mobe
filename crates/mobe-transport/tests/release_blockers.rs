use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex, Weak};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::{
    SampleKind, Sink, Transport, TransportConfig, TransportError, TransportEvent, TransportResult,
    TransportSample,
};

struct ReentrantSink {
    transport: Weak<Transport>,
    key: &'static str,
    payload: &'static [u8],
    sent: Arc<AtomicBool>,
}

impl Sink for ReentrantSink {
    fn send(&self, _sample: TransportSample) {
        if !self.sent.swap(true, Ordering::AcqRel) {
            self.transport
                .upgrade()
                .expect("transport remains alive")
                .put(self.key, self.payload)
                .expect("reentrant put succeeds");
        }
    }
}

struct PanicOnceSink {
    panicked: AtomicBool,
    received: Arc<AtomicUsize>,
}

impl Sink for PanicOnceSink {
    fn send(&self, _sample: TransportSample) {
        if !self.panicked.swap(true, Ordering::AcqRel) {
            panic!("callback failure");
        }
        self.received.fetch_add(1, Ordering::AcqRel);
    }
}

fn tcp_listener() -> (Arc<Transport>, String) {
    let probe = std::net::TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0)).unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);
    let endpoint = format!("tcp/127.0.0.1:{port}");
    let listener = Arc::new(Transport::new(TransportConfig {
        listen: vec![endpoint.clone()],
        ..TransportConfig::default()
    }));
    (listener, endpoint)
}

fn client(endpoint: String) -> Transport {
    Transport::new(TransportConfig {
        connect: vec![endpoint],
        ..TransportConfig::default()
    })
}

#[test]
fn callback_can_put_back_through_the_same_transport() {
    let (listener, endpoint) = tcp_listener();
    let sent = Arc::new(AtomicBool::new(false));
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/message",
            Arc::new(ReentrantSink {
                transport: Arc::downgrade(&listener),
                key: "mobe/v1/inbox/actor/message",
                payload: b"second",
                sent: Arc::clone(&sent),
            }),
            1,
        )
        .unwrap();
    let client = client(endpoint);

    client.put("mobe/v1/inbox/actor/message", b"first").unwrap();

    for _ in 0..100 {
        if sent.load(Ordering::Acquire) {
            break;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!(sent.load(Ordering::Acquire));

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn query_handler_can_query_its_own_transport() {
    let (listener, endpoint) = tcp_listener();
    let mut nested_registration = listener
        .declare_queryable(
            "mobe/v1/msg/status/**",
            Box::new(|_| Ok(Some(b"nested".to_vec()))),
            2,
        )
        .unwrap();
    let calls = Arc::new(AtomicUsize::new(0));
    let calls_for_handler = Arc::clone(&calls);
    let nested_error = Arc::new(Mutex::new(None));
    let nested_error_for_handler = Arc::clone(&nested_error);
    let listener_ref = Arc::downgrade(&listener);
    let mut registration = listener
        .declare_queryable(
            "mobe/v1/org/request/node",
            Box::new(move |_| {
                calls_for_handler.fetch_add(1, Ordering::AcqRel);
                let transport = listener_ref.upgrade().expect("transport remains alive");
                let samples = match transport.get(
                    "mobe/v1/msg/status/node",
                    Duration::from_millis(100),
                    None,
                    false,
                ) {
                    Ok(samples) => samples,
                    Err(error) => {
                        *nested_error_for_handler.lock().unwrap() = Some(error.to_string());
                        return Err(error);
                    }
                };
                Ok(Some(samples.len().to_string().into_bytes()))
            }),
            2,
        )
        .unwrap();
    let client = client(endpoint);

    let mut errors = Vec::new();
    let samples = client
        .get(
            "mobe/v1/org/request/node",
            Duration::from_secs(2),
            Some(&mut errors),
            false,
        )
        .unwrap();
    assert_eq!(calls.load(Ordering::Acquire), 1);
    assert!(
        nested_error.lock().unwrap().is_none(),
        "nested error: {nested_error:?}"
    );
    assert!(errors.is_empty(), "query errors: {errors:?}");
    assert_eq!(samples.len(), 1);

    registration.close();
    nested_registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn callback_failure_is_recorded_and_lane_delivers_later_samples() {
    let (listener, endpoint) = tcp_listener();
    let received = Arc::new(AtomicUsize::new(0));
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/message",
            Arc::new(PanicOnceSink {
                panicked: AtomicBool::new(false),
                received: Arc::clone(&received),
            }),
            3,
        )
        .unwrap();
    let client = client(endpoint);

    client.put("mobe/v1/inbox/actor/message", b"first").unwrap();
    client
        .put("mobe/v1/inbox/actor/message", b"second")
        .unwrap();

    for _ in 0..100 {
        if received.load(Ordering::Acquire) > 0 {
            break;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!(received.load(Ordering::Acquire) > 0);
    assert_eq!(
        listener.event_count(TransportEvent::SubscriberCallbackFailed),
        1
    );

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn query_handler_failure_returns_contract_error_without_rerun() {
    let (listener, endpoint) = tcp_listener();
    let calls = Arc::new(AtomicUsize::new(0));
    let calls_for_handler = Arc::clone(&calls);
    let mut registration = listener
        .declare_queryable(
            "mobe/v1/org/request/node",
            Box::new(move |_| {
                calls_for_handler.fetch_add(1, Ordering::AcqRel);
                Err(TransportError::Native("handler failed".to_owned()))
            }),
            4,
        )
        .unwrap();
    let client = client(endpoint);
    let mut errors = Vec::new();

    let samples = client
        .get(
            "mobe/v1/org/request/node",
            Duration::from_secs(2),
            Some(&mut errors),
            false,
        )
        .unwrap();
    assert!(samples.is_empty());
    assert_eq!(errors, vec!["QUERY_HANDLER_FAILED"]);
    assert_eq!(calls.load(Ordering::Acquire), 1);
    assert_eq!(
        listener.event_count(TransportEvent::QueryableCallbackFailed),
        1
    );

    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

struct ParkingOrderSink {
    park_payload: &'static [u8],
    entered: SyncSender<()>,
    release: Mutex<Receiver<()>>,
    delivered: SyncSender<Vec<u8>>,
}

impl Sink for ParkingOrderSink {
    fn send(&self, sample: TransportSample) {
        if sample.payload == self.park_payload {
            let _ = self.entered.send(());
            let _ = self
                .release
                .lock()
                .unwrap()
                .recv_timeout(Duration::from_secs(5));
        }
        let _ = self.delivered.send(sample.payload);
    }
}

struct SimpleChannelSink(SyncSender<TransportSample>);

impl Sink for SimpleChannelSink {
    fn send(&self, sample: TransportSample) {
        let _ = self.0.send(sample);
    }
}

struct ReentrantLivelinessSink {
    transport: Weak<Transport>,
    armed: Arc<AtomicBool>,
    put_key: &'static str,
    put_results: SyncSender<Result<(), TransportError>>,
}

impl Sink for ReentrantLivelinessSink {
    fn send(&self, sample: TransportSample) {
        if sample.kind == SampleKind::Put && self.armed.load(Ordering::Acquire) {
            if let Some(transport) = self.transport.upgrade() {
                let result = transport.put(self.put_key, sample.key.as_bytes());
                let _ = self.put_results.send(result);
            }
        }
    }
}

fn wait_pair_ready(listener: &Transport, client: &Transport) {
    let key = "mobe/v1/msg/status/pair-ready";
    let mut registration = listener
        .declare_queryable(key, Box::new(|_| Ok(Some(b"ok".to_vec()))), 1)
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if let Ok(samples) = client.get(key, Duration::from_millis(200), None, false) {
            if !samples.is_empty() {
                registration.close();
                return;
            }
        }
        thread::sleep(Duration::from_millis(10));
    }
    registration.close();
    panic!("loopback transport pair did not connect within 5s");
}

#[test]
fn parked_subscriber_callback_does_not_block_delivery_and_keeps_fifo_order() {
    let (listener, endpoint) = tcp_listener();
    let (entered_tx, entered_rx) = sync_channel(1);
    let (release_tx, release_rx) = sync_channel(1);
    let (a_tx, a_rx) = sync_channel(4);
    let (b_tx, b_rx) = sync_channel(4);

    let key_a = "mobe/v1/inbox/actor/parked";
    let key_b = "mobe/v1/inbox/actor/unblocked";
    let mut sub_a = listener
        .subscribe(
            key_a,
            Arc::new(ParkingOrderSink {
                park_payload: b"first",
                entered: entered_tx,
                release: Mutex::new(release_rx),
                delivered: a_tx,
            }),
            1,
        )
        .unwrap();
    let mut sub_b = listener
        .subscribe(key_b, Arc::new(SimpleChannelSink(b_tx)), 1)
        .unwrap();
    let client = client(endpoint);
    wait_pair_ready(&listener, &client);

    client.put(key_a, b"first").unwrap();
    entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();

    client.put(key_a, b"second").unwrap();
    client.put(key_b, b"other").unwrap();
    let other = b_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    assert_eq!(other.payload, b"other");

    release_tx.send(()).unwrap();
    let first = a_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    let second = a_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    assert_eq!(first, b"first");
    assert_eq!(second, b"second");

    sub_b.close();
    sub_a.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn full_subscriber_queue_is_reported_end_to_end() {
    let transport = Transport::new(TransportConfig {
        callback_queue_capacity: 2,
        ..TransportConfig::default()
    });
    let (overflow_tx, overflow_rx) = sync_channel(8);
    transport.set_event_sink(Arc::new(move |event| {
        if event == TransportEvent::SubscriberOverflow {
            overflow_tx.send(()).unwrap();
        }
    }));

    let (entered_tx, entered_rx) = sync_channel(1);
    let (release_tx, release_rx) = sync_channel(1);
    let (delivered_tx, delivered_rx) = sync_channel(8);
    let key = "mobe/v1/inbox/actor/overflow";
    let mut registration = transport
        .subscribe(
            key,
            Arc::new(ParkingOrderSink {
                park_payload: b"start",
                entered: entered_tx,
                release: Mutex::new(release_rx),
                delivered: delivered_tx,
            }),
            1,
        )
        .unwrap();

    transport.put(key, b"start").unwrap();
    entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();

    transport.put(key, b"q1").unwrap();
    transport.put(key, b"q2").unwrap();
    transport.put(key, b"dropped").unwrap();

    assert_eq!(transport.callback_overflow_count(), 1);
    assert_eq!(transport.event_count(TransportEvent::SubscriberOverflow), 1);
    assert_eq!(overflow_rx.recv_timeout(Duration::from_secs(5)), Ok(()));

    release_tx.send(()).unwrap();
    assert_eq!(
        delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        b"start"
    );
    assert_eq!(
        delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        b"q1"
    );
    assert_eq!(
        delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        b"q2"
    );
    assert_eq!(
        delivered_rx.recv_timeout(Duration::from_millis(100)),
        Err(RecvTimeoutError::Timeout)
    );
    assert_eq!(transport.query_overflow_count(), 0);
    assert!(overflow_rx.try_recv().is_err(), "one overflow, one event");

    registration.close();
    transport.reconfigure_connect(Vec::new()).unwrap();
    assert_eq!(transport.health().generation, 1);
    assert_eq!(transport.callback_overflow_count(), 1);

    let (entered_tx, entered_rx) = sync_channel(1);
    let (release_tx, release_rx) = sync_channel(1);
    let (delivered_tx, delivered_rx) = sync_channel(8);
    let mut registration = transport
        .subscribe(
            key,
            Arc::new(ParkingOrderSink {
                park_payload: b"start",
                entered: entered_tx,
                release: Mutex::new(release_rx),
                delivered: delivered_tx,
            }),
            2,
        )
        .unwrap();
    transport.put(key, b"start").unwrap();
    entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    for payload in [&b"q1"[..], &b"q2"[..], &b"dropped"[..]] {
        transport.put(key, payload).unwrap();
    }
    release_tx.send(()).unwrap();
    for (expected, actual) in [
        (
            &b"start"[..],
            delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        ),
        (
            &b"q1"[..],
            delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        ),
        (
            &b"q2"[..],
            delivered_rx.recv_timeout(Duration::from_secs(5)).unwrap(),
        ),
    ] {
        assert_eq!(actual.as_slice(), expected);
    }

    assert_eq!(transport.callback_overflow_count(), 2);
    assert_eq!(transport.query_overflow_count(), 0);

    registration.close();
    transport.close(Some(Duration::from_secs(5))).unwrap();
}

#[test]
fn liveliness_callback_putting_back_during_reconfigure_replay_does_not_deadlock() {
    let (listener_a, endpoint_a) = tcp_listener();
    let (listener_b, endpoint_b) = tcp_listener();
    let mut token_a = listener_a
        .declare_liveliness("mobe/v1/liveliness/actor/peer-a", 1)
        .unwrap();
    let mut token_b = listener_b
        .declare_liveliness("mobe/v1/liveliness/actor/peer-b", 1)
        .unwrap();

    let client = Arc::new(Transport::new(TransportConfig {
        connect: vec![endpoint_a],
        ..TransportConfig::default()
    }));
    let put_key = "mobe/v1/inbox/actor/reentry";
    let (inbox_tx, inbox_rx) = sync_channel(8);
    let (put_tx, put_rx) = sync_channel(8);
    let armed = Arc::new(AtomicBool::new(false));

    let mut sub_inbox = client
        .subscribe(put_key, Arc::new(SimpleChannelSink(inbox_tx)), 1)
        .unwrap();
    let mut self_token = client
        .declare_liveliness("mobe/v1/liveliness/actor/self", 1)
        .unwrap();
    let mut observer = client
        .observe_liveliness(
            "mobe/v1/liveliness/actor/*",
            Arc::new(ReentrantLivelinessSink {
                transport: Arc::downgrade(&client),
                armed: Arc::clone(&armed),
                put_key,
                put_results: put_tx,
            }),
            true,
            1,
        )
        .unwrap();
    wait_pair_ready(&listener_a, &client);

    armed.store(true, Ordering::Release);
    let (done_tx, done_rx) = sync_channel(1);
    let client_for_reconfigure = Arc::clone(&client);
    let next_endpoints = vec![endpoint_b];
    let handle = thread::spawn(move || {
        let result = client_for_reconfigure.reconfigure_connect(next_endpoints);
        let _ = done_tx.send(result);
    });

    let reconfigure_result = done_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("reconfigure_connect deadlocked during liveliness replay");
    reconfigure_result.unwrap();
    handle.join().unwrap();

    let put_result = put_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("replayed liveliness callback did not fire");
    put_result.unwrap();
    let delivered = inbox_rx
        .recv_timeout(Duration::from_secs(5))
        .expect("reentrant put from liveliness replay was not delivered");
    assert!(!delivered.payload.is_empty());
    assert_eq!(client.health().generation, 1);

    observer.close();
    self_token.close();
    sub_inbox.close();
    token_b.close();
    token_a.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
    listener_b.close(Some(Duration::from_secs(5))).unwrap();
    listener_a.close(Some(Duration::from_secs(5))).unwrap();
}

struct CloseFromCallback {
    transport: Weak<Transport>,
    outcome: SyncSender<TransportResult<()>>,
}

impl Sink for CloseFromCallback {
    fn send(&self, _: TransportSample) {
        let transport = self.transport.upgrade().expect("transport remains alive");
        let _ = self
            .outcome
            .send(transport.close(Some(Duration::from_secs(5))));
    }
}

#[test]
fn a_subscriber_callback_can_close_its_own_transport() {
    let (listener, endpoint) = tcp_listener();
    let client = client(endpoint);
    wait_pair_ready(&listener, &client);
    let (outcome, closed) = sync_channel(1);
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/self-close",
            Arc::new(CloseFromCallback {
                transport: Arc::downgrade(&listener),
                outcome,
            }),
            1,
        )
        .unwrap();

    let began = Instant::now();
    let answer = loop {
        client
            .put("mobe/v1/inbox/actor/self-close", b"close")
            .unwrap();
        match closed.recv_timeout(Duration::from_millis(50)) {
            Ok(answer) => break answer,
            Err(RecvTimeoutError::Timeout) => {}
            Err(error) => panic!("callback result channel failed: {error}"),
        }
        assert!(began.elapsed() < Duration::from_secs(5));
    };

    assert_eq!(answer, Ok(()));
    assert_eq!(
        listener.health().state,
        mobe_transport::SessionState::Closed
    );
    assert_eq!(
        listener.take_callback_workers_still_running(),
        Vec::<String>::new()
    );
    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
}

struct BlockedCallback {
    entered: SyncSender<()>,
    release: Mutex<Receiver<()>>,
}

impl Sink for BlockedCallback {
    fn send(&self, _: TransportSample) {
        let _ = self.entered.send(());
        let _ = self.release.lock().unwrap().recv();
    }
}

#[test]
fn close_waits_one_second_for_a_blocked_subscriber_and_succeeds() {
    let (listener, endpoint) = tcp_listener();
    let client = client(endpoint);
    wait_pair_ready(&listener, &client);
    let (entered, started) = sync_channel(1);
    let (release, blocked) = sync_channel(1);
    let mut registration = listener
        .subscribe(
            "mobe/v1/inbox/actor/blocked-close",
            Arc::new(BlockedCallback {
                entered,
                release: Mutex::new(blocked),
            }),
            1,
        )
        .unwrap();
    let publish_began = Instant::now();
    loop {
        client
            .put("mobe/v1/inbox/actor/blocked-close", b"block")
            .unwrap();
        match started.recv_timeout(Duration::from_millis(50)) {
            Ok(()) => break,
            Err(RecvTimeoutError::Timeout) => {}
            Err(error) => panic!("callback entry channel failed: {error}"),
        }
        assert!(publish_began.elapsed() < Duration::from_secs(5));
    }

    let began = Instant::now();
    let result = listener.close(Some(Duration::from_secs(5)));

    assert_eq!(result, Ok(()));
    assert!(began.elapsed() < Duration::from_secs(3));
    assert_eq!(
        listener.take_callback_workers_still_running(),
        ["mobe-zenoh-callback-0"]
    );
    release.send(()).unwrap();
    registration.close();
    client.close(Some(Duration::from_secs(5))).unwrap();
}
