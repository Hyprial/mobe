use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::recovery::{RecoveryClock, SessionOwner};
use mobe_transport::{
    Session, SessionFactory, SessionState, TransportConfig, TransportError, TransportResult,
};

const WAIT: Duration = Duration::from_secs(5);
const OWNER_DEADLINE: Duration = Duration::from_millis(30);

struct PendingSession {
    attempts: AtomicUsize,
    timeouts: usize,
    entered: Sender<usize>,
    closed: Mutex<bool>,
    completion: Condvar,
}

impl PendingSession {
    fn finish(&self) {
        *self.closed.lock().unwrap() = true;
        self.completion.notify_all();
    }
}

impl Session for PendingSession {
    fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let attempt = self.attempts.fetch_add(1, Ordering::Relaxed) + 1;
        let _ = self.entered.send(attempt);
        if attempt <= self.timeouts {
            return Err(TransportError::Timeout);
        }
        let (closed, _) = self
            .completion
            .wait_timeout_while(self.closed.lock().unwrap(), deadline.unwrap(), |closed| {
                !*closed
            })
            .unwrap();
        if *closed {
            Ok(())
        } else {
            Err(TransportError::Timeout)
        }
    }

    fn put(&self, _: &str, _: &[u8]) -> TransportResult<()> {
        Err(TransportError::Closed)
    }
}

struct Replacement;

impl Session for Replacement {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }
    fn put(&self, _: &str, _: &[u8]) -> TransportResult<()> {
        Ok(())
    }
}

struct Factory {
    old: Arc<PendingSession>,
    opens: AtomicUsize,
}

impl SessionFactory for Factory {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        if self.opens.fetch_add(1, Ordering::Relaxed) == 0 {
            return Ok(self.old.clone());
        }
        assert!(
            *self.old.closed.lock().unwrap(),
            "opened while the old listener was still bound"
        );
        Ok(Arc::new(Replacement))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

struct ImmediateClock;

impl RecoveryClock for ImmediateClock {
    fn wait(&self, _: Duration, _: &AtomicBool) -> bool {
        true
    }
}

fn setup(timeouts: usize) -> (SessionOwner, Arc<Factory>, Receiver<usize>) {
    let (entered, pending) = mpsc::channel();
    let factory = Arc::new(Factory {
        old: Arc::new(PendingSession {
            attempts: AtomicUsize::new(0),
            timeouts,
            entered,
            closed: Mutex::new(false),
            completion: Condvar::new(),
        }),
        opens: AtomicUsize::new(0),
    });
    let owner = SessionOwner::with_factory_and_clock(
        TransportConfig::default(),
        factory.clone(),
        Arc::new(ImmediateClock),
    )
    .unwrap();
    (owner, factory, pending)
}

fn reconfigure(owner: &SessionOwner) -> TransportResult<()> {
    owner.reconfigure(TransportConfig::default())
}

fn check_rebuild_wait(rebuild: fn(&SessionOwner) -> TransportResult<()>) {
    let (owner, factory, pending) = setup(1);
    let rebuilding = owner.clone();
    let attempt = thread::spawn(move || rebuild(&rebuilding));
    assert_eq!(pending.recv_timeout(WAIT).unwrap(), 1);
    assert_eq!(pending.recv_timeout(WAIT).unwrap(), 2);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 1);
    factory.old.finish();
    attempt.join().unwrap().unwrap();
    assert_eq!(owner.health().generation, 1);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
}

#[test]
fn reconfigure_waits_for_pending_listener_close() {
    check_rebuild_wait(reconfigure);
}

#[test]
fn automatic_reopen_waits_for_pending_listener_close() {
    check_rebuild_wait(|owner| owner.put("mobe/v1/test", b"message"));
}

#[test]
fn background_recovery_waits_for_the_same_listener_close_after_timeout() {
    let (owner, factory, pending) = setup(2);
    let (installed, completed) = mpsc::channel();
    let _hook = owner.on_rebuild_complete(Arc::new(move || installed.send(()).unwrap()));
    assert_eq!(reconfigure(&owner), Err(TransportError::Timeout));
    for attempt in 1..=3 {
        assert_eq!(pending.recv_timeout(WAIT).unwrap(), attempt);
    }
    assert_eq!(owner.health().generation, 0);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 1);
    factory.old.finish();
    completed.recv_timeout(WAIT).unwrap();
    assert_eq!(owner.health().generation, 1);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
}

#[test]
fn owner_close_keeps_its_deadline_during_pending_listener_close() {
    let (owner, factory, pending) = setup(1);
    let rebuilding = owner.clone();
    let worker = thread::spawn(move || reconfigure(&rebuilding));
    assert_eq!(pending.recv_timeout(WAIT).unwrap(), 1);
    assert_eq!(pending.recv_timeout(WAIT).unwrap(), 2);
    let started = Instant::now();
    assert_eq!(
        owner.close(Some(OWNER_DEADLINE)),
        Err(TransportError::Timeout)
    );
    assert!(started.elapsed() < Duration::from_secs(1));
    assert_eq!(owner.health().state, SessionState::Closing);
    factory.old.finish();
    assert_eq!(worker.join().unwrap(), Err(TransportError::Closed));
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 1);
}

struct BudgetSession(Duration);

impl Session for BudgetSession {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }

    fn wait_for_rebuild_queries(&self, deadline: Instant) -> TransportResult<()> {
        thread::sleep(
            self.0
                .min(deadline.saturating_duration_since(Instant::now())),
        );
        Ok(())
    }
}

struct BudgetFactory {
    opens: AtomicUsize,
    attempts: AtomicUsize,
    budgets: Mutex<Vec<Duration>>,
}

impl SessionFactory for BudgetFactory {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let delay = if self.opens.fetch_add(1, Ordering::Relaxed) == 0 {
            Duration::from_millis(200)
        } else {
            Duration::ZERO
        };
        Ok(Arc::new(BudgetSession(delay)))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        _: Arc<dyn Session>,
        deadline: Option<Duration>,
        _: bool,
    ) -> TransportResult<Option<TransportError>> {
        self.budgets.lock().unwrap().push(deadline.unwrap());
        if self.attempts.fetch_add(1, Ordering::Relaxed) == 0 {
            Err(TransportError::Timeout)
        } else {
            Ok(None)
        }
    }
}

#[test]
fn reconfigure_query_drain_and_close_attempts_share_one_deadline() {
    let factory = Arc::new(BudgetFactory {
        opens: AtomicUsize::new(0),
        attempts: AtomicUsize::new(0),
        budgets: Mutex::new(Vec::new()),
    });
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();

    owner.reconfigure(TransportConfig::default()).unwrap();

    let budgets = factory.budgets.lock().unwrap().clone();
    assert_eq!(budgets.len(), 2);
    assert!(budgets[0] <= Duration::from_secs(5));
    assert!(
        budgets[1] <= Duration::from_millis(10_850),
        "the close retry received a fresh budget: {budgets:?}"
    );
    assert!(budgets[1] > Duration::from_secs(10));
    owner.close(Some(WAIT)).unwrap();
}
