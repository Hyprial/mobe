use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::{mpsc, Arc, Barrier, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use super::*;
use crate::session::ZenohSessionFactory;
use crate::test_support::{names, owner_with_events, stop, TestFactory};
use crate::{LockRole, Session, SessionFactory, TransportConfig};

#[test]
fn close_times_out_while_waiting_for_the_initial_state_lock() {
    let owner = SessionOwner::with_factory(
        TransportConfig::default(),
        Arc::new(ZenohSessionFactory::default()),
    )
    .unwrap();
    let inner = owner.shared.inner.lock().unwrap();
    let closing = owner.clone();
    let (send, receive) = mpsc::channel();
    let worker = thread::spawn(move || {
        send.send(closing.close(Some(Duration::from_millis(25))))
            .unwrap();
    });

    let result = receive.recv_timeout(Duration::from_secs(2));
    drop(inner);
    worker.join().unwrap();
    assert_eq!(result.unwrap(), Err(TransportError::Timeout));
    owner.close(Some(Duration::from_secs(2))).unwrap();
}

#[test]
fn close_finishes_while_another_threads_reconfigure_hook_is_parked() {
    let owner = owner();
    let (entered, entered_rx) = mpsc::channel();
    let (release, release_rx) = mpsc::channel::<()>();
    let release_rx = std::sync::Mutex::new(release_rx);
    let _registration = owner.on_rebuild(Arc::new(move || {
        entered.send(()).unwrap();
        let _ = release_rx.lock().unwrap().recv();
    }));
    let rebuilding = owner.clone();
    let worker = thread::spawn(move || {
        rebuilding.reconfigure(TransportConfig::default())
    });
    entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();

    let started = Instant::now();
    let result = owner.close(Some(Duration::from_secs(5)));
    let elapsed = started.elapsed();
    release.send(()).unwrap();
    assert_eq!(worker.join().unwrap(), Err(TransportError::Closed));
    assert_eq!(result, Ok(()));
    assert!(
        elapsed < Duration::from_secs(4),
        "close waited for the parked hook: {elapsed:?}"
    );
    assert_eq!(owner.health().state, SessionState::Closed);
}



const WAIT: Duration = Duration::from_secs(5);

struct Held {
    release: Sender<()>,
    held: Option<thread::JoinHandle<()>>,
}

impl Held {
    fn release(mut self) {
        self.release.send(()).unwrap();
        self.held.take().unwrap().join().unwrap();
    }
}

fn owner() -> SessionOwner {
    SessionOwner::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap()
}

fn hold_the_lock(owner: &SessionOwner, name: &str) -> Held {
    let (release, released) = channel::<()>();
    let held = owner.clone();
    let (entered, entered_rx) = channel::<()>();
    let worker = thread::Builder::new()
        .name(name.to_owned())
        .spawn(move || {
            let inner = held.shared.inner.lock().unwrap();
            entered.send(()).unwrap();
            let _ = released.recv();
            drop(inner);
        })
        .unwrap();
    entered_rx.recv_timeout(WAIT).unwrap();
    Held {
        release,
        held: Some(worker),
    }
}

fn wait_until(what: &str, condition: impl Fn() -> bool) {
    let end = Instant::now() + WAIT;
    while !condition() {
        assert!(Instant::now() < end, "{what} was not reached in time");
        thread::sleep(Duration::from_millis(1));
    }
}

#[test]
fn another_thread_holding_the_lock_is_named_until_it_releases() {
    let owner = owner();
    assert_eq!(owner.lock_holder(), None);
    let held = hold_the_lock(&owner, "lock-holder-a");

    let holder = owner
        .lock_holder()
        .expect("the holder of the lock is reported while it is held");
    assert_eq!(holder.thread, "lock-holder-a");
    assert_eq!(holder.role, LockRole::Lock);
    assert_eq!(holder.python_thread, None);
    let site = holder.acquired_at.expect("the acquire is located").to_string();
    assert!(site.contains("recovery/close/tests.rs:"), "acquired at {site}");
    assert_eq!(
        owner.lock_holder(),
        Some(holder.clone()),
        "two readings agree while nothing changes"
    );
    thread::sleep(Duration::from_millis(40));
    let later = owner.lock_holder().unwrap();
    assert_eq!(later.since, holder.since);
    assert!(later.since.elapsed() >= Duration::from_millis(40));

    held.release();
    assert_eq!(owner.lock_holder(), None);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_thread_waiting_on_the_condition_variable_is_not_the_holder() {
    let owner = owner();
    let query = owner.accept_query();
    let closing = owner.clone();
    let closer = thread::Builder::new()
        .name("closer-b".to_owned())
        .spawn(move || closing.close(Some(WAIT)))
        .unwrap();

    wait_until("the closer reaching its query wait", || {
        owner.shared.inner.wait_count() > 0
    });
    assert!(!closer.is_finished(), "the closer is still waiting");
    assert!(
        owner.shared.inner.try_lock_untracked(),
        "the waiting closer released the lock, observed without touching the record"
    );
    assert_eq!(
        owner.lock_holder(),
        None,
        "a closer waiting for its queries is not holding the lock"
    );

    drop(query);
    closer.join().unwrap().unwrap();
    assert_eq!(owner.lock_holder(), None);
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn a_panic_while_holding_the_lock_clears_the_record() {
    let owner = owner();
    let panicking = owner.clone();
    let worker = thread::spawn(move || {
        let _inner = panicking.shared.inner.lock().unwrap();
        panic!("inject a panic while holding the lock");
    });

    assert!(worker.join().is_err());
    assert_eq!(owner.lock_holder(), None, "an unwinding holder is forgotten");
    assert_eq!(owner.health().state, SessionState::Open);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_rebuild_in_progress_is_reported_when_nobody_holds_the_lock() {
    let owner = owner();
    assert_eq!(owner.lock_holder(), None);
    let rebuilding = owner.clone();
    let in_hook = Arc::new(Barrier::new(2));
    let finish = Arc::new(Barrier::new(2));
    let (reach_hook, leave_hook) = (Arc::clone(&in_hook), Arc::clone(&finish));
    owner.set_before_install_hook(Arc::new(move || {
        reach_hook.wait();
        leave_hook.wait();
    }));
    let worker = thread::Builder::new()
        .name("rebuilder-c".to_owned())
        .spawn(move || rebuilding.reconfigure(TransportConfig::default()).unwrap())
        .unwrap();
    in_hook.wait();

    let holder = owner
        .lock_holder()
        .expect("a rebuild in progress is reported");
    assert_eq!(holder.thread, "rebuilder-c");
    assert_eq!(holder.role, LockRole::Rebuild);
    assert!(
        owner.shared.inner.try_lock().is_ok(),
        "a rebuild holds the lock only while it reads or writes state"
    );
    assert_eq!(owner.lock_holder(), Some(holder));
    assert_eq!(owner.health().state, SessionState::Rebuilding);

    finish.wait();
    worker.join().unwrap();
    assert_eq!(owner.lock_holder(), None);
    owner.close(Some(WAIT)).unwrap();
}



struct FlakySession {
    closes: AtomicUsize,
}

impl Session for FlakySession {
    fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
        if self.closes.fetch_add(1, Ordering::SeqCst) == 0 {
            Err(TransportError::Timeout)
        } else {
            Ok(())
        }
    }
}

struct FlakyFactory;

impl SessionFactory for FlakyFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(FlakySession {
            closes: AtomicUsize::new(0),
        }))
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
fn closed_is_reported_once_and_only_after_a_successful_native_close() {
    let owner =
        SessionOwner::with_factory(TransportConfig::default(), Arc::new(FlakyFactory)).unwrap();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let sink_seen = Arc::clone(&seen);
    owner.diagnostics().set_sink(Arc::new(move |event| {
        if let TransportEvent::Diagnostic { name, .. } = event {
            if name == "zenoh.session.closed" {
                sink_seen.lock().unwrap().push(name);
            }
        }
    }));
    assert!(
        owner.close(Some(Duration::from_millis(50))).is_err(),
        "the injected native close failure is reported"
    );
    assert!(
        seen.lock().unwrap().is_empty(),
        "a failed native close queues no closed event: {:?}",
        seen.lock().unwrap()
    );
    owner.close(Some(Duration::from_secs(5))).unwrap();
    let diagnostics = Arc::clone(owner.diagnostics());
    diagnostics.stop(Instant::now() + Duration::from_secs(5));
    assert_eq!(
        seen.lock().unwrap().as_slice(),
        ["zenoh.session.closed"],
        "the retry reports the same session exactly once"
    );
}

struct OverdueSession;

impl Session for OverdueSession {
    fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        thread::sleep(deadline.unwrap() + Duration::from_millis(50));
        Ok(())
    }
}

struct OverdueFactory;

impl SessionFactory for OverdueFactory {
    fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        Ok(Arc::new(OverdueSession))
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
fn close_succeeds_when_its_budget_ran_out_inside_a_native_close_that_worked() {
    let (owner, seen) = owner_with_events(Arc::new(OverdueFactory));
    let budget = Duration::from_millis(250);
    let started = Instant::now();
    assert_eq!(owner.close(Some(budget)), Ok(()));
    assert!(started.elapsed() > budget, "the budget did not run out");
    assert_eq!(owner.health().state, SessionState::Closed);
    stop(&owner);
    assert_eq!(names(&seen), ["zenoh.session.opened", "zenoh.session.closed"]);
}
