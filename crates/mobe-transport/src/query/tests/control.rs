// The query control of the transport: drain_queries and resume_queries (#2144).
// The pause belongs to the transport, so every rule that names a new session is
// checked against the session installed after the drain. Handlers are parked on
// channels; an elapsed wait is proof only where the 5-second drain budget itself
// is the rule under test.
// The pause of a rebuild is independent of the pause of drain_queries. A rebuild
// is held open at the close of the old session, after that session was taken out.
use std::sync::atomic::AtomicBool;
use std::sync::mpsc::TryRecvError;

use super::*;
use crate::recovery::RecoveryClock;

const DRAIN_ERROR: &str = "native query effects did not drain before rebuild";
const CUT_SHORT: Duration = Duration::from_secs(4);

#[derive(Default)]
struct Sessions {
    opened: Mutex<Vec<Arc<ZenohSession>>>,
    failures: AtomicUsize,
    close_gate: Mutex<Option<(Sender<()>, Receiver<()>)>>,
}

impl Sessions {
    fn current(&self) -> Arc<ZenohSession> {
        self.opened.lock().unwrap().last().unwrap().clone()
    }

    fn hold_next_close(&self) -> (Receiver<()>, Sender<()>) {
        let (entered, closing) = channel();
        let (release, held) = channel();
        *self.close_gate.lock().unwrap() = Some((entered, held));
        (closing, release)
    }
}

impl SessionFactory for Sessions {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        if self
            .failures
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |left| {
                left.checked_sub(1)
            })
            .is_ok()
        {
            return Err(TransportError::Native("open failed".to_owned()));
        }
        let session = Arc::new(open_session());
        self.opened.lock().unwrap().push(session.clone());
        Ok(session)
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        let gate = self.close_gate.lock().unwrap().take();
        if let Some((entered, held)) = gate {
            entered.send(()).unwrap();
            let _ = held.recv();
        }
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        let gate = self.close_gate.lock().unwrap().take();
        if let Some((entered, held)) = gate {
            entered.send(()).unwrap();
            let _ = held.recv();
        }
        match session.close_for_rebuild(deadline, force_native) {
            Ok(()) => Ok(None),
            Err(error) if session.retired() => Ok(Some(error)),
            Err(error) => Err(error),
        }
    }
}

struct GatedClock(Mutex<Receiver<()>>);

impl RecoveryClock for GatedClock {
    fn wait(&self, _: Duration, _: &AtomicBool) -> bool {
        self.0.lock().unwrap().recv().is_ok()
    }
}

struct Rig {
    owner: SessionOwner,
    sessions: Arc<Sessions>,
    recover: Sender<()>,
    rebuilt: Receiver<()>,
    _registrations: Vec<Registration>,
}

fn rig() -> Rig {
    let sessions = Arc::new(Sessions::default());
    let (recover, gate) = channel();
    let owner = SessionOwner::with_factory_and_clock(
        TransportConfig::default(),
        sessions.clone(),
        Arc::new(GatedClock(Mutex::new(gate))),
    )
    .unwrap();
    let (installed, rebuilt) = channel();
    let installed = Mutex::new(installed);
    let hook = owner.on_rebuild_complete(Arc::new(move || {
        let _ = installed.lock().unwrap().send(());
    }));
    let ready = owner
        .declare_queryable_native("ready", Box::new(|_| Ok(Some(b"ok".to_vec()))), 0)
        .unwrap();
    Rig {
        owner,
        sessions,
        recover,
        rebuilt,
        _registrations: vec![hook, ready],
    }
}

impl Rig {
    fn ask(&self) -> Replies {
        submit(&self.sessions.current().session, "ready")
    }

    fn drain_in_background(&self) -> Receiver<TransportResult<()>> {
        let draining = self.owner.clone();
        let (done, outcome) = channel();
        thread::spawn(move || {
            let _ = done.send(draining.drain_queries());
        });
        outcome
    }

    fn expect_paused_until_resumed(&self) {
        expect_drop(self.ask());
        self.owner.resume_queries();
        expect_reply(self.ask());
    }
}

fn expect_drain_error(result: TransportResult<()>) {
    assert_eq!(result.unwrap_err().to_string(), DRAIN_ERROR);
}

#[test]
fn drain_refuses_new_queries_and_waits_for_running_and_queued_ones() {
    let rig = rig();
    let native = rig.sessions.current();
    let held = hold_workers(&native, 4);
    let publishing = rig.owner.clone();
    let _queued = native
        .declare_queryable(
            "queued",
            Box::new(move |_| {
                publishing.put("query/side-effect", b"session still open")?;
                Ok(Some(b"ok".to_vec()))
            }),
            0,
        )
        .unwrap();
    let queued = submit(&native.session, "queued");
    let outcome = rig.drain_in_background();
    wait_for_query_pause(&native);

    expect_drop(rig.ask());
    expect_drop(rig.ask());
    assert_eq!(native.event_count(TransportEvent::QueryableOverflow), 1);
    rig.owner.put("query/other", b"not held up").unwrap();
    assert_eq!(rig.owner.health().state, SessionState::Open);
    assert_eq!(outcome.try_recv(), Err(TryRecvError::Empty));

    held.release();
    expect_reply(queued);
    outcome.recv_timeout(WAIT).unwrap().unwrap();
    assert_eq!(rig.owner.health().generation, 0);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn drain_timeout_keeps_the_pause_and_the_session() {
    let rig = rig();
    let native = rig.sessions.current();
    let held = hold_workers(&native, 1);

    expect_drain_error(rig.owner.drain_queries());
    assert_eq!(rig.owner.health().state, SessionState::Open);
    expect_drop(rig.ask());
    held.release();
    rig.owner.drain_queries().unwrap();
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_native_reconfigure_that_does_not_drain_leaves_the_pause() {
    let rig = rig();
    let native = rig.sessions.current();
    let held = hold_workers(&native, 1);

    expect_drain_error(rig.owner.drain_queries());
    expect_drain_error(rig.owner.reconfigure(TransportConfig::default()));
    assert_eq!(rig.owner.health().generation, 0);
    rig.expect_paused_until_resumed();
    held.release();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn the_pause_outlives_a_reconfigure() {
    let rig = rig();
    rig.owner.drain_queries().unwrap();
    rig.owner.reconfigure(TransportConfig::default()).unwrap();

    assert_eq!(rig.owner.health().generation, 1);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn the_pause_outlives_a_foreground_reopen() {
    let rig = rig();
    rig.owner.drain_queries().unwrap();
    rig.sessions.current().session.close().wait().unwrap();
    rig.owner.put("query/reopen", b"reopens").unwrap();

    assert_eq!(rig.owner.health().generation, 1);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn the_pause_outlives_a_background_recovery() {
    let rig = rig();
    rig.owner.drain_queries().unwrap();
    rig.sessions.failures.store(2, Ordering::Release);
    rig.owner
        .reconfigure(TransportConfig::default())
        .unwrap_err();
    assert_eq!(rig.owner.health().state, SessionState::Degraded);
    rig.recover.send(()).unwrap();
    rig.rebuilt.recv_timeout(WAIT).unwrap();

    assert_eq!(rig.owner.health().generation, 1);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_degraded_transport_drains_at_once_and_a_resume_there_counts() {
    let rig = rig();
    rig.sessions.failures.store(2, Ordering::Release);
    rig.owner
        .reconfigure(TransportConfig::default())
        .unwrap_err();
    assert_eq!(rig.owner.health().state, SessionState::Degraded);

    rig.owner.drain_queries().unwrap();
    rig.owner.resume_queries();
    rig.recover.send(()).unwrap();
    rig.rebuilt.recv_timeout(WAIT).unwrap();
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_drain_while_degraded_holds_the_session_recovered_later() {
    let rig = rig();
    rig.sessions.failures.store(2, Ordering::Release);
    rig.owner
        .reconfigure(TransportConfig::default())
        .unwrap_err();
    assert_eq!(rig.owner.health().state, SessionState::Degraded);

    rig.owner.drain_queries().unwrap();
    rig.recover.send(()).unwrap();
    rig.rebuilt.recv_timeout(WAIT).unwrap();
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_replaced_session_is_dropped_once_its_handler_has_returned() {
    let rig = rig();
    rig.owner.set_rebuild_close_budget_for_test(SHORT_REBUILD);
    let first = rig.sessions.current();
    let held = hold_workers(&first, 1);
    first.session.close().wait().unwrap();
    let replaced = Arc::downgrade(&first);
    drop(first);
    rig.sessions.opened.lock().unwrap().clear();
    let error = rig.owner.put("query/reopen", b"reopens").unwrap_err();
    expect_handler_named(&error, "held");
    assert_eq!(rig.owner.health().generation, 0);

    expect_drain_error(rig.owner.drain_queries());
    drop(held);
    rig.owner.drain_queries().unwrap();
    rig.recover.send(()).unwrap();
    rig.rebuilt.recv_timeout(WAIT).unwrap();
    assert!(replaced.upgrade().is_none());
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn drain_also_waits_for_a_handler_that_holds_up_a_reopen() {
    let rig = rig();
    rig.owner.set_rebuild_close_budget_for_test(SHORT_REBUILD);
    let first = rig.sessions.current();
    let held = hold_workers(&first, 1);
    first.session.close().wait().unwrap();
    rig.owner.put("query/reopen", b"reopens").unwrap_err();
    assert_eq!(rig.owner.health().state, SessionState::Degraded);

    expect_drain_error(rig.owner.drain_queries());
    drop(held);
    rig.owner.drain_queries().unwrap();
    rig.recover.send(()).unwrap();
    rig.rebuilt.recv_timeout(WAIT).unwrap();
    assert_eq!(rig.owner.health().generation, 1);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn resume_during_a_native_reconfigure_does_not_cut_its_drain() {
    let rig = rig();
    let native = rig.sessions.current();
    let held = hold_workers(&native, 1);
    let rebuilding = rig.owner.clone();
    let worker = thread::spawn(move || rebuilding.reconfigure(TransportConfig::default()));
    wait_for_query_pause(&native);

    rig.owner.resume_queries();
    expect_drop(rig.ask());
    held.release();
    worker.join().unwrap().unwrap();
    assert_eq!(rig.owner.health().generation, 1);
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn resume_is_harmless_when_nothing_is_paused_and_after_close() {
    let rig = rig();
    rig.owner.resume_queries();
    rig.owner.resume_queries();
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();

    rig.owner.resume_queries();
    let began = Instant::now();
    expect_drain_error(rig.owner.drain_queries());
    assert!(began.elapsed() < CUT_SHORT);
    rig.owner.resume_queries();
    assert_eq!(rig.owner.health().state, SessionState::Closed);
}

#[test]
fn close_ends_a_running_drain_while_the_handler_is_still_running() {
    let rig = rig();
    let native = rig.sessions.current();
    let held = hold_workers(&native, 1);
    let began = Instant::now();
    let outcome = rig.drain_in_background();
    wait_for_query_pause(&native);
    assert_eq!(outcome.try_recv(), Err(TryRecvError::Empty));

    let closing = rig.owner.clone();
    let worker = thread::spawn(move || closing.close(Some(WAIT)));
    expect_drain_error(outcome.recv_timeout(WAIT).unwrap());
    assert!(began.elapsed() < CUT_SHORT);

    drop(held);
    worker.join().unwrap().unwrap();
    assert_eq!(rig.owner.health().state, SessionState::Closed);
}

#[test]
fn resume_during_a_recovery_leaves_the_replaced_session_paused() {
    let rig = rig();
    let first = rig.sessions.current();
    let held = hold_workers(&first, 1);
    let (closing, release) = rig.sessions.hold_next_close();
    let recovering = rig.owner.clone();
    let worker = thread::spawn(move || recovering.recover());
    closing.recv_timeout(WAIT).unwrap();
    assert!(!first.session.is_closed());

    expect_drop(submit(&first.session, "ready"));
    expect_drain_error(rig.owner.drain_queries());
    rig.owner.resume_queries();
    expect_drop(submit(&first.session, "ready"));

    held.release();
    release.send(()).unwrap();
    worker.join().unwrap().unwrap();
    assert_eq!(rig.owner.health().generation, 1);
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn resume_during_a_reopen_leaves_the_replaced_session_paused() {
    let rig = rig();
    let first = rig.sessions.current();
    let held = hold_workers(&first, 1);
    first.session.close().wait().unwrap();
    let (closing, release) = rig.sessions.hold_next_close();
    let publishing = rig.owner.clone();
    let worker = thread::spawn(move || publishing.put("query/reopen", b"reopens"));
    closing.recv_timeout(WAIT).unwrap();

    expect_drain_error(rig.owner.drain_queries());
    rig.owner.resume_queries();
    assert!(matches!(
        first.query_admission.reserve(),
        Err(TransportError::Overloaded)
    ));

    drop(held);
    release.send(()).unwrap();
    worker.join().unwrap().unwrap();
    assert_eq!(rig.owner.health().generation, 1);
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn resume_after_the_drain_of_a_reconfigure_leaves_the_replaced_session_paused() {
    let rig = rig();
    let first = rig.sessions.current();
    let (closing, release) = rig.sessions.hold_next_close();
    let rebuilding = rig.owner.clone();
    let worker = thread::spawn(move || rebuilding.reconfigure(TransportConfig::default()));
    closing.recv_timeout(WAIT).unwrap();

    rig.owner.drain_queries().unwrap();
    rig.owner.resume_queries();
    expect_drop(submit(&first.session, "ready"));

    release.send(()).unwrap();
    worker.join().unwrap().unwrap();
    assert_eq!(rig.owner.health().generation, 1);
    expect_reply(rig.ask());
    rig.owner.close(Some(WAIT)).unwrap();
}

#[test]
fn a_rollback_lifts_only_the_pause_of_the_reconfigure() {
    let rig = rig();
    rig.sessions.failures.store(1, Ordering::Release);
    rig.owner
        .reconfigure(TransportConfig::default())
        .unwrap_err();
    assert_eq!(rig.owner.health().generation, 1);
    expect_reply(rig.ask());

    rig.owner.drain_queries().unwrap();
    rig.sessions.failures.store(1, Ordering::Release);
    rig.owner
        .reconfigure(TransportConfig::default())
        .unwrap_err();
    assert_eq!(rig.owner.health().generation, 2);
    rig.expect_paused_until_resumed();
    rig.owner.close(Some(WAIT)).unwrap();
}

type Calls = Arc<Mutex<Vec<&'static str>>>;

struct RecordedSession(Calls);

impl RecordedSession {
    fn record(&self, call: &'static str) {
        self.0.lock().unwrap().push(call);
    }
}

impl Session for RecordedSession {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }

    fn declare(&self, _: &str, _: u64) -> TransportResult<()> {
        self.record("declare");
        Ok(())
    }

    fn pause_query_admission(&self) {
        self.record("pause");
    }

    fn resume_query_admission(&self) {
        self.record("resume");
    }
}

#[derive(Default)]
struct RecordedSessions(Mutex<Vec<Calls>>);

impl SessionFactory for RecordedSessions {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let calls = Calls::default();
        self.0.lock().unwrap().push(calls.clone());
        Ok(Arc::new(RecordedSession(calls)))
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

#[test]
fn a_new_session_accepts_queries_only_after_its_declarations_are_replayed() {
    let sessions = Arc::new(RecordedSessions::default());
    let owner = SessionOwner::with_factory(TransportConfig::default(), sessions.clone()).unwrap();
    owner.declare("replayed", 0).unwrap();
    owner.reconfigure(TransportConfig::default()).unwrap();
    owner.drain_queries().unwrap();
    owner.reconfigure(TransportConfig::default()).unwrap();

    let opened = sessions.0.lock().unwrap();
    assert_eq!(
        opened[1].lock().unwrap()[..3],
        ["pause", "declare", "resume"]
    );
    assert_eq!(*opened[2].lock().unwrap(), ["pause", "declare"]);
}
