use std::sync::mpsc::{channel, Sender};

use zenoh::handlers::FifoChannelHandler;
use zenoh::query::Reply;
use zenoh::sample::Locality;
use zenoh::Wait;

use super::*;
use crate::recovery::SessionOwner;
use crate::session::ZenohSessionFactory;
use crate::{SessionFactory, SessionState, TransportConfig, TransportEvent};

const SHORT_REBUILD: Duration = Duration::from_millis(400);

fn expect_handler_named(error: &TransportError, key: &str) {
    let message = error.to_string();
    assert!(
        message.starts_with("native query effects did not drain before rebuild\n")
            && message.contains(&format!("{key} (running for ")),
        "{message}"
    );
}

fn wait_for_generation(owner: &SessionOwner, generation: u64) {
    crate::test_support::wait_for("the next session", || {
        owner.health().generation == generation && owner.health().state == SessionState::Open
    });
}

mod control;
mod real;

const WAIT: Duration = Duration::from_secs(10);
const QUERY_LIFETIME: Duration = Duration::from_secs(60);

type Replies = FifoChannelHandler<Reply>;

fn open_session() -> ZenohSession {
    let config = TransportConfig {
        listen: vec!["tcp/127.0.0.1:0".to_owned()],
        ..TransportConfig::default()
    };
    let config = zenoh::Config::from_json5(&config.to_json5().unwrap()).unwrap();
    ZenohSession {
        session: zenoh::open(config).wait().unwrap(),
        drops: Arc::new(crate::session::CallbackDrops::default()),
        events: crate::events::EventRecorder::default(),
        callback_lanes: Arc::new(
            crate::lanes::CallbackLanes::new(TransportConfig::DEFAULT_CALLBACK_QUEUE_CAPACITY)
                .unwrap(),
        ),
        query_pool: Arc::new(
            QueryPool::new(TransportConfig::DEFAULT_QUERY_QUEUE_CAPACITY).unwrap(),
        ),
        query_admission: Arc::new(QueryAdmission::new(
            TransportConfig::DEFAULT_QUERY_QUEUE_CAPACITY + QUERY_WORKER_COUNT,
        )),
        native_close: Arc::new(Mutex::new(crate::session::NativeClose::Ready)),
        closing: crate::diagnostics::zenoh::close_reason(),
        listeners: None,
    }
}

fn submit(session: &zenoh::Session, key: &str) -> Replies {
    session
        .get(key)
        .allowed_destination(Locality::SessionLocal)
        .timeout(QUERY_LIFETIME)
        .wait()
        .unwrap()
}

fn expect_reply(replies: Replies) {
    let reply = replies.recv_timeout(WAIT).unwrap().unwrap();
    let sample = reply.into_result().unwrap();
    assert_eq!(sample.payload().to_bytes().as_ref(), b"ok");
}

fn expect_drop(replies: Replies) {
    assert!(
        replies.recv_timeout(WAIT).is_err(),
        "expected a drop without reply"
    );
}

fn expect_handler_failure(replies: Replies) {
    let reply = replies.recv_timeout(WAIT).unwrap().unwrap();
    let error = reply.into_result().unwrap_err();
    assert_eq!(error.payload().to_bytes().as_ref(), b"QUERY_HANDLER_FAILED");
}

struct HeldQueries {
    release: Sender<()>,
    replies: Vec<Replies>,
    _registration: Registration,
}

impl HeldQueries {
    fn release(self) {
        drop(self.release);
        for reply in self.replies {
            expect_reply(reply);
        }
    }

    fn release_without_reply(self) {
        drop(self.release);
        for reply in self.replies {
            expect_drop(reply);
        }
    }
}

fn hold_workers(session: &ZenohSession, count: usize) -> HeldQueries {
    let (entered, started) = channel();
    let (release, held) = channel::<()>();
    let held = Mutex::new(held);
    let registration = session
        .declare_queryable(
            "held",
            Box::new(move |_| {
                entered.send(()).unwrap();
                let _ = held.lock().unwrap().recv();
                Ok(Some(b"ok".to_vec()))
            }),
            0,
        )
        .unwrap();
    let replies = (0..count)
        .map(|_| submit(&session.session, "held"))
        .collect();
    for _ in 0..count {
        started.recv_timeout(WAIT).unwrap();
    }
    HeldQueries {
        release,
        replies,
        _registration: registration,
    }
}

struct FirstSession(Mutex<Option<Arc<ZenohSession>>>);

impl SessionFactory for FirstSession {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let initial = self.0.lock().unwrap().take();
        Ok(initial.unwrap_or_else(|| Arc::new(open_session())))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

fn live_owner() -> (SessionOwner, Arc<ZenohSession>) {
    let native = Arc::new(open_session());
    let factory = Arc::new(FirstSession(Mutex::new(Some(native.clone()))));
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory).unwrap();
    (owner, native)
}

fn wait_for_query_pause(session: &ZenohSession) {
    let admission = &session.query_admission;
    let state = admission.state.lock().unwrap();
    let (state, _) = admission
        .changed
        .wait_timeout_while(state, WAIT, |state| state.mode == Admission::Open)
        .unwrap();
    assert!(state.mode == Admission::Paused);
}

#[test]
fn rebuild_keeps_the_old_session_open_for_running_and_queued_queries() {
    let (owner, native) = live_owner();
    let held = hold_workers(&native, 4);
    let publishing = owner.clone();
    let _queued = native
        .declare_queryable(
            "queued",
            Box::new(move |_| {
                publishing.put("query/side-effect", b"old session still open")?;
                Ok(Some(b"ok".to_vec()))
            }),
            0,
        )
        .unwrap();
    let queued = submit(&native.session, "queued");
    let rebuilding = owner.clone();
    let (done, outcome) = channel();
    let worker = thread::spawn(move || {
        let _ = done.send(rebuilding.reconfigure(TransportConfig::default()));
    });
    wait_for_query_pause(&native);
    let status = owner.health();

    assert_eq!(status.state, SessionState::Open);
    assert_eq!(status.rebuilding_since_ms, None);
    assert_eq!(status.generation, 0);
    assert_eq!(
        outcome.try_recv(),
        Err(std::sync::mpsc::TryRecvError::Empty)
    );
    expect_drop(submit(&native.session, "queued"));
    assert_eq!(native.query_overflow_count(), 1);
    assert_eq!(native.callback_overflow_count(), 0);
    assert_eq!(native.event_count(TransportEvent::QueryableOverflow), 1);
    held.release();
    expect_reply(queued);
    worker.join().unwrap();
    outcome.recv_timeout(WAIT).unwrap().unwrap();
    assert_eq!(owner.health().generation, 1);
}

#[test]
fn rebuild_drain_timeout_preserves_session_and_resumes_query_admission() {
    let (owner, native) = live_owner();
    let held = hold_workers(&native, 1);
    let _ready = native
        .declare_queryable("ready", Box::new(|_| Ok(Some(b"ok".to_vec()))), 0)
        .unwrap();
    let before = owner.config();
    let requested = TransportConfig {
        lease_ms: before.lease_ms + 1000,
        ..before.clone()
    };
    let error = owner.reconfigure(requested).unwrap_err();

    assert_eq!(
        error.to_string(),
        "native query effects did not drain before rebuild"
    );
    assert_eq!(owner.health().state, SessionState::Open);
    assert_eq!(owner.health().generation, 0);
    assert_eq!(owner.config(), before);
    assert!(!native.session.is_closed());
    expect_reply(submit(&native.session, "ready"));
    held.release();
}

/// Gives the first close only a short time and says when a second one starts.
struct ShortFirstClose {
    sessions: FirstSession,
    budgets: Mutex<Vec<Duration>>,
    second: Sender<()>,
}

impl SessionFactory for ShortFirstClose {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        self.sessions.open(config)
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        let mut budget = deadline.unwrap();
        let mut budgets = self.budgets.lock().unwrap();
        budgets.push(budget);
        let attempts = budgets.len();
        drop(budgets);
        if attempts == 1 {
            budget = Duration::from_millis(100);
        } else {
            let _ = self.second.send(());
        }
        session.close(Some(budget))
    }

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        let mut budget = deadline.unwrap();
        let mut budgets = self.budgets.lock().unwrap();
        budgets.push(budget);
        let attempts = budgets.len();
        drop(budgets);
        if attempts == 1 {
            budget = Duration::from_millis(100);
        } else {
            let _ = self.second.send(());
        }
        match session.close_for_rebuild(Some(budget), force_native) {
            Ok(()) => Ok(None),
            Err(error) if session.retired() => Ok(Some(error)),
            Err(error) => Err(error),
        }
    }
}

#[test]
fn recovery_waits_for_a_handler_that_outlasts_the_first_close() {
    let native = Arc::new(open_session());
    let (second, retried) = channel();
    let factory = Arc::new(ShortFirstClose {
        sessions: FirstSession(Mutex::new(Some(native.clone()))),
        budgets: Mutex::default(),
        second,
    });
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory.clone()).unwrap();
    let held = hold_workers(&native, 1);
    let recovering = owner.clone();
    let (done, outcome) = channel();
    let worker = thread::spawn(move || {
        let _ = done.send(recovering.recover());
    });

    if retried.recv_timeout(Duration::from_secs(3)).is_err() {
        panic!("no second close: {:?}", outcome.try_recv());
    }
    held.release();
    assert_eq!(outcome.recv_timeout(WAIT).unwrap(), Ok(()));
    worker.join().unwrap();

    assert!(native.session.is_closed());
    assert_eq!(owner.health().generation, 1);
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 1);
    let budgets = factory.budgets.lock().unwrap().clone();
    assert_eq!(budgets.len(), 2);
    assert!(budgets[1] < Duration::from_secs(11), "{budgets:?}");
    owner.close(Some(WAIT)).unwrap();
}

struct QuickRebuildClose {
    sessions: FirstSession,
    real: ZenohSessionFactory,
}

impl SessionFactory for QuickRebuildClose {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        self.sessions.open(config)
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        _deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        self.real
            .close_for_rebuild(session, Some(Duration::from_millis(500)), force_native)
    }
}

fn quick_rebuild_owner() -> (SessionOwner, Arc<ZenohSession>) {
    let native = Arc::new(open_session());
    let factory = Arc::new(QuickRebuildClose {
        sessions: FirstSession(Mutex::new(Some(native.clone()))),
        real: ZenohSessionFactory::default(),
    });
    let owner = SessionOwner::with_factory(TransportConfig::default(), factory).unwrap();
    (owner, native)
}

#[test]
fn rebuild_closes_the_old_session_but_opens_no_other_while_its_handler_runs() {
    let (owner, native) = quick_rebuild_owner();
    owner.set_rebuild_close_budget_for_test(Duration::from_secs(1));
    let held = hold_workers(&native, 1);

    let began = Instant::now();
    let error = owner.recover().unwrap_err();

    assert!(began.elapsed() < Duration::from_secs(4));
    expect_handler_named(&error, "held");
    assert!(native.session.is_closed());
    assert!(native.retired());
    assert_eq!(owner.health().state, SessionState::Degraded);
    assert_eq!(owner.health().generation, 0);
    held.release_without_reply();
    wait_for_generation(&owner, 1);
    assert_eq!(
        native.event_count(TransportEvent::QueryableCallbackFailed),
        0
    );
    assert_eq!(native.event_count(TransportEvent::QueryableDropFailed), 0);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_closed_query_guard_skips_native_effects_and_failure_events() {
    let (owner, native) = quick_rebuild_owner();
    let (query_sent, query_received) = channel();
    let queryable = native
        .session
        .declare_queryable("guard")
        .callback(move |query| query_sent.send(query).unwrap())
        .wait()
        .unwrap();
    let replies = submit(&native.session, "guard");
    let query = query_received.recv_timeout(WAIT).unwrap();
    owner.recover().unwrap();
    let mut guard = QueryGuard::new(
        query,
        native.events.clone(),
        native.session.clone(),
        Arc::clone(&native.native_close),
    );

    let mut called = false;
    let result = guard.when_open(|| {
        called = true;
        Ok(())
    });

    assert!(result.is_none());
    assert!(!called);
    fail_query(&mut guard);
    drop(guard);
    expect_drop(replies);
    assert_eq!(
        native.event_count(TransportEvent::QueryableCallbackFailed),
        0
    );
    assert_eq!(native.event_count(TransportEvent::QueryableDropFailed), 0);
    let _ = queryable.undeclare().wait();
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_reopen_waits_for_a_handler_of_the_closed_session() {
    let (owner, native) = quick_rebuild_owner();
    let held = hold_workers(&native, 1);
    native.session.close().wait().unwrap();
    let publishing = owner.clone();
    let (done, outcome) = channel();
    let worker = thread::spawn(move || {
        let _ = done.send(publishing.put("query/reopen", b"reopens"));
    });

    crate::test_support::wait_for("the reopen to wait for the handler", || {
        native.query_admission.state.lock().unwrap().retired
    });
    assert_eq!(
        outcome.try_recv(),
        Err(std::sync::mpsc::TryRecvError::Empty)
    );
    assert_eq!(owner.health().generation, 0);
    held.release_without_reply();
    outcome.recv_timeout(WAIT).unwrap().unwrap();
    worker.join().unwrap();
    assert_eq!(owner.health().generation, 1);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_retired_admission_starts_no_handler_and_names_the_running_ones() {
    let admission = Arc::new(QueryAdmission::new(4));
    let key: Arc<str> = "effect/**".into();
    let mut running = admission.reserve().unwrap();
    let mut late = admission.reserve().unwrap();
    assert!(running.start(&key));

    let error = admission.finish_handlers(Instant::now()).unwrap_err();
    expect_handler_named(&error, "effect/**");
    assert!(!late.start(&key), "a handler started on a retired session");

    let waiting = Arc::clone(&admission);
    let worker = thread::spawn(move || waiting.finish_handlers(Instant::now() + WAIT));
    drop(running);
    assert_eq!(worker.join().unwrap(), Ok(()));
}

#[test]
fn close_cancels_a_rebuild_drain_and_leaves_the_native_session_open_until_retry() {
    let (owner, native) = live_owner();
    let held = hold_workers(&native, 1);
    let began = Instant::now();
    let rebuilding = owner.clone();
    let (done, outcome) = channel();
    let worker = thread::spawn(move || {
        let _ = done.send(rebuilding.reconfigure(TransportConfig::default()));
    });
    wait_for_query_pause(&native);
    assert_eq!(
        outcome.try_recv(),
        Err(std::sync::mpsc::TryRecvError::Empty)
    );
    let close = owner.close(Some(Duration::from_millis(50)));
    let rebuild = outcome.recv_timeout(WAIT);
    assert!(began.elapsed() < Duration::from_secs(4));

    assert_eq!(
        close.unwrap_err().to_string(),
        "native query effects did not drain"
    );
    assert_eq!(rebuild, Ok(Err(TransportError::Closed)));
    assert_eq!(owner.health().state, SessionState::Closing);
    assert!(!native.session.is_closed());
    drop(held);
    worker.join().unwrap();
    owner.close(Some(WAIT)).unwrap();
    assert!(native.session.is_closed());
    assert_eq!(owner.health().generation, 0);
}

#[test]
fn concurrent_reconfigures_install_in_order_while_recovery_respects_the_drain() {
    let (owner, native) = live_owner();
    let held = hold_workers(&native, 1);
    let before = owner.config();
    let first_config = TransportConfig {
        lease_ms: before.lease_ms + 1000,
        ..before.clone()
    };
    let second_config = TransportConfig {
        lease_ms: before.lease_ms + 2000,
        ..before
    };
    let installing = owner.clone();
    let first = thread::spawn(move || installing.reconfigure(first_config));
    wait_for_query_pause(&native);

    assert!(owner.recover().is_err());
    assert_eq!(owner.health().generation, 0);
    assert!(!native.session.is_closed());

    let installing = owner.clone();
    let requested = second_config.clone();
    let (ready, started) = channel();
    let second = thread::spawn(move || {
        ready.send(()).unwrap();
        installing.reconfigure(requested)
    });
    started.recv_timeout(WAIT).unwrap();
    held.release();

    first.join().unwrap().unwrap();
    second.join().unwrap().unwrap();
    assert_eq!(owner.health().generation, 2);
    assert_eq!(owner.config(), second_config);
}

#[test]
fn query_pool_shutdown_joins_workers() {
    let pool = QueryPool::new(TransportConfig::DEFAULT_QUERY_QUEUE_CAPACITY).unwrap();
    assert!(pool.shutdown(Duration::from_secs(1)));
    assert!(pool.shutdown(Duration::from_secs(1)));
}

#[test]
fn flooded_handler_has_256_outstanding_and_leaves_room_for_another_handler() {
    let session = open_session();
    let held = hold_workers(&session, 3);
    let (entered, started) = channel();
    let (release, blocked) = channel::<()>();
    let blocked = Mutex::new(blocked);
    let mut registration = session
        .declare_queryable(
            "flood/**",
            Box::new(move |key| {
                if key == "flood/blocked" {
                    entered.send(()).unwrap();
                    let _ = blocked.lock().unwrap().recv();
                }
                Ok(Some(b"ok".to_vec()))
            }),
            0,
        )
        .unwrap();
    let _other = session
        .declare_query_handler(
            "other",
            Box::new(|key, _| Ok(vec![(key.to_owned(), b"ok".to_vec())])),
            0,
        )
        .unwrap();
    let first = submit(&session.session, "flood/blocked");
    started.recv_timeout(WAIT).unwrap();
    let backlog: Vec<_> = (0..255)
        .map(|_| submit(&session.session, "flood/queued"))
        .collect();
    let rejected = submit(&session.session, "flood/queued");
    let other = submit(&session.session, "other");
    assert_eq!(session.query_overflow_count(), 1);
    assert_eq!(session.callback_overflow_count(), 0);
    expect_drop(rejected);
    registration.close();
    registration.close();
    held.release();
    expect_reply(other);
    drop(release);
    expect_reply(first);
    for reply in backlog {
        expect_reply(reply);
    }
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn two_flooded_handlers_fill_exactly_512_queued_queries() {
    let session = open_session();
    let held = hold_workers(&session, 4);
    let _first = session
        .declare_query_handler(
            "first",
            Box::new(|key, _| Ok(vec![(key.to_owned(), b"ok".to_vec())])),
            0,
        )
        .unwrap();
    let _second = session
        .declare_queryable("second", Box::new(|_| Ok(Some(b"ok".to_vec()))), 0)
        .unwrap();
    let _third = session
        .declare_queryable("third", Box::new(|_| Ok(Some(b"ok".to_vec()))), 0)
        .unwrap();
    let backlog: Vec<_> = ["first", "second"]
        .into_iter()
        .flat_map(|key| {
            (0..256)
                .map(|_| submit(&session.session, key))
                .collect::<Vec<_>>()
        })
        .collect();
    assert_eq!(session.query_status(), vec![(4, 512)]);
    assert_eq!(session.query_overflow_count(), 0);
    assert_eq!(session.callback_overflow_count(), 0);
    expect_drop(submit(&session.session, "third"));
    assert_eq!(session.query_overflow_count(), 1);
    assert_eq!(session.callback_overflow_count(), 0);
    held.release();
    for reply in backlog {
        expect_reply(reply);
    }

    let held = hold_workers(&session, 4);
    let retry: Vec<_> = (0..256)
        .map(|_| submit(&session.session, "third"))
        .collect();
    assert_eq!(session.query_overflow_count(), 1);
    assert_eq!(session.callback_overflow_count(), 0);
    held.release();
    for reply in retry {
        expect_reply(reply);
    }
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn queued_queries_can_reply_or_finish_silently_after_the_native_callback_returns() {
    let session = open_session();
    let held = hold_workers(&session, 4);
    let _registration = session
        .declare_queryable(
            "lifetime/**",
            Box::new(|key| Ok((key == "lifetime/reply").then(|| b"ok".to_vec()))),
            0,
        )
        .unwrap();
    let replies = submit(&session.session, "lifetime/reply");
    let silent = submit(&session.session, "lifetime/silent");

    held.release();
    expect_reply(replies);
    expect_drop(silent);
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn overflow_reporting_does_not_wait_for_the_event_sink() {
    let mut session = open_session();
    let held = hold_workers(&session, 4);
    let (entered, started) = channel();
    let (release, blocked) = channel::<()>();
    let blocked = Mutex::new(blocked);
    let hub = crate::diagnostics::DiagnosticHub::new(Some(Arc::new(move |event| {
        if event == TransportEvent::QueryableOverflow {
            entered.send(()).unwrap();
            let _ = blocked.lock().unwrap().recv();
        }
    })))
    .unwrap();
    session.events = crate::events::EventRecorder::with_hub(hub);
    let _registration = session
        .declare_queryable("flood", Box::new(|_| Ok(Some(b"ok".to_vec()))), 0)
        .unwrap();
    let backlog: Vec<_> = (0..256)
        .map(|_| submit(&session.session, "flood"))
        .collect();
    let (finished, returned) = channel();
    let native = session.session.clone();
    let request = thread::spawn(move || finished.send(submit(&native, "flood")).unwrap());
    started.recv_timeout(WAIT).unwrap();
    let result = returned.recv_timeout(Duration::from_secs(2));
    drop(release);
    request.join().unwrap();
    expect_drop(result.expect("query dispatch waited on the overflow event sink"));
    held.release();
    for reply in backlog {
        expect_reply(reply);
    }
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn streaming_handler_replies_before_it_finishes_and_reports_a_later_panic() {
    let session = open_session();
    let (finish, waiting) = channel::<()>();
    let waiting = Mutex::new(waiting);
    let _registration = session
        .declare_streaming_query_handler(
            "stream",
            Box::new(move |key, _, reply| {
                reply(key.to_owned(), b"first".to_vec())?;
                let _ = waiting.lock().unwrap().recv_timeout(WAIT);
                panic!("handler panicked after first reply");
            }),
            0,
        )
        .unwrap();
    let replies = session
        .session
        .get("stream")
        .allowed_destination(Locality::SessionLocal)
        .consolidation(zenoh::query::ConsolidationMode::None)
        .timeout(WAIT)
        .wait()
        .unwrap();

    let first = replies
        .recv_timeout(Duration::from_secs(3))
        .unwrap()
        .expect("first reply must arrive while the handler is still running");
    assert_eq!(
        first.into_result().unwrap().payload().to_bytes().as_ref(),
        b"first"
    );
    drop(finish);
    expect_handler_failure(replies);
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn error_and_panic_return_handler_places_and_leave_workers_available() {
    let session = open_session();
    let _single = session
        .declare_queryable(
            "single/**",
            Box::new(|key| match key {
                "single/error" => Err(TransportError::Native("handler error".to_owned())),
                "single/panic" => panic!("single handler panic"),
                _ => Ok(Some(b"ok".to_vec())),
            }),
            0,
        )
        .unwrap();
    let _multi = session
        .declare_query_handler(
            "multi/**",
            Box::new(|key, _| match key {
                "multi/error" => Err(TransportError::Native("handler error".to_owned())),
                "multi/panic" => panic!("multi handler panic"),
                _ => Ok(vec![(key.to_owned(), b"ok".to_vec())]),
            }),
            0,
        )
        .unwrap();
    for handler in ["single", "multi"] {
        for failure in ["error", "panic"] {
            let key = format!("{handler}/{failure}");
            for _ in 0..256 {
                expect_handler_failure(submit(&session.session, &key));
            }
            expect_reply(submit(&session.session, &format!("{handler}/ok")));
        }
    }
    assert_eq!(
        session.event_count(TransportEvent::QueryableCallbackFailed),
        1024
    );
    assert_eq!(session.callback_overflow_count(), 0);
    assert_eq!(session.query_overflow_count(), 0);
    session.close(Some(WAIT)).unwrap();
}

#[test]
fn fresh_pool_admits_capacity_plus_one_query_per_worker_before_refusing_one() {
    for capacity in [0, 1, 16] {
        let pool = QueryPool::new(capacity).unwrap();
        let limit = capacity + QUERY_WORKER_COUNT;
        let admission = Arc::new(QueryAdmission::new(limit));
        let accepted: Vec<_> = (0..limit).map(|_| admission.reserve()).collect();
        assert!(
            accepted.iter().all(Result::is_ok),
            "capacity {capacity}: a query inside the limit was refused"
        );

        let refused = admission.reserve();
        assert_eq!(
            refused.as_ref().err(),
            Some(&TransportError::Overloaded),
            "capacity {capacity}: one query over the limit was admitted"
        );
        assert_eq!(
            admission.state.lock().unwrap().outstanding,
            limit,
            "capacity {capacity}: a refused query must not hold a place"
        );

        drop(accepted);
        assert_eq!(admission.state.lock().unwrap().outstanding, 0);
        assert!(
            admission.reserve().is_ok(),
            "capacity {capacity}: finished queries did not free their places"
        );
        assert!(pool.shutdown(WAIT));
    }
}
