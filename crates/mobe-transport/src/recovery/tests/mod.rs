// Close against a rebuild (queue-rules-amend A1 to B4) and the order of events.
//
// ``Scripted`` runs one closure per open, per Retiring close and per close of
// a rejected candidate; each gets the index of its call. ``gate`` parks such a
// step until the test releases it. The authority's control lane is modelled by
// a close on another thread that the hook waits for.
use std::sync::atomic::AtomicUsize;
use std::sync::mpsc;

mod candidate;

use super::*;
use crate::test_support::{
    count, hub_with_names, names, owner_with_events, owner_with_names, stop, wait_for, NameLog,
    TestFactory, TestSession,
};

const OPENED: &str = "zenoh.session.opened";
const CLOSED: &str = "zenoh.session.closed";
const REBUILT: &str = "zenoh.session.rebuilt";
const REOPENED: &str = "zenoh.session.reopened";
const WAIT: Duration = Duration::from_secs(5);
/// Holders of a reservation nobody waits for; every waiter adds one.
const PRODUCER_AND_OWNER: usize = 2;

#[test]
fn poisoned_mutex_keeps_transport_lock_usable() {
    let owner =
        SessionOwner::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap();
    let shared = Arc::clone(&owner.shared);
    let thread = thread::spawn(move || {
        let _guard = shared.inner.lock().unwrap();
        panic!("inject lock poison");
    });
    assert!(thread.join().is_err());
    assert_eq!(owner.health().state, SessionState::Open);
}

fn field(
    seen: &crate::test_support::EventLog,
    event_name: &str,
    key: &str,
) -> Option<crate::DiagnosticValue> {
    seen.lock().unwrap().iter().find_map(|event| match event {
        TransportEvent::Diagnostic { name, fields } if *name == event_name => fields
            .iter()
            .find(|(field, _)| *field == key)
            .map(|(_, value)| value.clone()),
        _ => None,
    })
}

#[test]
fn recovery_emits_reopened_with_the_attempt_number() {
    let (owner, seen) = owner_with_events(Arc::new(TestFactory));
    owner.recover().unwrap();
    stop(&owner);
    assert_eq!(
        field(&seen, "zenoh.session.reopened", "attempts"),
        Some(crate::DiagnosticValue::Integer(1)),
        "a successful degraded recovery reports its attempt: {:?}",
        seen.lock().unwrap()
    );
    assert!(field(&seen, "zenoh.session.reopened", "zid").is_some());
    assert_eq!(
        names(&seen),
        [OPENED, CLOSED, REOPENED],
        "recover on an open transport reports the session it retires"
    );
}

#[test]
fn a_failed_replay_emits_replay_failed_before_reopened() {
    let (owner, seen) = owner_with_events(Arc::new(TestFactory));
    let calls = Arc::new(AtomicUsize::new(0));
    let replay_calls = Arc::clone(&calls);
    owner
        .register_declaration(Arc::new(move |_session| {
            if replay_calls.fetch_add(1, Ordering::SeqCst) == 0 {
                Ok(crate::Registration::with_close_action(|| {}))
            } else {
                Err(TransportError::Native("replay boom".to_owned()))
            }
        }))
        .unwrap();
    owner.recover().unwrap();
    stop(&owner);
    let detail = field(&seen, "zenoh.session.replay_failed", "detail");
    assert!(
        matches!(
            detail,
            Some(crate::DiagnosticValue::Text(ref detail))
                if detail.ends_with("replay boom") && detail.chars().count() <= 300
        ),
        "the replay failure is reported as Python's str(error)[:300]: {:?}",
        seen.lock().unwrap()
    );
    assert!(field(&seen, "zenoh.session.replay_failed", "errorType").is_some());
    let names = names(&seen);
    let failed = names
        .iter()
        .position(|name| *name == "zenoh.session.replay_failed");
    let reopened = names
        .iter()
        .position(|name| *name == "zenoh.session.reopened");
    assert!(
        matches!((failed, reopened), (Some(failed), Some(reopened)) if failed < reopened),
        "replay_failed comes before reopened: {names:?}"
    );
}

#[test]
fn a_failed_replay_of_a_reconfigure_is_reported_after_rebuilt() {
    let (owner, seen) = owner_with_names();
    let calls = AtomicUsize::new(0);
    owner
        .register_declaration(Arc::new(move |_| {
            if calls.fetch_add(1, Ordering::SeqCst) == 0 {
                Ok(crate::Registration::with_close_action(|| {}))
            } else {
                Err(native("replay boom"))
            }
        }))
        .unwrap();
    owner.reconfigure(TransportConfig::default()).unwrap();
    stop(&owner);
    assert_eq!(
        *seen.lock().unwrap(),
        [
            OPENED,
            CLOSED,
            OPENED,
            REBUILT,
            "zenoh.session.replay_failed"
        ]
    );
}

#[test]
fn forty_reconfigures_report_forty_one_opens_and_forty_one_closes() {
    let (owner, seen) = owner_with_names();
    for _ in 0..40 {
        owner.reconfigure(TransportConfig::default()).unwrap();
    }
    owner.close(Some(Duration::from_secs(5))).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert_eq!(count(&seen, "zenoh.session.opened"), 41, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 41, "{seen:?}");
}

#[test]
fn a_completion_hook_that_closes_still_sees_the_install_events_in_order() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    let _registration = owner.on_rebuild_complete(Arc::new(move || {
        closing.close(Some(Duration::from_secs(5))).unwrap();
    }));
    owner.reconfigure(TransportConfig::default()).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    let opened = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.opened")
        .expect("the installed session reports opened");
    let rebuilt = seen
        .iter()
        .position(|name| *name == "zenoh.session.rebuilt")
        .expect("the installed session reports rebuilt");
    let last_closed = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.closed")
        .expect("the hook's close reports closed");
    assert!(
        opened < rebuilt && rebuilt < last_closed,
        "opened, rebuilt, closed must stay in that order: {seen:?}"
    );
    assert_eq!(count(&seen, "zenoh.session.opened"), 2, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 2, "{seen:?}");
}

#[test]
fn a_before_install_hook_that_closes_cancels_its_own_attempt() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        closing.close(Some(Duration::from_secs(2))).unwrap();
    }));
    let started = Instant::now();
    let result = owner.reconfigure(TransportConfig::default());
    assert!(result.is_err(), "the closed attempt cannot install");
    assert!(
        started.elapsed() < Duration::from_secs(3),
        "a hook closing its own attempt must not wait for itself"
    );
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert_eq!(
        seen,
        [OPENED, CLOSED],
        "only the installed session is reported, never the candidate"
    );
}

#[test]
fn a_before_install_hook_closing_through_another_lane_cancels_its_own_attempt() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        let lane = closing.clone();
        let started = Instant::now();
        let result = std::thread::spawn(move || lane.close(Some(Duration::from_secs(2))))
            .join()
            .unwrap();
        assert_eq!(
            result,
            Ok(()),
            "a close on the authority's own lane must not wait for this hook"
        );
        assert!(started.elapsed() < Duration::from_secs(3));
    }));
    let result = owner.reconfigure(TransportConfig::default());
    assert_eq!(result, Err(TransportError::Closed));
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    assert_eq!(
        seen,
        [OPENED, CLOSED],
        "only the installed session is reported, never the candidate"
    );
}

#[test]
fn a_completion_hook_closing_through_another_lane_sees_the_install_events() {
    let (owner, seen) = owner_with_names();
    let closing = owner.clone();
    let _registration = owner.on_rebuild_complete(Arc::new(move || {
        let lane = closing.clone();
        std::thread::spawn(move || lane.close(Some(Duration::from_secs(5))))
            .join()
            .unwrap()
            .unwrap();
    }));
    owner.reconfigure(TransportConfig::default()).unwrap();
    stop(&owner);
    let seen = seen.lock().unwrap().clone();
    let opened = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.opened")
        .expect("the installed session reports opened");
    let rebuilt = seen
        .iter()
        .position(|name| *name == "zenoh.session.rebuilt")
        .expect("the installed session reports rebuilt");
    let last_closed = seen
        .iter()
        .rposition(|name| *name == "zenoh.session.closed")
        .expect("the lane's close reports closed");
    assert!(
        opened < rebuilt && rebuilt < last_closed,
        "opened, rebuilt, closed must stay in that order: {seen:?}"
    );
    assert_eq!(count(&seen, "zenoh.session.opened"), 2, "{seen:?}");
    assert_eq!(count(&seen, "zenoh.session.closed"), 2, "{seen:?}");
}

type Step = Box<dyn Fn(usize) -> TransportResult<()> + Send + Sync>;

struct Scripted {
    open: Step,
    retire: Step,
    close: Step,
    shutdown: Step,
    opens: AtomicUsize,
    retires: AtomicUsize,
    closes: AtomicUsize,
}

impl Default for Scripted {
    fn default() -> Self {
        Self {
            open: Box::new(|_| Ok(())),
            retire: Box::new(|_| Ok(())),
            close: Box::new(|_| Ok(())),
            shutdown: Box::new(|_| Ok(())),
            opens: AtomicUsize::new(0),
            retires: AtomicUsize::new(0),
            closes: AtomicUsize::new(0),
        }
    }
}

impl SessionFactory for Scripted {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        (self.open)(self.opens.fetch_add(1, Ordering::SeqCst))?;
        Ok(Arc::new(TestSession))
    }

    fn close(&self, _: Arc<dyn Session>, _: Option<Duration>) -> TransportResult<()> {
        (self.close)(self.closes.fetch_add(1, Ordering::SeqCst))
    }

    fn close_for_rebuild(
        &self,
        _: Arc<dyn Session>,
        _: Option<Duration>,
        _: bool,
    ) -> TransportResult<Option<TransportError>> {
        (self.retire)(self.retires.fetch_add(1, Ordering::SeqCst)).map(|()| None)
    }

    fn shutdown_workers(&self, _: Instant) -> TransportResult<Vec<String>> {
        (self.shutdown)(0).map(|()| Vec::new())
    }
}

/// Both opens of the first reconfigure fail, so background recovery follows.
fn failing_redial() -> Scripted {
    Scripted {
        open: Box::new(|index| match index {
            1 | 2 => Err(native("redial failed")),
            _ => Ok(()),
        }),
        ..Scripted::default()
    }
}

struct Immediate;

impl RecoveryClock for Immediate {
    fn wait(&self, _: Duration, cancelled: &AtomicBool) -> bool {
        !cancelled.load(Ordering::Acquire)
    }
}

/// Recovery stays in its backoff until the test drops or uses the sender.
struct Ticks(Mutex<mpsc::Receiver<()>>);

impl RecoveryClock for Ticks {
    fn wait(&self, _: Duration, _: &AtomicBool) -> bool {
        lock_poison(&self.0).recv().is_ok()
    }
}

fn ticks() -> (mpsc::Sender<()>, Ticks) {
    let (tick, ticks) = mpsc::channel();
    (tick, Ticks(Mutex::new(ticks)))
}

fn owner_with(
    factory: &Arc<Scripted>,
    clock: impl RecoveryClock + 'static,
) -> (SessionOwner, NameLog) {
    let (hub, seen) = hub_with_names();
    let owner = SessionOwner::build(
        TransportConfig::default(),
        Arc::clone(factory) as Arc<dyn SessionFactory>,
        Arc::new(clock),
        hub,
    )
    .unwrap();
    (owner, seen)
}

struct Gate {
    entered: mpsc::Receiver<()>,
    release: mpsc::Sender<()>,
}

fn gate() -> (Gate, impl Fn() + Send + Sync) {
    let (enter, entered) = mpsc::channel();
    let (release, released) = mpsc::channel();
    let released = Mutex::new(released);
    let park = move || {
        enter.send(()).unwrap();
        lock_poison(&released).recv_timeout(4 * WAIT).unwrap();
    };
    (Gate { entered, release }, park)
}

fn native(message: &str) -> TransportError {
    TransportError::Native(message.to_owned())
}

fn redial(owner: &SessionOwner) -> thread::JoinHandle<TransportResult<()>> {
    let owner = owner.clone();
    thread::spawn(move || owner.reconfigure(TransportConfig::default()))
}

fn close(owner: &SessionOwner, through_a_lane: bool) -> TransportResult<()> {
    if !through_a_lane {
        return owner.close(Some(WAIT));
    }
    let lane = owner.clone();
    thread::spawn(move || lane.close(Some(WAIT)))
        .join()
        .unwrap()
}

fn reported(owner: &SessionOwner, seen: &NameLog) -> Vec<&'static str> {
    stop(owner);
    lock_poison(seen).clone()
}

#[test]
fn close_during_a_parked_open_that_fails_starts_no_fallback_open() {
    let (gate, park) = gate();
    let factory = Arc::new(Scripted {
        open: Box::new(move |index| {
            if index == 0 {
                return Ok(());
            }
            park();
            Err(native("open failed"))
        }),
        ..Scripted::default()
    });
    let (owner, seen) = owner_with(&factory, Immediate);
    let attempt = redial(&owner);
    gate.entered.recv_timeout(WAIT).unwrap();
    owner
        .close(Some(WAIT))
        .expect("close cancels Opening instead of waiting for it");
    gate.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(
        factory.opens.load(Ordering::SeqCst),
        2,
        "a fallback open ran"
    );
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(reported(&owner, &seen), [OPENED, CLOSED]);
}

#[test]
fn a_before_hook_on_the_background_recovery_thread_may_close() {
    for lane in [false, true] {
        let factory = Arc::new(failing_redial());
        let (owner, seen) = owner_with(&factory, Immediate);
        let (closed, closes) = mpsc::channel();
        let closing = owner.clone();
        owner.set_before_install_hook(Arc::new(move || {
            closed.send(close(&closing, lane)).unwrap();
        }));
        owner.reconfigure(TransportConfig::default()).unwrap_err();
        assert_eq!(closes.recv_timeout(2 * WAIT), Ok(Ok(())), "lane: {lane}");
        wait_for("the close of the rejected candidate", || {
            factory.closes.load(Ordering::SeqCst) == 1
        });
        assert_eq!(owner.health().state, SessionState::Closed);
        assert_eq!(
            owner.last_recovery_error().as_deref(),
            Some("recovery-race-close")
        );
        assert_eq!(reported(&owner, &seen), [OPENED, CLOSED]);
    }
}

#[test]
fn a_completion_hook_on_the_background_recovery_thread_may_close() {
    for lane in [false, true] {
        let factory = Arc::new(failing_redial());
        let (owner, seen) = owner_with(&factory, Immediate);
        let (closed, closes) = mpsc::channel();
        let closing = owner.clone();
        let _hook = owner.on_rebuild_complete(Arc::new(move || {
            closed.send(close(&closing, lane)).unwrap();
        }));
        owner.reconfigure(TransportConfig::default()).unwrap_err();
        assert_eq!(closes.recv_timeout(2 * WAIT), Ok(Ok(())), "lane: {lane}");
        assert_eq!(owner.health().state, SessionState::Closed);
        assert_eq!(reported(&owner, &seen), [OPENED, CLOSED, REOPENED, CLOSED]);
    }
}

#[test]
fn close_times_out_while_retiring_answers_waiters_and_can_be_retried() {
    let (gate, park) = gate();
    let factory = Arc::new(Scripted {
        retire: Box::new(move |_| {
            park();
            Ok(())
        }),
        ..Scripted::default()
    });
    let (owner, seen) = owner_with(&factory, Immediate);
    let attempt = redial(&owner);
    gate.entered.recv_timeout(WAIT).unwrap();
    let putting = owner.clone();
    let (answer, answered) = mpsc::channel();
    thread::spawn(move || answer.send(putting.put("key", b"data")));
    wait_for("the put joining the rebuild", || {
        let inner = owner.shared.inner.lock_poison();
        Arc::strong_count(inner.rebuild.as_ref().unwrap()) == PRODUCER_AND_OWNER + 1
    });
    assert_eq!(
        owner.close(Some(Duration::from_millis(50))),
        Err(TransportError::Timeout)
    );
    assert_eq!(owner.health().state, SessionState::Closing);
    assert_eq!(
        answered.recv_timeout(WAIT),
        Ok(Err(TransportError::Closed)),
        "waiters are answered while the old session is still being closed"
    );
    gate.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.opens.load(Ordering::SeqCst), 1);
    assert_eq!(reported(&owner, &seen), [OPENED, CLOSED]);
}

#[test]
fn close_during_the_first_retire_attempt_prevents_the_retry() {
    let (gate, park) = gate();
    let factory = Arc::new(Scripted {
        retire: Box::new(move |index| {
            assert_eq!(index, 0, "retire retried while close was in progress");
            park();
            Err(TransportError::Timeout)
        }),
        ..Scripted::default()
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let attempt = redial(&owner);
    gate.entered.recv_timeout(WAIT).unwrap();

    assert_eq!(
        owner.close(Some(Duration::from_millis(50))),
        Err(TransportError::Timeout)
    );
    gate.release.send(()).unwrap();

    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    assert_eq!(factory.retires.load(Ordering::SeqCst), 1);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_session_that_failed_to_retire_is_reported_closed_once_by_close() {
    let factory = Arc::new(Scripted {
        retire: Box::new(|_| Err(native("native close failed"))),
        ..Scripted::default()
    });
    let (_tick, clock) = ticks();
    let (owner, seen) = owner_with(&factory, clock);
    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(native("native close failed"))
    );
    assert_eq!(owner.health().state, SessionState::Degraded);
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.opens.load(Ordering::SeqCst), 1);
    assert_eq!(reported(&owner, &seen), [OPENED, CLOSED]);
}

#[test]
fn a_session_that_failed_to_retire_is_reported_closed_once_by_recovery() {
    let factory = Arc::new(Scripted {
        retire: Box::new(|index| match index {
            0 => Err(native("native close failed")),
            _ => Ok(()),
        }),
        ..Scripted::default()
    });
    let (owner, seen) = owner_with(&factory, Immediate);
    owner.reconfigure(TransportConfig::default()).unwrap_err();
    wait_for("the recovered session", || {
        owner.health().state == SessionState::Open
    });
    assert_eq!(reported(&owner, &seen), [OPENED, CLOSED, REOPENED]);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_panicking_before_hook_leaves_degraded_and_recovery_follows() {
    let factory = Arc::new(Scripted::default());
    let (tick, clock) = ticks();
    let (owner, seen) = owner_with(&factory, clock);
    let first = AtomicBool::new(true);
    owner.set_before_install_hook(Arc::new(move || {
        assert!(!first.swap(false, Ordering::SeqCst), "injected hook panic");
    }));
    assert!(
        redial(&owner).join().is_err(),
        "the panic reaches the caller"
    );
    assert_eq!(owner.health().state, SessionState::Degraded);
    assert_eq!(owner.put("key", b"data"), Err(unavailable()));
    assert_eq!(factory.closes.load(Ordering::SeqCst), 1);
    tick.send(()).unwrap();
    wait_for("the recovered session", || {
        owner.health().state == SessionState::Open
    });
    assert_eq!(reported(&owner, &seen), [OPENED, CLOSED, REOPENED]);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_hook_panicking_on_the_recovery_thread_does_not_end_recovery() {
    let factory = Arc::new(failing_redial());
    let (owner, _) = owner_with(&factory, Immediate);
    let first = AtomicBool::new(true);
    owner.set_before_install_hook(Arc::new(move || {
        assert!(!first.swap(false, Ordering::SeqCst), "injected hook panic");
    }));
    owner.reconfigure(TransportConfig::default()).unwrap_err();
    wait_for("the session of the attempt after the panic", || {
        owner.health().state == SessionState::Open
    });
    assert_eq!(factory.closes.load(Ordering::SeqCst), 1);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_panicking_completion_hook_leaves_the_installed_session_open() {
    let factory = Arc::new(Scripted::default());
    let (owner, seen) = owner_with(&factory, Immediate);
    let first = AtomicBool::new(true);
    let _hook = owner.on_rebuild_complete(Arc::new(move || {
        assert!(!first.swap(false, Ordering::SeqCst), "injected hook panic");
    }));
    assert!(redial(&owner).join().is_err());
    assert_eq!(owner.health().state, SessionState::Open);
    owner.reconfigure(TransportConfig::default()).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 0);
    assert_eq!(
        reported(&owner, &seen),
        [OPENED, CLOSED, OPENED, REBUILT, CLOSED, OPENED, REBUILT]
    );
    owner.close(Some(WAIT)).unwrap();
}

/// The first closes of a candidate fail as often as given.
fn stubborn_candidate(failures: usize) -> Scripted {
    Scripted {
        close: Box::new(move |index| {
            if index < failures {
                return Err(native("candidate close failed"));
            }
            Ok(())
        }),
        ..Scripted::default()
    }
}

#[test]
fn a_candidate_that_cannot_be_closed_is_kept_until_a_close_works() {
    let factory = Arc::new(stubborn_candidate(3));
    let (owner, seen) = owner_with(&factory, Immediate);
    let failed = Err(native("candidate close failed"));
    let (closing, in_hook) = (owner.clone(), failed.clone());
    owner.set_before_install_hook(Arc::new(move || {
        assert_eq!(close(&closing, false), in_hook);
    }));
    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(TransportError::Closed)
    );
    assert_eq!(factory.closes.load(Ordering::SeqCst), 2);

    assert_eq!(owner.close(Some(WAIT)), failed);
    assert_eq!(owner.health().state, SessionState::Closing);
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(factory.closes.load(Ordering::SeqCst), 4);
    assert_eq!(
        reported(&owner, &seen),
        [OPENED, CLOSED, "zenoh.diagnostic.unavailable"]
    );
}

#[test]
fn close_waits_for_a_producer_that_is_closing_its_candidate() {
    let (gate, park) = gate();
    let factory = Arc::new(Scripted {
        close: Box::new(move |index| {
            if index == 0 {
                park();
                return Err(native("candidate close failed"));
            }
            Ok(())
        }),
        ..Scripted::default()
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let closing = owner.clone();
    owner.set_before_install_hook(Arc::new(move || {
        assert_eq!(
            closing.close(Some(Duration::ZERO)),
            Err(TransportError::Timeout)
        );
    }));
    let attempt = redial(&owner);
    gate.entered.recv_timeout(WAIT).unwrap();
    assert_eq!(
        owner.close(Some(Duration::from_millis(50))),
        Err(TransportError::Timeout),
        "the candidate is still open"
    );
    gate.release.send(()).unwrap();
    assert_eq!(attempt.join().unwrap(), Err(TransportError::Closed));
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(factory.closes.load(Ordering::SeqCst), 2);
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn a_rebuild_closes_a_candidate_left_by_an_earlier_one_before_it_opens() {
    let factory = Arc::new(stubborn_candidate(1));
    let (tick, clock) = ticks();
    let (owner, _) = owner_with(&factory, clock);
    let first = AtomicBool::new(true);
    owner.set_before_install_hook(Arc::new(move || {
        assert!(!first.swap(false, Ordering::SeqCst), "injected hook panic");
    }));
    assert!(redial(&owner).join().is_err());
    assert_eq!(owner.health().state, SessionState::Degraded);
    assert_eq!(factory.closes.load(Ordering::SeqCst), 1);

    tick.send(()).unwrap();
    wait_for("the recovered session", || {
        owner.health().state == SessionState::Open
    });
    assert_eq!(factory.closes.load(Ordering::SeqCst), 2);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_put_during_recover_fails_at_once() {
    let (gate, park) = gate();
    let factory = Arc::new(Scripted {
        open: Box::new(move |index| {
            if index > 0 {
                park();
            }
            Ok(())
        }),
        ..Scripted::default()
    });
    let (owner, _) = owner_with(&factory, Immediate);
    let recovering = owner.clone();
    let recovery = thread::spawn(move || recovering.recover());
    gate.entered.recv_timeout(WAIT).unwrap();
    let started = Instant::now();
    assert_eq!(owner.put("key", b"data"), Err(unavailable()));
    assert!(started.elapsed() < WAIT, "the put waited for the open");
    gate.release.send(()).unwrap();
    recovery.join().unwrap().unwrap();
    owner.close(Some(WAIT)).unwrap();
}
