use std::sync::atomic::AtomicBool;

use crate::diagnostics::DiagnosticHub;
use crate::recovery::RecoveryClock;
use crate::session::{CallbackDrops, ZenohSessionFactory};

use super::*;

pub(crate) struct RealFactory {
    real: ZenohSessionFactory,
    calls: AtomicUsize,
    fail_opens: AtomicUsize,
    pause_open: Mutex<Option<(usize, Sender<()>, Receiver<()>)>>,
    opened: Mutex<Vec<Arc<ZenohSession>>>,
    forced_closes: AtomicUsize,
}

impl RealFactory {
    pub(crate) fn new() -> Arc<Self> {
        Arc::new(Self {
            real: ZenohSessionFactory::default(),
            calls: AtomicUsize::new(0),
            fail_opens: AtomicUsize::new(0),
            pause_open: Mutex::new(None),
            opened: Mutex::new(Vec::new()),
            forced_closes: AtomicUsize::new(0),
        })
    }

    pub(crate) fn real(&self, index: usize) -> Arc<ZenohSession> {
        self.opened.lock().unwrap()[index].clone()
    }

    /// A session beside the owner's, on the same workers.
    fn other(&self) -> Arc<ZenohSession> {
        self.real.open_native(&TransportConfig::default()).unwrap()
    }

    pub(crate) fn fail_next(&self, count: usize) {
        self.fail_opens.store(count, Ordering::Release);
    }

    pub(crate) fn hold_open(&self, index: usize) -> (Receiver<()>, Sender<()>) {
        let (entered, opening) = channel();
        let (release, held) = channel();
        *self.pause_open.lock().unwrap() = Some((index, entered, held));
        (opening, release)
    }
}

impl SessionFactory for RealFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let index = self.calls.fetch_add(1, Ordering::Relaxed);
        let pause = self
            .pause_open
            .lock()
            .unwrap()
            .take_if(|pause| pause.0 == index);
        if let Some((_, entered, held)) = pause {
            entered.send(()).unwrap();
            let _ = held.recv();
        }
        if self
            .fail_opens
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |left| {
                left.checked_sub(1)
            })
            .is_ok()
        {
            return Err(TransportError::Native("open failed".to_owned()));
        }
        let session = self.real.open_native(config)?;
        self.opened.lock().unwrap().push(session.clone());
        Ok(session)
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        self.forced_closes
            .fetch_add(usize::from(force_native), Ordering::Relaxed);
        self.real.close_for_rebuild(session, deadline, force_native)
    }

    fn close_candidate(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        self.real.close_candidate(session, deadline)
    }

    fn shutdown_workers(&self, end: Instant) -> TransportResult<Vec<String>> {
        self.real.shutdown_workers(end)
    }

    fn share_drops(&self, drops: Arc<CallbackDrops>) {
        self.real.share_drops(drops);
    }

    fn share_diagnostics(&self, diagnostics: Arc<DiagnosticHub>) {
        self.real.share_diagnostics(diagnostics);
    }
}

struct ImmediateClock;

impl RecoveryClock for ImmediateClock {
    fn wait(&self, _: Duration, _: &AtomicBool) -> bool {
        true
    }
}

#[test]
fn reconfigure_starts_its_close_budget_after_background_recovery() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory_and_clock(
        TransportConfig::default(),
        factory.clone(),
        Arc::new(ImmediateClock),
    )
    .unwrap();
    owner.set_rebuild_close_budget_for_test(Duration::from_secs(1));
    factory.fail_next(2);
    let (opening, release) = factory.hold_open(3);
    owner.reconfigure(TransportConfig::default()).unwrap_err();
    opening.recv_timeout(WAIT).unwrap();
    let reconfiguring = owner.clone();
    let (ready, started) = channel();
    let second = thread::spawn(move || {
        ready.send(()).unwrap();
        reconfiguring.reconfigure(TransportConfig::default())
    });
    started.recv_timeout(WAIT).unwrap();

    thread::sleep(Duration::from_millis(1200));
    release.send(()).unwrap();

    second.join().unwrap().unwrap();
    assert_eq!(
        factory.forced_closes.load(Ordering::Relaxed),
        0,
        "the wait for recovery used up the close budget"
    );
    assert!(factory.real(1).session.is_closed());
    assert!(!factory.real(2).session.is_closed());
    assert_eq!(owner.health().generation, 2);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn close_without_a_session_stops_shared_workers() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    factory.fail_next(2);
    owner.reconfigure(TransportConfig::default()).unwrap_err();

    owner.close(Some(WAIT)).unwrap();

    assert_eq!(factory.real(0).query_pool.status(), [(0, 512)]);
    assert!(factory.real(0).query_pool.is_shutdown());
    assert!(factory.real(0).callback_lanes.is_shutdown());
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn close_without_a_session_times_out_while_an_old_query_runs() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    owner.set_rebuild_close_budget_for_test(SHORT_REBUILD);
    let native = factory.real(0);
    let held = hold_workers(&native, 1);
    native.session.close().wait().unwrap();
    factory.fail_next(2);
    owner.reconfigure(TransportConfig::default()).unwrap_err();

    assert_eq!(
        owner.close(Some(Duration::from_millis(50))),
        Err(TransportError::Timeout)
    );
    assert_eq!(owner.health().state, SessionState::Closing);

    held.release_without_reply();
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(native.query_pool.status(), [(0, 512)]);
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn the_query_limit_is_shared_by_old_and_new_sessions() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let first = factory.real(0);
    let other_session = factory.other();
    let held = hold_workers(&other_session, 4);
    first.session.close().wait().unwrap();
    owner.put("query/reopen", b"reopens").unwrap();
    let current = factory.real(1);
    let mut registrations = Vec::new();
    for key in ["shared-a", "shared-b", "shared-c", "shared-d"] {
        registrations.push(
            current
                .declare_queryable(key, Box::new(|_| Ok(None)), 0)
                .unwrap(),
        );
    }

    let mut replies = Vec::new();
    for key in ["shared-a", "shared-b", "shared-c", "shared-d"] {
        replies.extend((0..128).map(|_| submit(&current.session, key)));
    }
    let rejected = submit(&current.session, "shared-a");
    expect_drop(rejected);
    assert_eq!(current.query_overflow_count(), 1);

    held.release();
    for reply in replies {
        expect_drop(reply);
    }
    for mut registration in registrations {
        registration.close();
    }
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn the_per_handler_limit_survives_replay() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let first = factory.real(0);
    let other_session = factory.other();
    let held = hold_workers(&other_session, 4);
    let _capped = owner
        .declare_queryable_native("capped", Box::new(|_| Ok(None)), 0)
        .unwrap();
    let queued: Vec<_> = (0..256).map(|_| submit(&first.session, "capped")).collect();
    first.session.close().wait().unwrap();
    owner.put("query/reopen", b"reopens").unwrap();
    let current = factory.real(1);

    let rejected = submit(&current.session, "capped");
    expect_drop(rejected);
    assert_eq!(current.query_overflow_count(), 1);
    let mut other = current
        .declare_queryable("other", Box::new(|_| Ok(None)), 0)
        .unwrap();
    let accepted = submit(&current.session, "other");

    held.release();
    for reply in queued {
        expect_drop(reply);
    }
    expect_drop(accepted);
    other.close();
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_blocked_reply_does_not_delay_forced_close() {
    let (owner, native) = quick_rebuild_owner();
    let (query_sent, query_received) = channel();
    let queryable = native
        .session
        .declare_queryable("blocked-reply")
        .callback(move |query| query_sent.send(query).unwrap())
        .wait()
        .unwrap();
    let replies = submit(&native.session, "blocked-reply");
    let query = query_received.recv_timeout(WAIT).unwrap();
    let guard = QueryGuard::new(
        query,
        native.events.clone(),
        native.session.clone(),
        Arc::clone(&native.native_close),
    );
    let (entered, waiting) = channel();
    let (release, blocked) = channel::<()>();
    let blocked = Mutex::new(blocked);
    let worker = thread::spawn(move || {
        guard.when_open(|| {
            entered.send(()).unwrap();
            let _ = blocked.lock().unwrap().recv();
            Ok(())
        })
    });
    waiting.recv_timeout(WAIT).unwrap();

    owner.recover().unwrap();

    release.send(()).unwrap();
    assert_eq!(worker.join().unwrap(), Some(Ok(())));
    expect_drop(replies);
    let _ = queryable.undeclare().wait();
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn close_during_candidate_open_leaves_no_workers() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let (opening, release) = factory.hold_open(1);
    let reconfiguring = owner.clone();
    let worker = thread::spawn(move || reconfiguring.reconfigure(TransportConfig::default()));
    opening.recv_timeout(WAIT).unwrap();

    owner.close(Some(WAIT)).unwrap();
    release.send(()).unwrap();

    assert_eq!(worker.join().unwrap(), Err(TransportError::Closed));
    assert_eq!(factory.opened.lock().unwrap().len(), 1);
    assert_eq!(factory.real(0).query_pool.status(), [(0, 512)]);
    assert!(factory.real(0).query_pool.is_shutdown());
    assert!(factory.real(0).callback_lanes.is_shutdown());
    assert_eq!(owner.health().state, SessionState::Closed);
}

struct BusySink {
    entered: Sender<()>,
    release: Mutex<Receiver<()>>,
}

impl crate::Sink for BusySink {
    fn send(&self, _: crate::TransportSample) {
        let _ = self.entered.send(());
        let _ = self.release.lock().unwrap().recv();
    }
}

fn busy_callback(owner: &SessionOwner) -> (crate::Registration, Sender<()>) {
    let (entered, started) = channel();
    let (release, held) = channel();
    let registration = owner
        .subscribe_native(
            "busy",
            Arc::new(BusySink {
                entered,
                release: Mutex::new(held),
            }),
            1,
        )
        .unwrap();
    owner.put("busy", b"start").unwrap();
    started.recv_timeout(WAIT).unwrap();
    (registration, release)
}

#[test]
fn a_busy_callback_costs_close_one_second_once() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory).unwrap();
    let (_registration, release) = busy_callback(&owner);

    let began = Instant::now();
    owner.close(Some(WAIT)).unwrap();
    let took = began.elapsed();

    assert!(took >= Duration::from_secs(1), "{took:?}");
    assert!(took < Duration::from_millis(1900), "{took:?}");
    assert_eq!(
        owner.take_callback_workers_still_running(),
        ["mobe-zenoh-callback-0"]
    );
    release.send(()).unwrap();
}

#[test]
fn close_without_a_session_names_a_busy_callback() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let (_registration, release) = busy_callback(&owner);
    factory.fail_next(2);
    owner.reconfigure(TransportConfig::default()).unwrap_err();

    owner.close(Some(WAIT)).unwrap();

    assert_eq!(
        owner.take_callback_workers_still_running(),
        ["mobe-zenoh-callback-0"]
    );
    release.send(()).unwrap();
}

#[test]
fn a_plain_query_handler_keeps_its_limit_across_replay() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let first = factory.real(0);
    let other_session = factory.other();
    let held = hold_workers(&other_session, 4);
    let _capped = owner
        .declare_query_handler_native("plain", Box::new(|_, _| Ok(Vec::new())), 0)
        .unwrap();
    let queued: Vec<_> = (0..256).map(|_| submit(&first.session, "plain")).collect();
    first.session.close().wait().unwrap();
    owner.put("query/reopen", b"reopens").unwrap();
    let current = factory.real(1);

    expect_drop(submit(&current.session, "plain"));
    assert_eq!(current.query_overflow_count(), 1);

    held.release();
    for reply in queued {
        expect_drop(reply);
    }
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_query_queued_before_a_reopen_never_reaches_its_handler() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let first = factory.real(0);
    let other_session = factory.other();
    let held = hold_workers(&other_session, 4);
    let calls = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&calls);
    let _single = owner
        .declare_queryable_native(
            "effect/single",
            Box::new(move |_| {
                counted.fetch_add(1, Ordering::SeqCst);
                Ok(Some(b"ok".to_vec()))
            }),
            0,
        )
        .unwrap();
    let counted = Arc::clone(&calls);
    let _multi = owner
        .declare_query_handler_native(
            "effect/multi",
            Box::new(move |key, _| {
                counted.fetch_add(1, Ordering::SeqCst);
                Ok(vec![(key.to_owned(), b"ok".to_vec())])
            }),
            0,
        )
        .unwrap();
    let queued = [
        submit(&first.session, "effect/single"),
        submit(&first.session, "effect/multi"),
    ];
    first.session.close().wait().unwrap();
    owner.put("query/reopen", b"reopens").unwrap();
    let current = factory.real(1);

    held.release();
    for reply in queued {
        expect_drop(reply);
    }
    current
        .query_admission
        .drain(Instant::now() + WAIT, false)
        .unwrap();
    first
        .query_admission
        .drain(Instant::now() + WAIT, false)
        .unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 0);

    expect_reply(submit(&current.session, "effect/single"));
    expect_reply(submit(&current.session, "effect/multi"));
    assert_eq!(calls.load(Ordering::SeqCst), 2);
    owner.close(Some(WAIT)).unwrap();
}

fn fail_native_close(session: &ZenohSession) {
    let (done, completion) = channel();
    done.send(Err(TransportError::Native("close refused".to_owned())))
        .unwrap();
    *session.native_close.lock().unwrap() = NativeClose::Pending(completion);
}

#[test]
fn a_failed_native_close_stops_the_workers_and_is_tried_again() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let native = factory.real(0);
    fail_native_close(&native);

    assert_eq!(
        owner.close(Some(WAIT)),
        Err(TransportError::Native("close refused".to_owned()))
    );
    assert_eq!(native.query_pool.status(), [(0, 512)]);
    assert!(native.callback_lanes.is_shutdown());
    assert_eq!(owner.health().state, SessionState::Closing);

    owner.close(Some(WAIT)).unwrap();
    assert!(native.session.is_closed());
    assert_eq!(owner.health().state, SessionState::Closed);
}

#[test]
fn close_closes_a_candidate_whose_rebuild_is_held_up_in_a_hook() {
    let factory = RealFactory::new();
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let (entered, in_hook) = channel();
    let (release, held) = channel::<()>();
    let held = Mutex::new(held);
    let _hook = owner.on_rebuild(Arc::new(move || {
        entered.send(()).unwrap();
        let _ = held.lock().unwrap().recv();
    }));
    let reconfiguring = owner.clone();
    let worker = thread::spawn(move || reconfiguring.reconfigure(TransportConfig::default()));
    in_hook.recv_timeout(WAIT).unwrap();
    let candidate = factory.real(1);
    fail_native_close(&candidate);

    assert_eq!(
        owner.close(Some(WAIT)),
        Err(TransportError::Native("close refused".to_owned()))
    );
    assert!(!candidate.session.is_closed());
    owner.close(Some(WAIT)).unwrap();
    let closed_in_time = candidate.session.is_closed();
    let state = owner.health().state;

    release.send(()).unwrap();
    assert_eq!(worker.join().unwrap(), Err(TransportError::Closed));
    assert!(closed_in_time, "close left the candidate open");
    assert_eq!(state, SessionState::Closed);
    assert_eq!(candidate.query_pool.status(), [(0, 512)]);
}

#[test]
fn a_stuck_handler_is_named_in_the_log_and_never_writes_to_a_later_session() {
    let factory = RealFactory::new();
    let (owner, seen) = crate::test_support::owner_with_events(factory.clone());
    owner.set_rebuild_close_budget_for_test(SHORT_REBUILD);
    let first = factory.real(0);
    let (entered, started) = channel();
    let (release, held) = channel::<()>();
    let held = Mutex::new(held);
    let (wrote, written) = channel();
    let writing = owner.clone();
    let _registration = owner
        .declare_queryable_native(
            "stuck",
            Box::new(move |_| {
                entered.send(()).unwrap();
                let _ = held.lock().unwrap().recv();
                let _ = wrote.send((writing.put("effect", b"late"), writing.health().generation));
                Ok(None)
            }),
            0,
        )
        .unwrap();
    let reply = submit(&first.session, "stuck");
    started.recv_timeout(WAIT).unwrap();
    first.session.close().wait().unwrap();

    let error = owner.put("query/reopen", b"reopens").unwrap_err();
    expect_handler_named(&error, "stuck");
    assert_eq!(factory.opened.lock().unwrap().len(), 1);
    crate::test_support::wait_for("the log entry", || {
        seen.lock().unwrap().iter().any(|event| {
            let event = format!("{event:?}");
            event.contains("old_query_handlers_running") && event.contains("stuck (running for ")
        })
    });

    release.send(()).unwrap();
    let (write, generation) = written.recv_timeout(WAIT).unwrap();
    assert!(write.is_err(), "the old handler wrote to a session");
    assert_eq!(generation, 0);
    expect_drop(reply);
    wait_for_generation(&owner, 1);
    owner.close(Some(WAIT)).unwrap();
}
