use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, Weak};
use std::time::Duration;

use mobe_transport::{
    Sink, Transport, TransportConfig, TransportError, TransportEvent, TransportSample,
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
