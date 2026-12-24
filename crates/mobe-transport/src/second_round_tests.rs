use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use super::*;
use crate::test_support::TestFactory;


struct FailingFactory;

impl SessionFactory for FailingFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        thread::sleep(Duration::from_millis(50));
        Err(TransportError::Native("injected open failure".to_owned()))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        session.close(deadline)
    }
}

#[test]
fn a_failed_first_open_leaves_no_worker_and_no_sink() {
    struct Marker;
    let marker = Arc::new(Marker);
    let weak = Arc::downgrade(&marker);
    let sink_marker = Arc::clone(&marker);
    let sink: EventSink = Arc::new(move |_| {
        let _ = &sink_marker;
    });
    let result = Transport::with_factory_and_sink(
        TransportConfig::default(),
        Arc::new(FailingFactory),
        Some(sink),
    );
    assert!(result.is_err(), "the injected open failure is reported");
    drop(marker);
    let end = Instant::now() + Duration::from_secs(2);
    while weak.upgrade().is_some() {
        assert!(Instant::now() < end, "the failed open kept the sink alive");
        thread::sleep(Duration::from_millis(5));
    }
}


#[test]
fn fifty_opens_and_reopens_leave_no_worker_and_no_sink() {
    struct Marker;
    fn workers() -> usize {
        std::fs::read_dir("/proc/self/task")
            .map(|entries| {
                entries
                    .filter_map(|entry| entry.ok())
                    .filter(|entry| {
                        std::fs::read_to_string(entry.path().join("comm"))
                            .map(|name| name.trim() == "mobe-zenoh-events")
                            .unwrap_or(false)
                    })
                    .count()
            })
            .unwrap_or(0)
    }
    let baseline = workers();
    let mut markers = Vec::new();
    for _ in 0..50 {
        let marker = Arc::new(Marker);
        markers.push(Arc::downgrade(&marker));
        let sink_marker = Arc::clone(&marker);
        let transport = Transport::with_factory_and_sink(
            TransportConfig::default(),
            Arc::new(TestFactory),
            Some(Arc::new(move |_| {
                let _ = &sink_marker;
            })),
        )
        .unwrap();
        transport.reconfigure_connect(Vec::new()).unwrap();
        transport.close(Some(Duration::from_secs(5))).unwrap();
        assert!(!transport.diagnostics_still_running());
    }
    let end = Instant::now() + Duration::from_secs(5);
    while markers.iter().any(|marker| marker.upgrade().is_some()) {
        assert!(Instant::now() < end, "a closed transport kept a sink");
        thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(
        workers(),
        baseline,
        "fifty opens and fifty reopens left worker threads behind"
    );
}

#[test]
fn close_returns_ok_while_the_last_event_is_parked_and_delivers_it_later() {
    let parked = Arc::new(AtomicBool::new(true));
    let release = Arc::new(AtomicBool::new(false));
    let seen = Arc::new(Mutex::new(Vec::new()));
    let sink_parked = Arc::clone(&parked);
    let sink_release = Arc::clone(&release);
    let sink_seen = Arc::clone(&seen);
    let transport = Transport::with_factory_and_sink(
        TransportConfig::default(),
        Arc::new(TestFactory),
        Some(Arc::new(move |event| {
            if sink_parked.load(Ordering::SeqCst) {
                sink_parked.store(false, Ordering::SeqCst);
                while !sink_release.load(Ordering::SeqCst) {
                    thread::sleep(Duration::from_millis(1));
                }
            }
            if let TransportEvent::Diagnostic { name, .. } = event {
                sink_seen.lock().unwrap().push(name);
            }
        })),
    )
    .unwrap();
    let started = Instant::now();
    transport
        .close(Some(Duration::from_millis(100)))
        .expect("a parked sink must not fail the close");
    assert!(
        started.elapsed() < Duration::from_secs(2),
        "close exceeded its budget"
    );
    release.store(true, Ordering::SeqCst);
    let end = Instant::now() + Duration::from_secs(5);
    while !seen
        .lock()
        .unwrap()
        .contains(&"zenoh.session.closed")
    {
        assert!(Instant::now() < end, "the parked event was never delivered");
        thread::sleep(Duration::from_millis(5));
    }
    let names = seen.lock().unwrap().clone();
    assert_eq!(
        names
            .iter()
            .filter(|name| **name == "zenoh.session.closed")
            .count(),
        1,
        "closed arrives exactly once, after the close returned: {names:?}"
    );
}
