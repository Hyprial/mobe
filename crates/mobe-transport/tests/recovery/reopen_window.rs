use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Barrier, Mutex};
use std::thread;
use std::time::Duration;

use mobe_transport::recovery::{RecoveryClock, SessionOwner};
use mobe_transport::{
    SampleKind, Session, SessionFactory, SessionState, TransportConfig, TransportError,
    TransportResult, TransportSample,
};

const KEY: &str = "mobe/v1/test";
const WAIT: Duration = Duration::from_secs(5);
const PENDING: Duration = Duration::from_millis(50);

#[derive(Clone, Copy, Debug)]
enum Operation {
    Put,
    Get,
    Query,
    Liveliness,
}

impl Operation {
    const ALL: [Self; 4] = [Self::Put, Self::Get, Self::Query, Self::Liveliness];

    fn call(self, owner: &SessionOwner, timeout: Duration) -> TransportResult<()> {
        let samples = match self {
            Self::Put => return owner.put(KEY, b"data"),
            Self::Get => owner.get(KEY, timeout, None, false),
            Self::Query => owner.query(KEY, b"request", timeout, None, false),
            Self::Liveliness => owner.get_liveliness(KEY, timeout),
        }?;
        assert_eq!(samples.len(), 1);
        assert_eq!(samples[0].generation, 2);
        Ok(())
    }
}

struct ScriptedSession {
    dead: bool,
    simultaneous: Option<Arc<Barrier>>,
    calls: Arc<AtomicUsize>,
}

impl ScriptedSession {
    fn call(&self) -> TransportResult<()> {
        self.calls.fetch_add(1, Ordering::Relaxed);
        if let Some(gate) = &self.simultaneous {
            gate.wait();
        }
        if self.dead {
            return Err(native("session closed"));
        }
        Ok(())
    }

    fn receive(&self) -> TransportResult<Vec<TransportSample>> {
        self.call()?;
        Ok(vec![TransportSample {
            key: KEY.to_owned(),
            payload: b"reply".to_vec(),
            kind: SampleKind::Put,
            generation: 0,
        }])
    }
}

impl Session for ScriptedSession {
    fn close(&self, _: Option<Duration>) -> TransportResult<()> {
        Ok(())
    }

    fn is_closed(&self) -> bool {
        self.dead
    }

    fn declare(&self, _: &str, _: u64) -> TransportResult<()> {
        if self.dead {
            return Err(native("session closed"));
        }
        Ok(())
    }

    fn put(&self, _: &str, _: &[u8]) -> TransportResult<()> {
        self.call()
    }

    fn get(
        &self,
        _: &str,
        _: Duration,
        _: bool,
        _: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        self.receive()
    }

    fn query(
        &self,
        _: &str,
        _: &[u8],
        _: Duration,
        _: bool,
        _: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        self.receive()
    }

    fn get_liveliness(&self, _: &str, _: Duration) -> TransportResult<Vec<TransportSample>> {
        self.receive()
    }
}

struct PauseOpen {
    index: usize,
    entered: Sender<()>,
    outcome: Mutex<Receiver<TransportResult<()>>>,
}

#[derive(Default)]
struct Factory {
    opens: AtomicUsize,
    calls: Arc<AtomicUsize>,
    pause: Option<PauseOpen>,
    closed: Option<Sender<()>>,
    simultaneous: Option<Arc<Barrier>>,
    fail_redial: bool,
    dead_replacements: bool,
}

impl Factory {
    fn paused(index: usize) -> (Self, Receiver<()>, Sender<TransportResult<()>>) {
        let (entered, opening) = mpsc::channel();
        let (release, outcome) = mpsc::channel();
        (
            Self {
                pause: Some(PauseOpen {
                    index,
                    entered,
                    outcome: Mutex::new(outcome),
                }),
                ..Self::default()
            },
            opening,
            release,
        )
    }

    fn owner(self: &Arc<Self>) -> SessionOwner {
        SessionOwner::with_factory(TransportConfig::default(), self.clone()).unwrap()
    }
}

impl SessionFactory for Factory {
    fn open(&self, _: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        let index = self.opens.fetch_add(1, Ordering::Relaxed);
        if let Some(pause) = &self.pause {
            if pause.index == index {
                pause.entered.send(()).unwrap();
                pause
                    .outcome
                    .lock()
                    .unwrap()
                    .recv_timeout(4 * WAIT)
                    .unwrap()?;
            }
        }
        if self.fail_redial && (1..=2).contains(&index) {
            return Err(native("redial failed"));
        }
        Ok(Arc::new(ScriptedSession {
            dead: index == 0 || self.dead_replacements,
            simultaneous: (index == 0).then(|| self.simultaneous.clone()).flatten(),
            calls: self.calls.clone(),
        }))
    }

    fn close(&self, session: Arc<dyn Session>, timeout: Option<Duration>) -> TransportResult<()> {
        session.close(timeout)?;
        if let Some(closed) = &self.closed {
            closed.send(()).unwrap();
        }
        Ok(())
    }
}

fn start(
    run: impl FnOnce() -> TransportResult<()> + Send + 'static,
) -> Receiver<TransportResult<()>> {
    let (entered, ready) = mpsc::channel();
    let (send, result) = mpsc::channel();
    thread::spawn(move || {
        entered.send(()).unwrap();
        let _ = send.send(run());
    });
    ready.recv_timeout(WAIT).unwrap();
    result
}

fn operation(owner: &SessionOwner, kind: Operation) -> Receiver<TransportResult<()>> {
    let owner = owner.clone();
    start(move || kind.call(&owner, WAIT))
}

fn native(message: &str) -> TransportError {
    TransportError::Native(message.to_owned())
}

fn operations_wait_for_reopen(outcome: TransportResult<()>) {
    let (factory, opening, release) = Factory::paused(1);
    let factory = Arc::new(factory);
    let owner = factory.owner();
    let original = operation(&owner, Operation::Put);
    opening.recv_timeout(WAIT).unwrap();
    let late = Operation::ALL.map(|kind| operation(&owner, kind));
    let pending = late.each_ref().map(|call| call.recv_timeout(PENDING));
    release.send(outcome.clone()).unwrap();
    assert_eq!(pending, [const { Err(RecvTimeoutError::Timeout) }; 4]);
    for call in late.into_iter().chain([original]) {
        assert_eq!(call.recv_timeout(WAIT).unwrap(), outcome);
    }
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn declaration_and_put_wait_for_the_same_reopen() {
    let (factory, opening, release) = Factory::paused(1);
    let factory = Arc::new(factory);
    let owner = factory.owner();
    let declaring = owner.clone();
    let declaration = start(move || declaring.declare(KEY, 0));
    opening.recv_timeout(WAIT).unwrap();
    let put = operation(&owner, Operation::Put);
    let pending = put.recv_timeout(PENDING);
    release.send(Ok(())).unwrap();

    assert_eq!(pending, Err(RecvTimeoutError::Timeout));
    assert_eq!(declaration.recv_timeout(WAIT).unwrap(), Ok(()));
    assert_eq!(put.recv_timeout(WAIT).unwrap(), Ok(()));
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
}

#[test]
fn declaration_does_not_reopen_a_second_time_if_retry_meets_a_closed_session() {
    let factory = Arc::new(Factory {
        dead_replacements: true,
        ..Factory::default()
    });
    let owner = factory.owner();
    assert_eq!(owner.declare(KEY, 0), Err(native("session closed")));
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
}

#[test]
fn health_reports_a_dead_native_session_as_closed_and_allows_reopen() {
    let owner = Arc::new(Factory::default()).owner();
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(owner.health().rebuilding_since_ms, None);
    owner.put(KEY, b"data").unwrap();
    assert_eq!(owner.health().state, SessionState::Open);
}

#[test]
fn foreground_reopen_reports_rebuilding_until_the_replacement_is_installed() {
    let (factory, opening, release) = Factory::paused(1);
    let owner = Arc::new(factory).owner();
    assert_eq!(owner.health().rebuilding_since_ms, None);
    let put = operation(&owner, Operation::Put);
    opening.recv_timeout(WAIT).unwrap();
    let rebuilding = owner.health();
    release.send(Ok(())).unwrap();
    assert_eq!(put.recv_timeout(WAIT).unwrap(), Ok(()));

    assert_eq!(rebuilding.state, SessionState::Rebuilding);
    assert!(rebuilding.rebuilding_since_ms.unwrap() > 0);
    assert_eq!(owner.health().state, SessionState::Open);
    assert_eq!(owner.health().rebuilding_since_ms, None);
}

#[test]
fn reconfigure_records_a_fresh_timestamp_on_every_rebuild() {
    let owner = Arc::new(Factory::default()).owner();
    let (entered, rebuilding) = mpsc::channel();
    let (release, pause) = mpsc::channel();
    let pause = Mutex::new(pause);
    let _hook = owner.on_rebuild(Arc::new(move || {
        entered.send(()).unwrap();
        pause.lock().unwrap().recv_timeout(WAIT).unwrap();
    }));
    let snapshots = [0, 1].map(|_| {
        let reconfiguring = owner.clone();
        let result = start(move || reconfiguring.reconfigure(TransportConfig::default()));
        rebuilding.recv_timeout(WAIT).unwrap();
        let current = owner.health();
        release.send(()).unwrap();
        assert_eq!(result.recv_timeout(WAIT).unwrap(), Ok(()));
        assert_eq!(current.state, SessionState::Rebuilding);
        assert_eq!(owner.health().rebuilding_since_ms, None);
        thread::sleep(Duration::from_millis(10));
        current.rebuilding_since_ms
    });
    assert!(snapshots[0].unwrap() < snapshots[1].unwrap());
}

#[test]
fn operations_arriving_in_open_wait_for_the_replacement() {
    operations_wait_for_reopen(Ok(()));
}

#[test]
fn operations_arriving_in_open_receive_that_attempts_error() {
    operations_wait_for_reopen(Err(native("open failed")));
}

#[test]
fn close_wakes_data_while_open_is_still_blocked() {
    let (mut factory, opening, release) = Factory::paused(1);
    let (closed, closes) = mpsc::channel();
    factory.closed = Some(closed);
    let owner = Arc::new(factory).owner();
    let original = operation(&owner, Operation::Put);
    opening.recv_timeout(WAIT).unwrap();
    closes.recv_timeout(WAIT).unwrap();
    let waiting = operation(&owner, Operation::Query);
    let pending = waiting.recv_timeout(PENDING);
    owner.close(Some(WAIT)).unwrap();
    let result = waiting.recv_timeout(WAIT);
    let initiating = original.recv_timeout(WAIT);
    release.send(Ok(())).unwrap();
    assert_eq!(pending, Err(RecvTimeoutError::Timeout));
    assert_eq!(result, Ok(Err(TransportError::Closed)));
    assert_eq!(initiating, Ok(Err(TransportError::Closed)));
    closes.recv_timeout(WAIT).unwrap();
    assert_eq!(owner.health().generation, 0);
    assert!(!owner.has_session());
}

#[test]
fn query_deadline_bounds_a_wait_for_another_reopen() {
    let (factory, opening, release) = Factory::paused(1);
    let factory = Arc::new(factory);
    let owner = factory.owner();
    let original = operation(&owner, Operation::Put);
    opening.recv_timeout(WAIT).unwrap();
    let client = owner.clone();
    let query = start(move || Operation::Query.call(&client, PENDING));
    let result = query.recv_timeout(WAIT);
    release.send(Ok(())).unwrap();
    assert_eq!(result, Ok(Err(TransportError::Timeout)));
    original.recv_timeout(WAIT).unwrap().unwrap();
    assert_eq!(factory.calls.load(Ordering::Relaxed), 2);
}

#[test]
fn query_deadline_bounds_its_own_reopen() {
    let (factory, opening, release) = Factory::paused(1);
    let factory = Arc::new(factory);
    let owner = factory.owner();
    let client = owner.clone();
    let query = start(move || Operation::Query.call(&client, Duration::from_millis(250)));
    opening.recv_timeout(WAIT).unwrap();
    let result = query.recv_timeout(WAIT);
    release.send(Ok(())).unwrap();
    assert_eq!(result, Ok(Err(TransportError::Timeout)));
    Operation::Put.call(&owner, WAIT).unwrap();
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
    assert_eq!(factory.calls.load(Ordering::Relaxed), 2);
}

#[test]
fn query_reopens_a_dead_session_once_and_retries_on_the_new_generation() {
    let factory = Arc::new(Factory::default());
    let owner = factory.owner();
    Operation::Query.call(&owner, WAIT).unwrap();
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
    assert_eq!(factory.calls.load(Ordering::Relaxed), 2);
}

#[test]
fn a_reopen_started_by_a_query_runs_both_rebuild_hooks_once() {
    let factory = Arc::new(Factory::default());
    let owner = factory.owner();
    let (events, seen) = mpsc::channel();
    let before = events.clone();
    let _before = owner.on_rebuild(Arc::new(move || before.send("before").unwrap()));
    let _after = owner.on_rebuild_complete(Arc::new(move || events.send("after").unwrap()));
    Operation::Query.call(&owner, WAIT).unwrap();
    assert_eq!(seen.recv_timeout(WAIT), Ok("before"));
    assert_eq!(seen.recv_timeout(WAIT), Ok("after"));
    assert_eq!(seen.recv_timeout(PENDING), Err(RecvTimeoutError::Timeout));
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
}

#[test]
fn close_during_a_reopen_started_by_a_query_discards_the_new_session() {
    let (closed, closes) = mpsc::channel();
    let factory = Arc::new(Factory {
        closed: Some(closed),
        ..Factory::default()
    });
    let owner = factory.owner();
    let (entered, in_hook) = mpsc::channel();
    let (release, released) = mpsc::channel::<()>();
    let released = Mutex::new(released);
    let _before = owner.on_rebuild(Arc::new(move || {
        entered.send(()).unwrap();
        released.lock().unwrap().recv_timeout(WAIT).unwrap();
    }));
    let (completed, completions) = mpsc::channel();
    let _after = owner.on_rebuild_complete(Arc::new(move || completed.send(()).unwrap()));
    let query = operation(&owner, Operation::Query);
    in_hook.recv_timeout(WAIT).unwrap();
    owner.close(Some(WAIT)).unwrap();
    release.send(()).unwrap();
    assert_eq!(query.recv_timeout(WAIT), Ok(Err(TransportError::Closed)));
    assert_eq!(closes.recv_timeout(WAIT), Ok(()));
    assert_eq!(closes.recv_timeout(WAIT), Ok(()));
    assert!(!owner.has_session());
    assert_eq!(owner.health().generation, 0);
    assert_eq!(
        completions.recv_timeout(PENDING),
        Err(RecvTimeoutError::Timeout)
    );
}

#[test]
fn eight_mixed_operations_that_hit_the_dead_session_share_one_open() {
    let factory = Arc::new(Factory {
        simultaneous: Some(Arc::new(Barrier::new(8))),
        ..Factory::default()
    });
    let owner = factory.owner();
    let operations = Operation::ALL
        .into_iter()
        .cycle()
        .take(8)
        .map(|kind| operation(&owner, kind))
        .collect::<Vec<_>>();
    let results = operations
        .iter()
        .map(|call| call.recv_timeout(WAIT))
        .collect::<Vec<_>>();
    assert_eq!(results, vec![Ok(Ok(())); 8]);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 2);
    assert_eq!(factory.calls.load(Ordering::Relaxed), 16);
}

#[test]
fn data_waits_for_explicit_reconfigure() {
    let (factory, opening, release) = Factory::paused(1);
    let owner = Arc::new(factory).owner();
    let redialing = owner.clone();
    let redial = start(move || redialing.reconfigure(TransportConfig::default()));
    opening.recv_timeout(WAIT).unwrap();
    let waiting = operation(&owner, Operation::Query);
    let pending = waiting.recv_timeout(PENDING);
    release.send(Ok(())).unwrap();
    assert_eq!(pending, Err(RecvTimeoutError::Timeout));
    assert_eq!(waiting.recv_timeout(WAIT), Ok(Ok(())));
    assert_eq!(redial.recv_timeout(WAIT), Ok(Ok(())));
}

fn controls(owner: &SessionOwner) -> [Receiver<TransportResult<()>>; 2] {
    let declaring = owner.clone();
    let redialing = owner.clone();
    [
        start(move || declaring.declare(KEY, 47)),
        start(move || redialing.reconfigure(TransportConfig::default())),
    ]
}

fn controls_after_query_timeout(outcome: TransportResult<()>) {
    let (factory, opening, release) = Factory::paused(1);
    let factory = Arc::new(factory);
    let owner = factory.owner();
    let querying = owner.clone();
    let query = start(move || Operation::Query.call(&querying, Duration::from_millis(250)));
    opening.recv_timeout(WAIT).unwrap();
    assert_eq!(query.recv_timeout(WAIT), Ok(Err(TransportError::Timeout)));

    let waiting = controls(&owner);
    let pending = waiting.each_ref().map(|call| call.recv_timeout(PENDING));
    let closing = outcome == Err(TransportError::Closed);
    let results = if closing {
        owner.close(Some(WAIT)).unwrap();
        let results = waiting.map(|call| call.recv_timeout(WAIT));
        release.send(Ok(())).unwrap();
        results
    } else {
        release.send(outcome.clone()).unwrap();
        waiting.map(|call| call.recv_timeout(WAIT))
    };
    assert_eq!(pending, [const { Err(RecvTimeoutError::Timeout) }; 2]);
    assert_eq!(results, [Ok(outcome.clone()), Ok(outcome.clone())]);
    if outcome.is_ok() {
        assert_eq!(factory.opens.load(Ordering::Relaxed), 3);
        assert_eq!(owner.health().generation, 2);
    }
    owner.close(Some(WAIT)).unwrap();
}

#[test]
fn controls_wait_after_the_query_that_started_the_reopen_times_out() {
    controls_after_query_timeout(Ok(()));
}

#[test]
fn waiting_controls_receive_the_reopen_error() {
    controls_after_query_timeout(Err(native("open failed")));
}

#[test]
fn close_wakes_waiting_controls_before_the_reopen_finishes() {
    controls_after_query_timeout(Err(TransportError::Closed));
}

struct ImmediateClock;

impl RecoveryClock for ImmediateClock {
    fn wait(&self, _: Duration, _: &std::sync::atomic::AtomicBool) -> bool {
        true
    }
}

#[test]
fn reconfigure_waits_while_data_stays_unavailable_during_background_open() {
    let (mut factory, opening, release) = Factory::paused(3);
    factory.fail_redial = true;
    let factory = Arc::new(factory);
    let owner = SessionOwner::with_factory_and_clock(
        TransportConfig::default(),
        factory.clone(),
        Arc::new(ImmediateClock),
    )
    .unwrap();
    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(native(
            "session rebuild failed (requested open: native transport error: redial failed; fallback open: native transport error: redial failed)"
        ))
    );
    opening.recv_timeout(WAIT).unwrap();
    let rebuilding = owner.health();
    let querying = operation(&owner, Operation::Query);
    let declaring = owner.clone();
    let declaration = start(move || declaring.declare(KEY, 47));
    let redialing = owner.clone();
    let redial = start(move || redialing.reconfigure(TransportConfig::default()));

    assert_eq!(
        querying.recv_timeout(WAIT).unwrap(),
        Err(native("transport unavailable"))
    );
    assert_eq!(
        declaration.recv_timeout(WAIT).unwrap(),
        Err(native("transport unavailable"))
    );
    assert_eq!(redial.recv_timeout(PENDING), Err(RecvTimeoutError::Timeout));
    release.send(Ok(())).unwrap();

    assert_eq!(redial.recv_timeout(WAIT).unwrap(), Ok(()));
    assert_eq!(rebuilding.state, SessionState::Rebuilding);
    assert!(rebuilding.rebuilding_since_ms.unwrap() > 0);
    assert_eq!(factory.opens.load(Ordering::Relaxed), 5);
    assert_eq!(owner.health().generation, 2);
    owner.close(Some(WAIT)).unwrap();
    assert_eq!(owner.health().rebuilding_since_ms, None);
}

#[test]
fn close_after_the_query_gave_up_succeeds_while_the_reopen_worker_is_in_open() {
    let (factory, opening, release) = Factory::paused(1);
    let owner = Arc::new(factory).owner();
    let querying = owner.clone();
    let query = start(move || Operation::Query.call(&querying, Duration::from_millis(250)));
    opening.recv_timeout(WAIT).unwrap();
    assert_eq!(query.recv_timeout(WAIT), Ok(Err(TransportError::Timeout)));
    owner
        .close(Some(WAIT))
        .expect("the authority's close must not wait for the detached worker's open");
    release.send(Ok(())).unwrap();
    owner.close(Some(WAIT)).unwrap();
    assert!(!owner.has_session());
    assert_eq!(owner.health().generation, 0);
}
