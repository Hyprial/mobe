use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Barrier, Mutex};
use std::thread;
use std::time::Duration;

use mobe_transport::recovery::SessionOwner;
use mobe_transport::{
    Session, SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent,
    TransportResult,
};

const DECLARATION: &str = "mobe/v1/inbox/race/item";
const DEADLINE: Duration = Duration::from_secs(15);

#[derive(Default)]
struct Trace {
    opens: AtomicUsize,
    closes: Mutex<Vec<(usize, Option<Duration>)>>,
    declarations: Mutex<Vec<(usize, String, u64)>>,
}

struct TracedSession {
    id: usize,
    trace: Arc<Trace>,
    fail_replay: bool,
}

impl Session for TracedSession {
    fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        self.trace.closes.lock().unwrap().push((self.id, deadline));
        Ok(())
    }

    fn declare(&self, key: &str, generation: u64) -> TransportResult<()> {
        self.trace
            .declarations
            .lock()
            .unwrap()
            .push((self.id, key.to_owned(), generation));
        if self.fail_replay && self.id != 0 {
            return Err(TransportError::Native("replay failed".to_owned()));
        }
        Ok(())
    }
}

struct TracedFactory {
    trace: Arc<Trace>,
    fail_replay: bool,
}

impl SessionFactory for TracedFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(TracedSession {
            id: self.trace.opens.fetch_add(1, Ordering::Relaxed),
            trace: Arc::clone(&self.trace),
            fail_replay: self.fail_replay,
        }))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

fn test_owner(fail_replay: bool) -> (SessionOwner, Arc<Trace>) {
    let trace = Arc::new(Trace::default());
    let factory = TracedFactory {
        trace: Arc::clone(&trace),
        fail_replay,
    };
    let owner = SessionOwner::with_factory(TransportConfig::default(), Arc::new(factory)).unwrap();
    owner.declare(DECLARATION, 47).unwrap();
    (owner, trace)
}

struct HookGate {
    entered: Barrier,
    release: Barrier,
}

impl HookGate {
    fn new() -> Self {
        Self {
            entered: Barrier::new(2),
            release: Barrier::new(2),
        }
    }

    fn pause(&self) {
        self.entered.wait();
        self.release.wait();
    }
}

fn close_during_hook(fail_replay: bool, close_deadline: Duration) {
    let (owner, trace) = test_owner(fail_replay);
    let gate = Arc::new(HookGate::new());
    let pause = Arc::clone(&gate);
    let _before = owner.on_rebuild(Arc::new(move || pause.pause()));
    let completed = Arc::new(AtomicUsize::new(0));
    let completed_by_hook = Arc::clone(&completed);
    let _after = owner.on_rebuild_complete(Arc::new(move || {
        completed_by_hook.fetch_add(1, Ordering::Relaxed);
    }));

    let rebuilding = owner.clone();
    let worker = thread::spawn(move || rebuilding.reconfigure(TransportConfig::default()));
    gate.entered.wait();
    let closing = owner.close(Some(close_deadline));
    gate.release.wait();
    let recovered = worker.join().unwrap();

    if close_deadline.is_zero() {
        assert_eq!(closing, Err(TransportError::Timeout));
        assert_eq!(owner.health().state, SessionState::Closing);
        owner.close(Some(DEADLINE)).unwrap();
    } else {
        closing.unwrap();
    }
    assert_eq!(recovered, Err(TransportError::Closed));
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(owner.health().generation, 0);
    assert!(!owner.has_session());
    assert_eq!(
        owner.last_recovery_error().as_deref(),
        Some("recovery-race-close")
    );
    assert_eq!(owner.event_count(TransportEvent::SessionClosed), 1);
    assert_eq!(owner.event_count(TransportEvent::SessionRebuilt), 0);
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 0);
    assert_eq!(owner.event_count(TransportEvent::SessionReplayFailed), 0);
    assert_eq!(completed.load(Ordering::Relaxed), 0);
    assert_eq!(
        *trace.declarations.lock().unwrap(),
        [(0, DECLARATION.to_owned(), 47)]
    );
    assert_eq!(
        *trace.closes.lock().unwrap(),
        [
            (0, Some(Duration::from_secs(5))),
            (1, Some(Duration::from_secs(5)))
        ],
    );
}

#[test]
fn recovery_discards_candidate_after_close_during_before_hook() {
    close_during_hook(false, DEADLINE);
}

#[test]
fn recovery_discards_candidate_that_would_fail_replay_while_closing() {
    close_during_hook(true, Duration::ZERO);
}

#[test]
fn overlapping_rebuild_closes_losing_candidate_without_replaying_declarations() {
    let (owner, trace) = test_owner(false);
    let reconfigure_gate = Arc::new(HookGate::new());
    let recovery_gate = Arc::new(HookGate::new());
    let reconfigure_pause = Arc::clone(&reconfigure_gate);
    let recovery_pause = Arc::clone(&recovery_gate);
    let hook_calls = AtomicUsize::new(0);
    let _before = owner.on_rebuild(Arc::new(move || {
        match hook_calls.fetch_add(1, Ordering::Relaxed) {
            0 => reconfigure_pause.pause(),
            1 => recovery_pause.pause(),
            _ => (),
        }
    }));
    let completed = Arc::new(AtomicUsize::new(0));
    let completed_by_hook = Arc::clone(&completed);
    let _after = owner.on_rebuild_complete(Arc::new(move || {
        completed_by_hook.fetch_add(1, Ordering::Relaxed);
    }));

    let config = TransportConfig {
        lease_ms: 42_000,
        ..TransportConfig::default()
    };
    let reconfiguring = owner.clone();
    let new_config = config.clone();
    let reconfigure = thread::spawn(move || reconfiguring.reconfigure(new_config));
    reconfigure_gate.entered.wait();
    let recovering = owner.clone();
    let recovery = thread::spawn(move || recovering.recover());
    recovery_gate.entered.wait();
    reconfigure_gate.release.wait();
    let reconfigured = reconfigure.join().unwrap();
    recovery_gate.release.wait();
    let recovered = recovery.join().unwrap();
    let health = owner.health();
    let actual_config = owner.config();
    owner.close(Some(DEADLINE)).unwrap();

    reconfigured.unwrap();
    let closes = trace.closes.lock().unwrap();
    assert_eq!(closes.len(), 3);
    assert_eq!(
        closes[..2],
        [
            (0, Some(Duration::from_secs(5))),
            (2, Some(Duration::from_secs(5))),
        ],
    );
    let (id, remaining) = closes[2];
    assert_eq!(id, 1);
    assert!(remaining.is_some_and(|budget| !budget.is_zero() && budget <= DEADLINE));
    assert_eq!(
        recovered,
        Err(TransportError::Native(
            "transport rebuild superseded".to_owned()
        ))
    );
    assert_eq!(actual_config, config);
    assert_eq!(health.state, SessionState::Open);
    assert_eq!(health.generation, 1);
    assert_eq!(owner.event_count(TransportEvent::SessionRebuilt), 1);
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 0);
    assert_eq!(completed.load(Ordering::Relaxed), 1);
    assert_eq!(
        *trace.declarations.lock().unwrap(),
        [
            (0, DECLARATION.to_owned(), 47),
            (1, DECLARATION.to_owned(), 47)
        ],
    );
}
