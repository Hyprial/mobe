use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc, Barrier, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use mobe_transport::recovery::{RecoveryClock, SessionOwner};
use mobe_transport::{
    Session, SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent,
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
    RetiredWithError(&'static str),
    DrainTimeout,
    Timeout,
    Block(Duration),
}

#[derive(Default)]
struct DeadPuts {
    arrived: Mutex<usize>,
    changed: Condvar,
}

impl DeadPuts {
    fn wait_for_eight(&self) {
        let mut arrived = self.arrived.lock().unwrap();
        *arrived += 1;
        self.changed.notify_all();
        let (arrived, _) = self
            .changed
            .wait_timeout_while(arrived, Duration::from_secs(2), |count| *count < 8)
            .unwrap();
        assert_eq!(
            *arrived, 8,
            "all callers must have captured the dead session"
        );
    }
}

struct ScriptedSession {
    dead_puts: Option<Arc<DeadPuts>>,
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    declare_calls: Arc<Mutex<Vec<String>>>,
    declare_failure: Arc<Mutex<Option<(usize, TransportError)>>>,
    first_put_closed: Arc<AtomicBool>,
    puts: Arc<AtomicUsize>,
}

impl ScriptedSession {
    fn close_with_outcome(
        outcomes: &Mutex<VecDeque<CloseOutcome>>,
        deadline: Option<Duration>,
    ) -> Result<Option<TransportError>, TransportError> {
        match outcomes
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(CloseOutcome::Success)
        {
            CloseOutcome::Success => Ok(None),
            CloseOutcome::Failure(message) => Err(TransportError::Native(message.to_owned())),
            CloseOutcome::RetiredWithError(message) => {
                Ok(Some(TransportError::Native(message.to_owned())))
            }
            CloseOutcome::DrainTimeout => Err(TransportError::CloseQueryDrainTimeout),
            CloseOutcome::Timeout => Err(TransportError::Timeout),
            CloseOutcome::Block(duration) => {
                if deadline.is_some_and(|remaining| remaining < duration) {
                    return Err(TransportError::Timeout);
                }
                thread::sleep(duration);
                Ok(None)
            }
        }
    }
}

impl Session for ScriptedSession {
    fn close(&self, deadline: Option<Duration>) -> Result<(), TransportError> {
        match Self::close_with_outcome(&self.close_outcomes, deadline)? {
            Some(error) => Err(error),
            None => Ok(()),
        }
    }

    fn put(&self, _key: &str, _payload: &[u8]) -> Result<(), TransportError> {
        self.puts.fetch_add(1, Ordering::Relaxed);
        if let Some(dead) = &self.dead_puts {
            dead.wait_for_eight();
            return Err(TransportError::Native("session closed".to_owned()));
        }
        if !self.first_put_closed.swap(true, Ordering::AcqRel) {
            return Err(TransportError::Native("session closed".to_owned()));
        }
        Ok(())
    }

    fn declare(&self, key: &str, _generation: u64) -> Result<(), TransportError> {
        let mut calls = self.declare_calls.lock().unwrap();
        let call = calls.len();
        calls.push(key.to_owned());
        let failure = self.declare_failure.lock().unwrap();
        match failure.as_ref() {
            Some((fail_at, error)) if call == *fail_at => Err(error.clone()),
            _ => Ok(()),
        }
    }
}

struct ScriptedFactory {
    dead_puts: Option<Arc<DeadPuts>>,
    opens: Arc<Mutex<VecDeque<OpenOutcome>>>,
    close_outcomes: Arc<Mutex<VecDeque<CloseOutcome>>>,
    declare_calls: Arc<Mutex<Vec<String>>>,
    declare_failure: Arc<Mutex<Option<(usize, TransportError)>>>,
    first_put_closed: Arc<AtomicBool>,
    open_count: Arc<AtomicUsize>,
    puts: Arc<AtomicUsize>,
}

impl ScriptedFactory {
    fn new(opens: impl IntoIterator<Item = OpenOutcome>) -> Self {
        Self {
            dead_puts: None,
            opens: Arc::new(Mutex::new(opens.into_iter().collect())),
            close_outcomes: Arc::new(Mutex::new(VecDeque::new())),
            declare_calls: Arc::new(Mutex::new(Vec::new())),
            declare_failure: Arc::new(Mutex::new(None)),
            first_put_closed: Arc::new(AtomicBool::new(false)),
            open_count: Arc::new(AtomicUsize::new(0)),
            puts: Arc::new(AtomicUsize::new(0)),
        }
    }

    fn session(&self, first_open: bool) -> ScriptedSession {
        ScriptedSession {
            dead_puts: if first_open {
                self.dead_puts.clone()
            } else {
                None
            },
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

    fn owner_with_clock(&self, clock: Arc<dyn RecoveryClock>) -> SessionOwner {
        SessionOwner::with_factory_and_clock(
            TransportConfig::default(),
            Arc::new(self.clone_for_owner()),
            clock,
        )
        .unwrap()
    }

    fn clone_for_owner(&self) -> Self {
        Self {
            dead_puts: self.dead_puts.clone(),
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

struct RecoveryClockProbe {
    calls: Mutex<Vec<Duration>>,
    changed: Condvar,
    block_until_cancel: bool,
}

impl RecoveryClockProbe {
    fn new(block_until_cancel: bool) -> Self {
        Self {
            calls: Mutex::new(Vec::new()),
            changed: Condvar::new(),
            block_until_cancel,
        }
    }

    fn wait_for_calls(&self, count: usize) {
        let mut calls = self.calls.lock().unwrap();
        while calls.len() < count {
            calls = self.changed.wait(calls).unwrap();
        }
    }

    fn durations(&self) -> Vec<Duration> {
        self.calls.lock().unwrap().clone()
    }
}

impl RecoveryClock for RecoveryClockProbe {
    fn wait(&self, duration: Duration, cancelled: &AtomicBool) -> bool {
        self.calls.lock().unwrap().push(duration);
        self.changed.notify_all();
        if self.block_until_cancel {
            while !cancelled.load(Ordering::Acquire) {
                thread::yield_now();
            }
            return false;
        }
        true
    }
}

impl SessionFactory for ScriptedFactory {
    fn open(&self, _config: &TransportConfig) -> Result<Arc<dyn Session>, TransportError> {
        let first_open = self.open_count.fetch_add(1, Ordering::Relaxed) == 0;
        match self
            .opens
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or(OpenOutcome::Success)
        {
            OpenOutcome::Success => Ok(Arc::new(self.session(first_open))),
            OpenOutcome::Failure(message) => Err(TransportError::Native(message.to_owned())),
        }
    }

    fn close(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> Result<(), TransportError> {
        session.close(deadline)
    }

    fn close_for_rebuild(
        &self,
        _session: Arc<dyn Session>,
        deadline: Option<Duration>,
        _force_native: bool,
    ) -> Result<Option<TransportError>, TransportError> {
        ScriptedSession::close_with_outcome(&self.close_outcomes, deadline)
    }
}

fn open_failures(requested: &str, fallback: &str) -> TransportError {
    TransportError::Native(format!(
        "session rebuild failed (requested open: native transport error: {requested}; fallback open: native transport error: {fallback})"
    ))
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
fn the_first_query_drain_error_survives_a_retry_timeout() {
    let factory = ScriptedFactory::new([OpenOutcome::Success]);
    factory
        .close_outcomes
        .lock()
        .unwrap()
        .extend([CloseOutcome::DrainTimeout, CloseOutcome::Timeout]);
    let owner = factory.owner();

    assert_eq!(owner.recover(), Err(TransportError::CloseQueryDrainTimeout));
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn a_restored_fallback_keeps_the_old_close_error_as_a_note() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Success,
    ]);
    factory
        .close_outcomes
        .lock()
        .unwrap()
        .push_back(CloseOutcome::RetiredWithError("old close failed"));
    let owner = factory.owner();

    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(TransportError::Noted {
            error: Box::new(TransportError::Native("new failed".to_owned())),
            note: "old close also failed: Native: native transport error: old close failed"
                .to_owned(),
        })
    );
    assert_eq!(owner.health().state, SessionState::Open);
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn a_failed_reopen_keeps_the_old_close_error_as_a_note() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Failure("open failed")]);
    factory
        .close_outcomes
        .lock()
        .unwrap()
        .push_back(CloseOutcome::RetiredWithError("old close failed"));
    let owner = factory.owner();

    assert_eq!(
        owner.recover(),
        Err(TransportError::Noted {
            error: Box::new(TransportError::Native("open failed".to_owned())),
            note: "old close also failed: Native: native transport error: old close failed"
                .to_owned(),
        })
    );
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn failed_candidate_and_fallback_leave_degraded_without_a_session() {
    assert_all_open_failures(CloseOutcome::Success, false);
}

#[test]
fn rebuild_error_names_requested_open_fallback_open_and_retired_close() {
    assert_all_open_failures(CloseOutcome::RetiredWithError("old close failed"), true);
}

fn assert_all_open_failures(close: CloseOutcome, failed_close: bool) {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
    ]);
    factory.close_outcomes.lock().unwrap().push_back(close);
    let owner = factory.owner_with_clock(Arc::new(RecoveryClockProbe::new(true)));
    let new_config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9002".to_owned()],
        ..TransportConfig::default()
    };

    let message = owner.reconfigure(new_config).unwrap_err().to_string();
    assert!(
        message.contains("requested open: native transport error: new failed"),
        "{message}"
    );
    assert!(
        message.contains("fallback open: native transport error: old failed"),
        "{message}"
    );
    assert_eq!(
        message.contains("old close: native transport error: old close failed"),
        failed_close
    );
    assert_eq!(owner.health().state, SessionState::Degraded);
    assert_eq!(owner.health().rebuilding_since_ms, None);
    assert!(!owner.has_session());
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn rebuild_opens_a_replacement_after_a_confirmed_retirement_with_error() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    factory
        .close_outcomes
        .lock()
        .unwrap()
        .push_back(CloseOutcome::RetiredWithError("old close failed"));
    let owner = factory.owner();

    owner.reconfigure(TransportConfig::default()).unwrap();
    assert_eq!(owner.health().state, SessionState::Open);
    assert_eq!(owner.health().generation, 1);
    assert_eq!(factory.open_count.load(Ordering::Relaxed), 2);
}

#[test]
fn closed_declaration_reopens_once_and_records_only_the_successful_retry() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let owner = factory.owner();
    owner.declare("existing", 7).unwrap();
    *factory.declare_failure.lock().unwrap() = Some((1, TransportError::Closed));

    owner.declare("new", 7).unwrap();
    assert_eq!(factory.open_count.load(Ordering::Relaxed), 2);
    assert_eq!(
        *factory.declare_calls.lock().unwrap(),
        ["existing", "new", "existing", "new"]
    );

    owner.reconfigure(TransportConfig::default()).unwrap();
    assert_eq!(
        *factory.declare_calls.lock().unwrap(),
        ["existing", "new", "existing", "new", "existing", "new",]
    );
}

#[test]
fn replay_failure_keeps_session_usable_and_emits_replay_failed() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    *factory.declare_failure.lock().unwrap() =
        Some((1, TransportError::Native("replay failed".to_owned())));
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
fn replay_failure_during_put_replays_later_declarations_and_retries_the_missing_one() {
    assert_partial_replay_recovers(|owner| owner.put("trigger", b"payload").unwrap());
}

#[test]
fn replay_failure_during_reconfigure_replays_later_declarations_and_retries_the_missing_one() {
    assert_partial_replay_recovers(|owner| owner.reconfigure(TransportConfig::default()).unwrap());
}

fn assert_partial_replay_recovers(reopen: impl FnOnce(&SessionOwner)) {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let owner = factory.owner();
    prepare_partial_replay(&factory, &owner);
    reopen(&owner);
    assert_eq!(
        factory.declare_calls.lock().unwrap()[..4],
        ["first", "later", "first", "later"]
    );
    assert_replay_completed(&factory, &owner, 2);
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn background_reopen_retries_missing_declarations_before_its_completion_hook() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
        OpenOutcome::Success,
    ]);
    let clock = Arc::new(RecoveryClockProbe::new(false));
    let owner = factory.owner_with_clock(clock.clone());
    prepare_partial_replay(&factory, &owner);
    let (completed, completion) = mpsc::channel();
    let _hook = owner.on_rebuild_complete(Arc::new(move || completed.send(()).unwrap()));

    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(open_failures("new failed", "old failed"))
    );
    completion.recv_timeout(Duration::from_secs(10)).unwrap();
    assert_eq!(clock.durations(), [Duration::from_secs(1); 2]);
    assert_replay_completed(&factory, &owner, 4);
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn foreground_reopen_completes_hooks_from_a_partial_replay_once() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Success,
        OpenOutcome::Success,
    ]);
    let clock = Arc::new(RecoveryClockProbe::new(true));
    let owner = factory.owner_with_clock(clock.clone());
    prepare_partial_replay(&factory, &owner);
    let (completed, completion) = mpsc::channel();
    let _hook = owner.on_rebuild_complete(Arc::new(move || completed.send(()).unwrap()));

    owner.reconfigure(TransportConfig::default()).unwrap();
    clock.wait_for_calls(1);
    assert!(owner.last_recovery_error().is_some());
    assert!(completion.try_recv().is_err());

    owner.put("mobe/v1/test", b"payload").unwrap();
    assert_eq!(owner.health().generation, 2);
    assert_eq!(owner.last_recovery_error(), None);
    let result = completion.recv_timeout(Duration::from_secs(1));
    owner.close(Some(Duration::from_secs(1))).unwrap();
    assert_eq!(result, Ok(()));
    assert!(completion.try_recv().is_err());
}

fn prepare_partial_replay(factory: &ScriptedFactory, owner: &SessionOwner) {
    owner.declare("first", 7).unwrap();
    owner.declare("later", 7).unwrap();
    *factory.declare_failure.lock().unwrap() =
        Some((2, TransportError::Native("replay failed".to_owned())));
}

fn assert_replay_completed(factory: &ScriptedFactory, owner: &SessionOwner, opens: usize) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while owner.last_recovery_error().is_some() {
        assert!(
            Instant::now() < deadline,
            "missing declaration was not retried"
        );
        thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(
        *factory.declare_calls.lock().unwrap(),
        ["first", "later", "first", "later", "first"]
    );
    assert_eq!(owner.event_count(TransportEvent::SessionReplayFailed), 1);
    assert_eq!(factory.open_count.load(Ordering::Relaxed), opens);
    assert_eq!(owner.health().generation, 1);
    assert_eq!(owner.health().state, SessionState::Open);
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
    let mut factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    factory.dead_puts = Some(Arc::new(DeadPuts::default()));
    factory.first_put_closed.store(true, Ordering::Release);
    let owner = factory.owner();
    let handles = (0..8)
        .map(|_| {
            let owner = owner.clone();
            thread::spawn(move || owner.put("mobe/v1/test", b"payload"))
        })
        .collect::<Vec<_>>();

    for handle in handles {
        handle.join().unwrap().unwrap();
    }
    assert_eq!(factory.puts.load(Ordering::Relaxed), 16);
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

#[test]
fn recovery_generation_counts_session_replacements() {
    let factory = ScriptedFactory::new([OpenOutcome::Success, OpenOutcome::Success]);
    let owner = factory.owner();
    assert_eq!(owner.health().generation, 0);
    owner.recover().unwrap();
    assert_eq!(owner.health().generation, 1);
}

#[test]
fn degraded_health_reports_the_failed_recovery_attempt_without_a_rebuild_timestamp() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
        OpenOutcome::Failure("retry failed"),
    ]);
    let owner = factory.owner_with_clock(Arc::new(RecoveryClockProbe::new(true)));
    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(open_failures("new failed", "old failed"))
    );
    assert_eq!(owner.health().recovery_attempts, 0);

    let error = owner.recover().unwrap_err();
    let health = owner.health();
    assert_eq!(health.state, SessionState::Degraded);
    assert_eq!(health.rebuilding_since_ms, None);
    assert_eq!(health.recovery_attempts, 1);
    assert_eq!(health.recovery_last_error, Some(error.to_string()));
    owner.close(Some(Duration::from_secs(1))).unwrap();
}

#[test]
fn degraded_recovery_uses_capped_exponential_backoff_and_resets_health_on_success() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
        OpenOutcome::Failure("attempt 1"),
        OpenOutcome::Failure("attempt 2"),
        OpenOutcome::Failure("attempt 3"),
        OpenOutcome::Failure("attempt 4"),
        OpenOutcome::Failure("attempt 5"),
        OpenOutcome::Success,
    ]);
    let clock = Arc::new(RecoveryClockProbe::new(false));
    let owner = factory.owner_with_clock(Arc::clone(&clock) as Arc<dyn RecoveryClock>);
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9010".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        owner.reconfigure(config),
        Err(open_failures("new failed", "old failed"))
    );
    clock.wait_for_calls(6);
    assert_eq!(
        clock.durations(),
        vec![
            Duration::from_secs(1),
            Duration::from_secs(2),
            Duration::from_secs(4),
            Duration::from_secs(8),
            Duration::from_secs(16),
            Duration::from_secs(30),
        ]
    );
    while owner.health().state != SessionState::Open {
        thread::yield_now();
    }
    let health = owner.health();
    assert_eq!(health.recovery_attempts, 0);
    assert_eq!(health.recovery_last_error, None);
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 1);
}

#[test]
fn close_deadline_bounds_recovery_worker_waiting_in_before_hook() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
        OpenOutcome::Success,
    ]);
    let owner = factory.owner_with_clock(Arc::new(RecoveryClockProbe::new(false)));
    let entered = Arc::new(Barrier::new(2));
    let release = Arc::new(Barrier::new(2));
    let hook_entered = Arc::clone(&entered);
    let hook_release = Arc::clone(&release);
    let hook_calls = AtomicUsize::new(0);
    let _before = owner.on_rebuild(Arc::new(move || {
        if hook_calls.fetch_add(1, Ordering::Relaxed) == 0 {
            hook_entered.wait();
            hook_release.wait();
        }
    }));
    assert_eq!(
        owner.reconfigure(TransportConfig::default()),
        Err(open_failures("new failed", "old failed"))
    );
    entered.wait();

    let closing = owner.clone();
    let (send, receive) = mpsc::channel();
    let closer = thread::spawn(move || send.send(closing.close(Some(Duration::ZERO))).unwrap());
    let first_close = receive.recv_timeout(Duration::from_secs(15));
    let intermediate = owner.health().state;
    release.wait();
    closer.join().unwrap();
    owner.close(Some(Duration::from_secs(15))).unwrap();

    assert_eq!(first_close, Ok(Err(TransportError::Timeout)));
    assert_eq!(intermediate, SessionState::Closing);
    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(owner.event_count(TransportEvent::SessionReopened), 0);
    let deadline = Instant::now() + Duration::from_secs(10);
    while owner.last_recovery_error().as_deref() != Some("recovery-race-close") {
        assert!(Instant::now() < deadline, "the candidate was not rejected");
        thread::sleep(Duration::from_millis(1));
    }
    assert!(!owner.has_session());
}

#[test]
fn close_cancels_degraded_recovery_before_another_open() {
    let factory = ScriptedFactory::new([
        OpenOutcome::Success,
        OpenOutcome::Failure("new failed"),
        OpenOutcome::Failure("old failed"),
    ]);
    let clock = Arc::new(RecoveryClockProbe::new(true));
    let owner = factory.owner_with_clock(Arc::clone(&clock) as Arc<dyn RecoveryClock>);
    let config = TransportConfig {
        connect: vec!["tcp/127.0.0.1:9011".to_owned()],
        ..TransportConfig::default()
    };

    assert_eq!(
        owner.reconfigure(config),
        Err(open_failures("new failed", "old failed"))
    );
    clock.wait_for_calls(1);
    let open_count = factory.open_count.load(Ordering::Acquire);
    owner.close(Some(Duration::from_secs(1))).unwrap();

    assert_eq!(owner.health().state, SessionState::Closed);
    assert_eq!(factory.open_count.load(Ordering::Acquire), open_count);
}
