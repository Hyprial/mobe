use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use mobe_transport::recovery::SessionOwner;
use mobe_transport::{
    SampleKind, Session, SessionFactory, Sink, TransportConfig, TransportError, TransportSample,
};

struct RecordingSession {
    declarations: Arc<Mutex<Vec<(String, u64)>>>,
}

impl Session for RecordingSession {
    fn close(&self, _deadline: Option<Duration>) -> Result<(), TransportError> {
        Ok(())
    }

    fn declare(&self, key: &str, generation: u64) -> Result<(), TransportError> {
        self.declarations
            .lock()
            .unwrap()
            .push((key.to_owned(), generation));
        Ok(())
    }
}

struct RecordingFactory {
    declarations: Arc<Mutex<Vec<(String, u64)>>>,
    open_failures: Arc<AtomicUsize>,
}

impl SessionFactory for RecordingFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Arc<dyn Session>, TransportError> {
        if self.open_failures.load(Ordering::Acquire) > 0 {
            self.open_failures.fetch_sub(1, Ordering::AcqRel);
            return Err(TransportError::Native("open failed".to_owned()));
        }
        Ok(Arc::new(RecordingSession {
            declarations: Arc::clone(&self.declarations),
        }))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

struct RecordingSink {
    received: Arc<Mutex<Vec<TransportSample>>>,
}

impl Sink for RecordingSink {
    fn send(&self, sample: TransportSample) {
        self.received.lock().unwrap().push(sample);
    }
}

fn owner() -> (
    SessionOwner,
    Arc<Mutex<Vec<(String, u64)>>>,
    Arc<AtomicUsize>,
) {
    let declarations = Arc::new(Mutex::new(Vec::new()));
    let open_failures = Arc::new(AtomicUsize::new(0));
    let factory = RecordingFactory {
        declarations: Arc::clone(&declarations),
        open_failures: Arc::clone(&open_failures),
    };
    let owner = SessionOwner::with_factory(TransportConfig::default(), Arc::new(factory)).unwrap();
    (owner, declarations, open_failures)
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
fn declaration_generation_is_preserved_after_reconfigure() {
    let (owner, declarations, _) = owner();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
    });
    let subscription = owner.subscribe("mobe/v1/inbox/**", sink, 42).unwrap();
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9004".to_owned()],
        ..TransportConfig::default()
    };

    owner.reconfigure(config).unwrap();
    owner.dispatch_sample(&subscription, sample(42)).unwrap();

    assert_eq!(received.lock().unwrap().as_slice(), &[sample(42)]);
    assert_eq!(
        declarations.lock().unwrap().as_slice(),
        &[
            ("mobe/v1/inbox/**".to_owned(), 42),
            ("mobe/v1/inbox/**".to_owned(), 42)
        ]
    );
}

#[test]
fn degraded_recovery_replays_the_caller_generation_unchanged() {
    let (owner, declarations, open_failures) = owner();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
    });
    let subscription = owner.subscribe("mobe/v1/inbox/**", sink, 99).unwrap();
    open_failures.store(2, Ordering::Release);
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9005".to_owned()],
        ..TransportConfig::default()
    };
    assert_eq!(
        owner.reconfigure(config),
        Err(TransportError::Native(
            "session rebuild failed (requested open: native transport error: open failed; fallback open: native transport error: open failed)".to_owned()
        ))
    );

    owner.recover().unwrap();
    owner.dispatch_sample(&subscription, sample(99)).unwrap();

    assert_eq!(received.lock().unwrap().as_slice(), &[sample(99)]);
    assert_eq!(
        declarations.lock().unwrap().as_slice(),
        &[
            ("mobe/v1/inbox/**".to_owned(), 99),
            ("mobe/v1/inbox/**".to_owned(), 99)
        ]
    );
}

#[test]
fn late_samples_keep_their_caller_generation_after_reopen() {
    let (owner, _, _) = owner();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
    });
    let subscription = owner.subscribe("mobe/v1/inbox/**", sink, 7).unwrap();

    owner.recover().unwrap();
    owner.dispatch_sample(&subscription, sample(7)).unwrap();

    assert_eq!(received.lock().unwrap().as_slice(), &[sample(7)]);
}

#[test]
fn close_stops_callback_delivery_after_the_native_session_is_closed() {
    let (owner, _, _) = owner();
    let received = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::new(RecordingSink {
        received: Arc::clone(&received),
    });
    let subscription = owner.subscribe("mobe/v1/inbox/**", sink, 5).unwrap();

    owner.close(None).unwrap();
    assert_eq!(
        owner.dispatch_sample(&subscription, sample(5)),
        Err(TransportError::Closed)
    );
    assert!(received.lock().unwrap().is_empty());
}
