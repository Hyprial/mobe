use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Barrier, Mutex};
use std::thread;

use mobe_transport::{
    SampleKind, Session, SessionFactory, Sink, Transport, TransportConfig, TransportError,
    TransportSample,
};

struct OpenSession;

impl Session for OpenSession {
    fn close(&mut self, _deadline: Option<std::time::Duration>) -> Result<(), TransportError> {
        Ok(())
    }
}

struct OpenFactory;

impl SessionFactory for OpenFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        Ok(Box::new(OpenSession))
    }

    fn close(
        &self,
        mut session: Box<dyn Session>,
        deadline: Option<std::time::Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

struct BlockingSink {
    entered: Arc<Barrier>,
    release: Arc<Barrier>,
    received: Arc<Mutex<Vec<TransportSample>>>,
    calls: Arc<AtomicUsize>,
}

impl Sink for BlockingSink {
    fn send(&self, sample: TransportSample) {
        self.calls.fetch_add(1, Ordering::Relaxed);
        self.entered.wait();
        self.release.wait();
        self.received.lock().unwrap().push(sample);
    }
}

fn transport() -> Transport {
    Transport::with_factory(TransportConfig::default(), Arc::new(OpenFactory)).unwrap()
}

fn sample(generation: u64) -> TransportSample {
    TransportSample {
        key: "mobe/v1/inbox/actor/message".to_owned(),
        payload: vec![1, 2, 3],
        kind: SampleKind::Put,
        generation,
    }
}

#[test]
fn refresh_drops_old_generation_without_counting_rejected() {
    let transport = transport();
    let entered = Arc::new(Barrier::new(2));
    let release = Arc::new(Barrier::new(2));
    let received = Arc::new(Mutex::new(Vec::new()));
    let calls = Arc::new(AtomicUsize::new(0));
    let sink = Arc::new(BlockingSink {
        entered: Arc::clone(&entered),
        release: Arc::clone(&release),
        received: Arc::clone(&received),
        calls: Arc::clone(&calls),
    });
    let registration = transport.subscribe("mobe/v1/inbox/**", sink, 7).unwrap();
    let dispatch_transport = transport.clone();
    let dispatch =
        thread::spawn(move || dispatch_transport.dispatch_sample(&registration, sample(7)));

    entered.wait();
    transport.refresh_generation(8);
    release.wait();
    dispatch.join().unwrap();

    assert!(received.lock().unwrap().is_empty());
    assert_eq!(calls.load(Ordering::Relaxed), 0);
    assert_eq!(transport.stale_callback_count(), 1);
    assert_eq!(transport.rejected_callback_count(), 0);
}

#[test]
fn late_callback_is_dropped_after_generation_advance_before_dequeue() {
    let transport = transport();
    let received = Arc::new(Mutex::new(Vec::new()));
    let calls = Arc::new(AtomicUsize::new(0));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
        calls: Arc::clone(&calls),
    });
    let registration = transport.subscribe("mobe/v1/inbox/**", sink, 12).unwrap();

    transport.enqueue_sample(&registration, sample(12)).unwrap();
    transport.refresh_generation(13);
    transport.drain_callbacks();

    assert!(received.lock().unwrap().is_empty());
    assert_eq!(calls.load(Ordering::Relaxed), 0);
    assert_eq!(transport.stale_callback_count(), 1);
}

#[test]
fn reconfigure_preserves_caller_generation_for_replayed_declarations() {
    let transport = transport();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
        calls: Arc::new(AtomicUsize::new(0)),
    });
    let registration = transport.subscribe("mobe/v1/inbox/**", sink, 42).unwrap();
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9004".to_owned()],
        ..TransportConfig::default()
    };

    transport.reconfigure(config).unwrap();
    transport
        .dispatch_sample(&registration, sample(42))
        .unwrap();

    assert_eq!(received.lock().unwrap().as_slice(), &[sample(42)]);
}

#[test]
fn degraded_recovery_replay_keeps_the_caller_generation() {
    let transport = transport();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
        calls: Arc::new(AtomicUsize::new(0)),
    });
    let registration = transport.subscribe("mobe/v1/inbox/**", sink, 99).unwrap();

    transport.refresh_generation(100);
    transport.recover().unwrap();
    transport
        .dispatch_sample(&registration, sample(99))
        .unwrap();

    assert_eq!(received.lock().unwrap().as_slice(), &[sample(99)]);
}

#[test]
fn callbacks_after_close_never_reach_the_sink() {
    let transport = transport();
    let received = Arc::new(Mutex::new(Vec::new()));
    let calls = Arc::new(AtomicUsize::new(0));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
        calls: Arc::clone(&calls),
    });
    let registration = transport.subscribe("mobe/v1/inbox/**", sink, 5).unwrap();

    transport.close(None).unwrap();
    assert_eq!(
        transport.dispatch_sample(&registration, sample(5)),
        Err(TransportError::Closed)
    );
    assert!(received.lock().unwrap().is_empty());
    assert_eq!(calls.load(Ordering::Relaxed), 0);
}

struct RecordingSink {
    received: Arc<Mutex<Vec<TransportSample>>>,
    calls: Arc<AtomicUsize>,
}

impl Sink for RecordingSink {
    fn send(&self, sample: TransportSample) {
        self.calls.fetch_add(1, Ordering::Relaxed);
        self.received.lock().unwrap().push(sample);
    }
}
