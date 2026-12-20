use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Barrier, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::{
    HealthSnapshot, Session, SessionFactory, SessionOperation, Transport, TransportConfig,
    TransportError, TransportEvent, TransportState,
};

#[derive(Clone, Debug)]
enum OpenOutcome {
    Success,
    Failure(&'static str),
}

#[derive(Clone, Debug)]
enum CloseOutcome {
    Success,
    Failure(&'static str),
    Block(Duration),
}

#[derive(Clone, Debug)]
enum OperationOutcome {
    Success,
    Closed,
    Failure(&'static str),
}

struct ScriptedSession {
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    operation_outcomes: Arc<Mutex<VecDeque<OperationOutcome>>>,
    replay_outcome: Arc<Mutex<Option<TransportError>>>,
    puts: Arc<AtomicUsize>,
}

impl Session for ScriptedSession {
    fn close(&mut self, deadline: Option<Duration>) -> Result<(), TransportError> {
        match self
            .close_outcomes
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(CloseOutcome::Success)
        {
            CloseOutcome::Success => Ok(()),
            CloseOutcome::Failure(message) => Err(TransportError::Native(message.to_owned())),
            CloseOutcome::Block(duration) => {
                if deadline.is_some_and(|remaining| remaining < duration) {
                    return Err(TransportError::Timeout);
                }
                thread::sleep(duration);
                Ok(())
            }
        }
    }

    fn put(&mut self, _key: &str, _payload: &[u8]) -> Result<(), TransportError> {
        self.puts.fetch_add(1, Ordering::Relaxed);
        match self
            .operation_outcomes
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(OperationOutcome::Success)
        {
            OperationOutcome::Success => Ok(()),
            OperationOutcome::Closed => Err(TransportError::Native("session closed".to_owned())),
            OperationOutcome::Failure(message) => Err(TransportError::Native(message.to_owned())),
        }
    }

    fn replay(&mut self) -> Result<(), TransportError> {
        self.replay_outcome
            .lock()
            .unwrap()
            .take()
            .map_or(Ok(()), Err)
    }
}

struct ScriptedFactory {
    opens: Arc<Mutex<VecDeque<OpenOutcome>>>,
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    operation_outcomes: Arc<Mutex<VecDeque<OperationOutcome>>>,
    replay_outcome: Arc<Mutex<Option<TransportError>>>,
    open_count: Arc<AtomicUsize>,
    puts: Arc<AtomicUsize>,
}

impl ScriptedFactory {
    fn new(opens: impl IntoIterator<Item = OpenOutcome>) -> Self {
        Self {
            opens: Arc::new(Mutex::new(opens.into_iter().collect())),
            close_outcomes: Arc::new(Mutex::new(VecDeque::new())),
            operation_outcomes: Arc::new(Mutex::new(VecDeque::new())),
            replay_outcome: Arc::new(Mutex::new(None)),
            open_count: Arc::new(AtomicUsize::new(0)),
            puts: Arc::new(AtomicUsize::new(0)),
        }
    }

    fn session(&self) -> ScriptedSession {
        ScriptedSession {
            close_outcomes: Arc::clone(&self.close_outcomes),
            operation_outcomes: Arc::clone(&self.operation_outcomes),
            replay_outcome: Arc::clone(&self.replay_outcome),
            puts: Arc::clone(&self.puts),
        }
    }
}

impl SessionFactory for ScriptedFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Box<dyn Session>, TransportError> {
        self.open_count.fetch_add(1, Ordering::Relaxed);
        match self
            .opens
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(OpenOutcome::Success)
        {
            OpenOutcome::Success => Ok(Box::new(self.session())),
            OpenOutcome::Failure(message) => Err(TransportError::Native(message.to_owned())),
        }
    }

    fn close(
        &self,
        mut session: Box<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }
}

fn transport(factory: &ScriptedFactory) -> Transport {
    Transport::with_factory(
        TransportConfig::default(),
        Arc::new(factory.clone_for_transport()),
    )
    .unwrap()
}

impl ScriptedFactory {
    fn clone_for_transport(&self) -> Self {
        Self {
            opens: Arc::clone(&self.opens),
            close_outcomes: Arc::clone(&self.close_outcomes),
            operation_outcomes: Arc::clone(&self.operation_outcomes),
            replay_outcome: Arc::clone(&self.replay_outcome),
            open_count: Arc::clone(&self.open_count),
            puts: Arc::clone(&self.puts),
        }
    }
}

#[test]
fn close_drains_accepted_query_before_closing_native_session() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    let transport = transport(&factory);
    let query = transport.accept_query();
    let release = query.release_handle();

    let close_transport = transport.clone();
    let close_thread =
        thread::spawn(move || close_transport.close(Some(Duration::from_millis(50))));
    thread::sleep(Duration::from_millis(10));
    assert_eq!(close_thread.join().unwrap(), Err(TransportError::Timeout));
    assert_eq!(transport.health().state, TransportState::Closing);

    release();
    transport.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(transport.health().state, TransportState::Closed);
    assert_eq!(transport.count_event(TransportEvent::SessionClosed), 1);
}

#[test]
fn native_close_failure_is_retryable_and_does_not_emit_closed_twice() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    factory.close_outcomes.lock().unwrap().extend([
        CloseOutcome::Failure("native close failed"),
        CloseOutcome::Success,
    ]);
    let transport = transport(&factory);

    assert_eq!(
        transport.close(Some(Duration::from_secs(1))),
        Err(TransportError::Native("native close failed".to_owned()))
    );
    assert_eq!(transport.health().state, TransportState::Closing);
    transport.close(Some(Duration::from_secs(1))).unwrap();
    transport.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(transport.health().state, TransportState::Closed);
    assert_eq!(transport.count_event(TransportEvent::SessionClosed), 1);
}

#[test]
fn failed_new_config_falls_back_to_the_old_config_and_reports_the_candidate_error() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Success,
    ]);
    let transport = transport(&factory);
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9001".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        transport.reconfigure(new_config),
        Err(TransportError::Native("new failed".to_owned()))
    );
    assert_eq!(transport.health().state, TransportState::Open);
    assert_eq!(transport.config().connect, Vec::<String>::new());
    assert_eq!(transport.count_event(TransportEvent::SessionRebuilt), 1);
}

#[test]
fn failed_candidate_and_fallback_leave_degraded_without_a_session() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
    ]);
    let transport = transport(&factory);
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9002".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        transport.reconfigure(new_config),
        Err(TransportError::Native("new failed".to_owned()))
    );
    assert_eq!(transport.health().state, TransportState::Degraded);
    assert!(!transport.has_session());
}

#[test]
fn replay_failure_keeps_session_usable_and_emits_replay_failed() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    *factory.replay_outcome.lock().unwrap() =
        Some(TransportError::Native("replay failed".to_owned()));
    let transport = transport(&factory);
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9003".to_owned()],
        ..TransportConfig::default()
    };

    transport.reconfigure(new_config).unwrap();
    assert_eq!(transport.health().state, TransportState::Open);
    assert!(transport.has_session());
    assert_eq!(
        transport.count_event(TransportEvent::SessionReplayFailed),
        1
    );
    transport.put("mobe/v1/test", b"payload").unwrap();
}

#[test]
fn repeated_close_is_idempotent() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    let transport = transport(&factory);

    transport.close(Some(Duration::from_secs(1))).unwrap();
    transport.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(transport.count_event(TransportEvent::SessionClosed), 1);
}

#[test]
fn eight_closed_puts_reopen_once() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    factory
        .operation_outcomes
        .lock()
        .unwrap()
        .extend(std::iter::repeat_n(OperationOutcome::Closed, 8));
    let transport = Arc::new(transport(&factory));
    let barrier = Arc::new(Barrier::new(8));
    let handles = (0..8)
        .map(|_| {
            let transport = Arc::clone(&transport);
            let barrier = Arc::clone(&barrier);
            thread::spawn(move || {
                barrier.wait();
                transport.put("mobe/v1/test", b"payload")
            })
        })
        .collect::<Vec<_>>();

    for handle in handles {
        handle.join().unwrap().unwrap();
    }
    assert_eq!(factory.open_count.load(Ordering::Relaxed), 2);
}

#[test]
fn recovery_that_loses_the_close_race_is_not_installed() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let transport = Arc::new(transport(&factory));
    let recovery_started = Arc::new(AtomicBool::new(false));
    let recovery_started_for_hook = Arc::clone(&recovery_started);
    transport.set_before_install_hook(Arc::new(move || {
        recovery_started_for_hook.store(true, Ordering::Release);
    }));

    let recovery_transport = Arc::clone(&transport);
    let recovery = thread::spawn(move || recovery_transport.recover());
    while !recovery_started.load(Ordering::Acquire) {
        thread::yield_now();
    }
    transport.close(Some(Duration::from_secs(1))).unwrap();
    recovery.join().unwrap();

    assert_eq!(transport.health().state, TransportState::Closed);
    assert!(!transport.has_session());
    assert_eq!(transport.count_event(TransportEvent::SessionReopened), 0);
    assert_eq!(
        transport.last_recovery_error().as_deref(),
        Some("recovery-race-close")
    );
}

#[test]
fn close_deadline_is_enforced_at_native_close_and_can_retry() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    factory.close_outcomes.lock().unwrap().extend([
        CloseOutcome::Block(Duration::from_millis(100)),
        CloseOutcome::Success,
    ]);
    let transport = transport(&factory);
    let started = Instant::now();

    assert_eq!(
        transport.close(Some(Duration::from_millis(10))),
        Err(TransportError::Timeout)
    );
    assert!(started.elapsed() < Duration::from_millis(80));
    transport.close(Some(Duration::from_secs(1))).unwrap();
}

fn assert_health_fields(health: HealthSnapshot) {
    assert!(health.generation >= 1);
}

#[test]
fn recovery_generation_is_monotonic() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let transport = transport(&factory);
    let before = transport.health();
    transport.recover().unwrap();
    let after = transport.health();
    assert_health_fields(before);
    assert!(after.generation > before.generation);
}
