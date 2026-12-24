use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use crate::diagnostics::DiagnosticHub;
use crate::recovery::SessionOwner;
use crate::{Session, SessionFactory, TransportConfig, TransportEvent, TransportResult};

struct TestSession;

impl Session for TestSession {
    fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }
}

pub(crate) struct TestFactory;

impl SessionFactory for TestFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(TestSession))
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        session.close(deadline)
    }
}

pub(crate) type EventLog = Arc<Mutex<Vec<TransportEvent>>>;
pub(crate) type NameLog = Arc<Mutex<Vec<&'static str>>>;

pub(crate) fn wait_for(what: &str, condition: impl Fn() -> bool) {
    let end = Instant::now() + Duration::from_secs(10);
    while !condition() {
        assert!(Instant::now() < end, "{what} was not reached in time");
        thread::sleep(Duration::from_millis(1));
    }
}

pub(crate) fn names(seen: &EventLog) -> Vec<&'static str> {
    seen.lock()
        .unwrap()
        .iter()
        .filter_map(|event| match event {
            TransportEvent::Diagnostic { name, .. } => Some(*name),
            _ => None,
        })
        .collect()
}

pub(crate) fn owner_with_events(factory: Arc<dyn SessionFactory>) -> (SessionOwner, EventLog) {
    let seen = EventLog::default();
    let sink_seen = Arc::clone(&seen);
    let diagnostics = DiagnosticHub::new(Some(Arc::new(move |event| {
        sink_seen.lock().unwrap().push(event);
    })))
    .unwrap();
    let owner = SessionOwner::with_factory_and_diagnostics(
        TransportConfig::default(),
        factory,
        diagnostics,
    )
    .unwrap();
    (owner, seen)
}

pub(crate) fn owner_with_names() -> (SessionOwner, NameLog) {
    let seen = NameLog::default();
    let sink_seen = Arc::clone(&seen);
    let diagnostics = DiagnosticHub::new(Some(Arc::new(move |event| {
        if let TransportEvent::Diagnostic { name, .. } = event {
            sink_seen.lock().unwrap().push(name);
        }
    })))
    .unwrap();
    let owner = SessionOwner::with_factory_and_diagnostics(
        TransportConfig::default(),
        Arc::new(TestFactory),
        diagnostics,
    )
    .unwrap();
    (owner, seen)
}

pub(crate) fn stop(owner: &SessionOwner) {
    owner
        .diagnostics()
        .stop(Instant::now() + Duration::from_secs(5));
}

pub(crate) fn count(seen: &[&'static str], name: &str) -> usize {
    seen.iter().filter(|current| **current == name).count()
}

/// Count live diagnostic workers. Linux truncates a thread name to 15 bytes,
/// so the worker's longer name is compared by that prefix.
pub(crate) fn diagnostic_workers() -> usize {
    std::fs::read_dir("/proc/self/task")
        .map(|entries| {
            entries
                .filter_map(|entry| entry.ok())
                .filter(|entry| {
                    std::fs::read_to_string(entry.path().join("comm"))
                        .map(|name| name.trim() == "mobe-zenoh-even")
                        .unwrap_or(false)
                })
                .count()
        })
        .unwrap_or(0)
}
