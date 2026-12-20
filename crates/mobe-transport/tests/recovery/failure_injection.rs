use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Barrier, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::recovery::SessionOwner;
use mobe_transport::{
    HealthSnapshot, Session, SessionFactory, SessionState, TransportConfig, TransportError,
    TransportEvent,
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

struct ScriptedSession {
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    declare_calls: Arc<AtomicUsize>,
    declare_failure: Arc<Mutex<Option<TransportError>>>,
    first_put_closed: Arc<AtomicBool>,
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
        if !self.first_put_closed.swap(true, Ordering::AcqRel) {
            return Err(TransportError::Native("session closed".to_owned()));
        }
        Ok(())
    }

    fn declare(&mut self, _key: &str, _generation: u64) -> Result<(), TransportError> {
        let call = self.declare_calls.fetch_add(1, Ordering::Relaxed);
        if call == 0 {
            return Ok(());
        }
        self.declare_failure
            .lock()
            .unwrap()
            .clone()
            .map_or(Ok(()), Err)
    }
}

struct ScriptedFactory {
    opens: Arc<Mutex<VecDeque<OpenOutcome>>>,
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    declare_calls: Arc<AtomicUsize>,
    declare_failure: Arc<Mutex<Option<TransportError>>>,
    first_put_closed: Arc<AtomicBool>,
    open_count: Arc<AtomicUsize>,
    puts: Arc<AtomicUsize>,
}

impl ScriptedFactory {
    fn new(opens: impl IntoIterator<Item = OpenOutcome>) -> Self {
        Self {
            opens: Arc::new(Mutex::new(opens.into_iter().collect())),
            close_outcomes: Arc::new(Mutex::new(VecDeque::new())),
            declare_calls: Arc::new(AtomicUsize::new(0)),
            declare_failure: Arc::new(Mutex::new(None)),
            first_put_closed: Arc::new(AtomicBool::new(false)),
            open_count: Arc::new(AtomicUsize::new(0)),
            puts: Arc::new(AtomicUsize::new(0)),
        }
    }

    fn session(&self) -> ScriptedSession {
        ScriptedSession {
            close_outcomes: Arc::clone(&self.close_outcomes),
            declare_calls: Arc::clone(&self.declare_calls),
            declare_failure: Arc::clone(&self.declare_failure),
            first_put_closed: Arc::clone(&self.first_put_closed),
            puts: Arc::clone(&self.puts),
        }
    }

    fn owner(&self) -> SessionOwner {
        SessionOwner::with_factory(TransportConfig::default(), Arc::new(self.clone_for_owner()))
            .unwrap()
    }

    fn clone_for_owner(&self) -> Self {
        Self {
            opens: Arc::clone(&self.opens),
            close_outcomes: Arc::clone(&self.close_outcomes),
            declare_calls: Arc::clone(&self.declare_calls),
            declare_failure: Arc::clone(&self.declare_failure),
            first_put_closed: Arc::clone(&self.first_put_closed),
            open_count: Arc::clone(&self.open_count),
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

#[test]
fn close_drains_accepted_query_before_closing_native_session() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    let owner = factory.owner();
    let query = owner.accept_query();
    let close_owner = owner.clone();
    let close_thread = thread::spawn(move || close_owner.close(Some(Duration::from_millis(50))));
    thread::sleep(Duration::from_millis(10));
    assert_eq!(close_thread.join().unwrap(), Err(TransportError::Timeout));
    assert_eq!(owner.health().state, SessionState::Closing);

    drop(query);
    owner.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(owner.event_count(TransportEvent::SessionClosed), 1);
}

#[test]
fn native_close_failure_is_retryable_and_does_not_emit_closed_twice() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    factory.close_outcomes.lock().unwrap().extend([
        CloseOutcome::Failure("native close failed"),
        CloseOutcome::Success,
    ]);
    let owner = factory.owner();

    assert_eq!(
        owner.close(Some(Duration::from_secs(1))),
        Err(TransportError::Native("native close failed".to_owned()))
    );
    assert_eq!(owner.health().state, SessionState::Closing);
    owner.close(Some(Duration::from_secs(1))).unwrap();
    owner.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(owner.event_count(TransportEvent::SessionClosed), 1);
}

#[test]
fn failed_new_config_falls_back_to_the_old_config_and_reports_the_candidate_error() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Success,
    ]);
    let owner = factory.owner();
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9001".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        owner.reconfigure(new_config),
        Err(TransportError::Native("new failed".to_owned()))
    );
    assert_eq!(owner.health().state, SessionState::Open);
    assert_eq!(owner.config().connect, Vec::<String>::new());
    assert_eq!(owner.event_count(TransportEvent::SessionRebuilt), 1);
}

#[test]
fn failed_candidate_and_fallback_leave_degraded_without_a_session() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
    ]);
    let owner = factory.owner();
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9002".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        owner.reconfigure(new_config),
        Err(TransportError::Native("new failed".to_owned()))
    );
    assert_eq!(owner.health().state, SessionState::Degraded);
    assert!(!owner.has_session());
}

#[test]
fn replay_failure_keeps_session_usable_and_emits_replay_failed() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    *factory.declare_failure.lock().unwrap() =
        Some(TransportError::Native("replay failed".to_owned()));
    let owner = factory.owner();
    owner.declare("mobe/v1/test", 7).unwrap();
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9003".to_owned()],
        ..TransportConfig::default()
    };

    owner.reconfigure(new_config).unwrap();
    assert_eq!(owner.health().state, SessionState::Open);
    assert!(owner.has_session());
    assert_eq!(owner.event_count(TransportEvent::SessionReplayFailed), 1);
    owner.put("mobe/v1/test", b"payload").unwrap();
}

#[test]
fn repeated_close_is_idempotent() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    let owner = factory.owner();

    owner.close(Some(Duration::from_secs(1))).unwrap();
    owner.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(owner.event_count(TransportEvent::SessionClosed), 1);
}

#[test]
fn eight_closed_puts_reopen_once() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let owner = Arc::new(factory.owner());
    let barrier = Arc::new(Barrier::new(8));
    let handles = (0..8)
        .map(|_| {
            let owner = Arc::clone(&owner);
            let barrier = Arc::clone(&barrier);
            thread::spawn(move || {
                barrier.wait();
                owner.put("mobe/v1/test", b"payload")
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
    let owner = Arc::new(factory.owner());
    let entered = Arc::new(Barrier::new(2));
    let release = Arc::new(Barrier::new(2));
    let entered_for_hook = Arc::clone(&entered);
    let release_for_hook = Arc::clone(&release);
    owner.set_before_install_hook(Arc::new(move || {
        entered_for_hook.wait();
        release_for_hook.wait();
    }));

    let recovery_owner = Arc::clone(&owner);
    let recovery = thread::spawn(move || recovery_owner.recover());
    entered.wait();
    owner.close(Some(Duration::from_secs(1))).unwrap();
    release.wait();
    let _ = recovery.join().unwrap();

    assert_eq!(owner.health().state, SessionState::Closed);
    assert!(!owner.has_session());
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 0);
    assert_eq!(
        owner.last_recovery_error().as_deref(),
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
    let owner = factory.owner();
    let started = Instant::now();

    assert_eq!(
        owner.close(Some(Duration::from_millis(10))),
        Err(TransportError::Timeout)
    );
    assert!(started.elapsed() < Duration::from_millis(80));
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

fn assert_health_fields(health: &HealthSnapshot) {
    assert!(health.generation >= 1);
}

#[test]
fn recovery_generation_is_monotonic() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let owner = factory.owner();
    let before = owner.health();
    owner.recover().unwrap();
    let after = owner.health();
    assert_health_fields(&before);
    assert!(after.generation > before.generation);
}
