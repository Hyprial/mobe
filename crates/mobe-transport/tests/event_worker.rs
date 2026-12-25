// The life of the ``mobe-zenoh-events`` thread, seen from the public API.
//
// These tests count threads of the whole process. They have a test binary of
// their own and run one at a time, so no other test's worker is counted. Every
// count of zero is preceded, in the fifty-times test, by a count of one with
// the same reader: a counter that cannot see the thread fails there. Linux
// keeps 15 bytes of a thread name. Elsewhere the count is not checked, only
// the release of the sinks.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::{
    EventSink, Session, SessionFactory, Transport, TransportConfig, TransportError, TransportEvent,
    TransportResult,
};

static ALONE: Mutex<()> = Mutex::new(());

fn alone() -> MutexGuard<'static, ()> {
    ALONE.lock().unwrap_or_else(PoisonError::into_inner)
}

fn wait_for(what: &str, condition: impl Fn() -> bool) {
    let end = Instant::now() + Duration::from_secs(10);
    while !condition() {
        assert!(Instant::now() < end, "{what} was not reached in time");
        thread::sleep(Duration::from_millis(1));
    }
}

fn wait_for_workers(expected: usize) {
    if cfg!(target_os = "linux") {
        wait_for(&format!("{expected} event workers"), || {
            workers() == expected
        });
    }
}

fn workers() -> usize {
    std::fs::read_dir("/proc/self/task")
        .unwrap()
        .filter_map(|entry| std::fs::read_to_string(entry.ok()?.path().join("comm")).ok())
        .filter(|name| name.trim() == "mobe-zenoh-even")
        .count()
}

struct TestSession;

impl Session for TestSession {
    fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }
}

struct TestFactory;

impl SessionFactory for TestFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(TestSession))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

struct FailingFactory;

impl SessionFactory for FailingFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        thread::sleep(Duration::from_millis(50));
        Err(TransportError::Native("injected open failure".to_owned()))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

#[test]
fn a_failed_first_open_leaves_no_worker_and_no_sink() {
    let _alone = alone();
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
    wait_for_workers(0);
}

#[test]
fn fifty_opens_and_reopens_leave_no_worker_and_no_sink() {
    struct Marker;
    let _alone = alone();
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
        wait_for_workers(1);
        transport.reconfigure_connect(Vec::new()).unwrap();
        wait_for_workers(1);
        transport.close(Some(Duration::from_secs(5))).unwrap();
    }
    let end = Instant::now() + Duration::from_secs(5);
    while markers.iter().any(|marker| marker.upgrade().is_some()) {
        assert!(Instant::now() < end, "a closed transport kept a sink");
        thread::sleep(Duration::from_millis(5));
    }
    wait_for_workers(0);
}

#[test]
fn close_returns_ok_while_the_last_event_is_parked_and_delivers_it_later() {
    let _alone = alone();
    let parked = Arc::new(AtomicBool::new(false));
    let release = Arc::new(AtomicBool::new(false));
    let seen = Arc::new(Mutex::new(Vec::new()));
    let sink_parked = Arc::clone(&parked);
    let sink_release = Arc::clone(&release);
    let sink_seen = Arc::clone(&seen);
    let transport = Transport::with_factory_and_sink(
        TransportConfig::default(),
        Arc::new(TestFactory),
        Some(Arc::new(move |event| {
            if let TransportEvent::Diagnostic { name, .. } = event {
                if name == "zenoh.session.closed" {
                    sink_parked.store(true, Ordering::SeqCst);
                    while !sink_release.load(Ordering::SeqCst) {
                        thread::sleep(Duration::from_millis(1));
                    }
                }
                sink_seen.lock().unwrap().push(name);
            }
        })),
    )
    .unwrap();
    let transport = Arc::new(transport);
    let closing = Arc::clone(&transport);
    let closer = thread::spawn(move || closing.close(Some(Duration::from_secs(30))));
    wait_for("the last event is parked in the sink", || {
        parked.load(Ordering::SeqCst)
    });
    closer
        .join()
        .unwrap()
        .expect("a parked sink must not fail the close");
    assert!(
        transport.take_diagnostics_still_running(),
        "close returned while the last event was still parked"
    );
    release.store(true, Ordering::SeqCst);
    wait_for("the parked closed event is delivered", || {
        seen.lock().unwrap().contains(&"zenoh.session.closed")
    });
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
