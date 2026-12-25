use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::deadline::TrackedMutex;
use crate::{
    HealthSnapshot, Session, SessionFactory, SessionState, Sink, TransportConfig, TransportError,
    TransportEvent, TransportResult, TransportSample,
};

mod close;
mod data;
mod declare;
mod queries;
mod rebuild;
mod replay;
#[cfg(test)]
mod tests;

pub(crate) use data::still_before;
use rebuild::{with_close_note, RebuildGuard, Reservation, REBUILD_CLOSE_BUDGET};

const INITIAL_SESSION_GENERATION: u64 = 1;

pub trait RecoveryClock: Send + Sync {
    fn wait(&self, duration: Duration, cancelled: &AtomicBool) -> bool;
}

struct SystemRecoveryClock;

impl RecoveryClock for SystemRecoveryClock {
    fn wait(&self, duration: Duration, cancelled: &AtomicBool) -> bool {
        let end = Instant::now() + duration;
        loop {
            if cancelled.load(Ordering::Acquire) {
                return false;
            }
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return true;
            }
            thread::sleep(remaining.min(Duration::from_millis(10)));
        }
    }
}

struct RecoveryControl {
    clock: Arc<dyn RecoveryClock>,
    cancelled: AtomicBool,
    active: AtomicBool,
}

impl RecoveryControl {
    fn new(clock: Arc<dyn RecoveryClock>) -> Self {
        Self {
            clock,
            cancelled: AtomicBool::new(false),
            active: AtomicBool::new(false),
        }
    }

    /// Start the worker if the transport needs it and none runs. It is never
    /// joined: an open it sits in has no deadline, so it ends by itself. The
    /// flag is reset under ``inner``, where a later close is still to come.
    fn start(self: &Arc<Self>, shared: &Arc<Shared>) {
        let inner = shared.inner.lock_poison();
        if !needs_recovery(&inner) || self.active.swap(true, Ordering::AcqRel) {
            return;
        }
        self.cancelled.store(false, Ordering::Release);
        drop(inner);
        let weak_shared = Arc::downgrade(shared);
        let control = Arc::clone(self);
        if thread::Builder::new()
            .name("mobe-zenoh-recovery".to_owned())
            .spawn(move || run_recovery(weak_shared, control))
            .is_err()
        {
            self.active.store(false, Ordering::Release);
        }
    }

    fn cancel(&self) {
        self.cancelled.store(true, Ordering::Release);
    }
}

type ReplayDeclaration =
    Arc<dyn Fn(&dyn Session) -> TransportResult<crate::Registration> + Send + Sync>;

pub type EventSink = Arc<dyn Fn(TransportEvent) + Send + Sync>;

struct Declaration {
    id: u64,
    replay: ReplayDeclaration,
    registration: Option<crate::Registration>,
}

struct Inner {
    config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    session: Option<Opened>,
    retiring_session: Option<Opened>,
    candidate: Option<Opened>,
    candidate_closing: bool,
    state: SessionState,
    rebuilding_since_ms: Option<u64>,
    generation: u64,
    recovery_attempts: u32,
    recovery_last_error: Option<String>,
    recovery_error_type: Option<String>,
    rebuild: Option<Arc<Reservation>>,
    draining_for_reconfigure: bool,
    queries_held: bool,
    replaced_queries: Vec<Arc<crate::query::QueryAdmission>>,
    reopen_error: Option<TransportError>,
    active_queries: usize,
    declarations: Vec<Declaration>,
    events: Vec<TransportEvent>,
    before_install_hooks: Vec<Arc<dyn Fn() + Send + Sync>>,
    after_install_hooks: Vec<Arc<dyn Fn() + Send + Sync>>,
    replay_completion_hooks: Vec<Arc<dyn Fn() + Send + Sync>>,
    next_declaration_id: u64,
}

impl Inner {
    fn enter_rebuilding(&mut self) {
        self.state = SessionState::Rebuilding;
        self.rebuilding_since_ms = Some(
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64,
        );
    }
}

struct Shared {
    diagnostics: Arc<crate::diagnostics::DiagnosticHub>,
    inner: TrackedMutex<Inner>,
    rebuild: std::sync::Arc<crate::deadline::RebuildRecord>,
    lock_wait_seconds: AtomicU64,
    rebuild_close_budget: Mutex<Duration>,
    closing: Mutex<()>,
    query_changed: Condvar,
    recovery: Arc<RecoveryControl>,
    callback_workers_still_running: Mutex<Vec<String>>,
}

#[derive(Clone)]
pub struct SessionOwner {
    shared: Arc<Shared>,
}

pub struct QueryGuard {
    shared: Arc<Shared>,
}

pub struct Subscription {
    key: String,
    generation: u64,
    sink: Arc<dyn Sink>,
}

impl SessionOwner {
    pub fn with_factory(
        config: TransportConfig,
        factory: Arc<dyn SessionFactory>,
    ) -> TransportResult<Self> {
        Self::with_factory_and_clock(config, factory, Arc::new(SystemRecoveryClock))
    }

    pub fn with_factory_and_clock(
        config: TransportConfig,
        factory: Arc<dyn SessionFactory>,
        clock: Arc<dyn RecoveryClock>,
    ) -> TransportResult<Self> {
        Self::build(
            config,
            factory,
            clock,
            crate::diagnostics::DiagnosticHub::new(None)?,
        )
    }

    /// Build an owner on a hub the transport shares with every session.
    pub fn with_factory_and_diagnostics(
        config: TransportConfig,
        factory: Arc<dyn SessionFactory>,
        diagnostics: Arc<crate::diagnostics::DiagnosticHub>,
    ) -> TransportResult<Self> {
        Self::build(config, factory, Arc::new(SystemRecoveryClock), diagnostics)
    }

    fn build(
        config: TransportConfig,
        factory: Arc<dyn SessionFactory>,
        clock: Arc<dyn RecoveryClock>,
        diagnostics: Arc<crate::diagnostics::DiagnosticHub>,
    ) -> TransportResult<Self> {
        config.lock_wait_duration()?;
        let session = factory.open(&config)?;
        let opened = Opened::new(session);
        let zid = opened.zid();
        diagnostics.session_opened(&zid, &config, "initial");
        Ok(Self {
            shared: Arc::new(Shared {
                diagnostics,
                lock_wait_seconds: AtomicU64::new(config.lock_wait_seconds.to_bits()),
                rebuild_close_budget: Mutex::new(REBUILD_CLOSE_BUDGET),
                rebuild: crate::deadline::RebuildRecord::new(),
                inner: TrackedMutex::new(Inner {
                    config,
                    factory,
                    session: Some(opened),
                    retiring_session: None,
                    candidate: None,
                    candidate_closing: false,
                    state: SessionState::Open,
                    rebuilding_since_ms: None,
                    generation: INITIAL_SESSION_GENERATION,
                    recovery_attempts: 0,
                    recovery_last_error: None,
                    recovery_error_type: None,
                    rebuild: None,
                    draining_for_reconfigure: false,
                    queries_held: false,
                    replaced_queries: Vec::new(),
                    reopen_error: None,
                    active_queries: 0,
                    declarations: Vec::new(),
                    events: vec![TransportEvent::SessionOpened],
                    before_install_hooks: Vec::new(),
                    after_install_hooks: Vec::new(),
                    replay_completion_hooks: Vec::new(),
                    next_declaration_id: 1,
                }),
                closing: Mutex::new(()),
                query_changed: Condvar::new(),
                recovery: Arc::new(RecoveryControl::new(clock)),
                callback_workers_still_running: Mutex::new(Vec::new()),
            }),
        })
    }

    pub fn config(&self) -> TransportConfig {
        self.shared.inner.lock_poison().config.clone()
    }

    #[cfg(test)]
    pub(crate) fn set_rebuild_close_budget_for_test(&self, budget: Duration) {
        *lock_poison(&self.shared.rebuild_close_budget) = budget;
    }

    pub fn health(&self) -> HealthSnapshot {
        let inner = self.shared.inner.lock_poison();
        let mut state = inner.state.clone();
        if let Some(opened) = inner.session.as_ref() {
            if state == SessionState::Open && opened.session.is_closed() {
                state = SessionState::Closed;
            }
        }
        HealthSnapshot {
            rebuilding_since_ms: inner
                .rebuilding_since_ms
                .filter(|_| state == SessionState::Rebuilding),
            state,
            recovery_attempts: inner.recovery_attempts,
            recovery_last_error: inner.recovery_last_error.clone(),
            generation: inner.generation - INITIAL_SESSION_GENERATION,
            counters: self.shared.diagnostics.counters(),
        }
    }

    pub fn event_count(&self, event: TransportEvent) -> usize {
        let inner = self.shared.inner.lock_poison();
        let recorded = inner
            .events
            .iter()
            .filter(|current| **current == event)
            .count();
        recorded
            + inner
                .session
                .as_ref()
                .map(|opened| opened.session.event_count(event))
                .unwrap_or(0)
    }

    pub fn last_recovery_error(&self) -> Option<String> {
        self.shared
            .inner
            .lock()
            .unwrap()
            .recovery_last_error
            .clone()
    }

    pub fn has_session(&self) -> bool {
        self.shared.inner.lock_poison().session.is_some()
    }

    pub fn accept_query(&self) -> QueryGuard {
        let mut inner = self.shared.inner.lock_poison();
        inner.active_queries += 1;
        QueryGuard {
            shared: Arc::clone(&self.shared),
        }
    }

    pub fn dispatch_sample(
        &self,
        subscription: &Subscription,
        sample: TransportSample,
    ) -> TransportResult<()> {
        let inner = self.shared.inner.lock_poison();
        ensure_accepting(&inner)?;
        if subscription.key.is_empty() || sample.generation != subscription.generation {
            return Err(TransportError::Native(
                "subscription generation mismatch".to_owned(),
            ));
        }
        drop(inner);
        subscription.sink.send(sample);
        Ok(())
    }

    pub fn reconfigure(&self, config: TransportConfig) -> TransportResult<()> {
        config.lock_wait_duration()?;
        let _attempt;
        let rebuild_end;
        let mut guard = {
            let (mut inner, end) = self.lock_drained_for_reconfigure()?;
            rebuild_end = end;
            _attempt = self.shared.rebuild.begin();
            RebuildGuard::begin(&self.shared, &mut inner, true)
        };
        let close_error = match guard.retire("reconfigure", rebuild_end) {
            Ok(close_error) => close_error,
            Err(error) => return guard.fail(error, true),
        };
        let rebuilt = TransportEvent::SessionRebuilt;
        let candidate_error = match guard.open(&config) {
            Ok(()) => return guard.install(config, rebuilt, Announce::Reconfigure("reconfigure")),
            Err(error) => error,
        };
        let previous = guard.config.clone();
        let fallback_error = match guard.open(&previous) {
            Ok(()) => {
                let announce = Announce::Reconfigure("reconfigure-restored");
                guard.install(previous, rebuilt, announce)?;
                return Err(match close_error {
                    Some(close) => with_close_note(candidate_error, close),
                    None => candidate_error,
                });
            }
            Err(error) => error,
        };
        let mut message =
            format!("requested open: {candidate_error}; fallback open: {fallback_error}");
        if let Some(error) = close_error {
            message.push_str(&format!("; old close: {error}"));
        }
        let error = TransportError::Native(format!("session rebuild failed ({message})"));
        guard.fail(error, false)
    }

    pub fn recover(&self) -> TransportResult<()> {
        self.recover_once(false)
    }

    fn recover_once(&self, background: bool) -> TransportResult<()> {
        let _attempt;
        let guard = {
            let mut inner = self.shared.inner.lock_poison();
            ensure_not_closing(&inner)?;
            if inner.rebuild.is_some() || inner.draining_for_reconfigure {
                return Err(unavailable());
            }
            if background && inner.state != SessionState::Degraded {
                return Ok(());
            }
            _attempt = self.shared.rebuild.begin();
            RebuildGuard::begin(&self.shared, &mut inner, false)
        };
        guard.reopen("recovery", Announce::Recovery)
    }

    pub fn on_rebuild(&self, hook: Arc<dyn Fn() + Send + Sync>) -> crate::Registration {
        let mut inner = self.shared.inner.lock_poison();
        inner.before_install_hooks.push(Arc::clone(&hook));
        let owner = self.clone();
        crate::Registration::with_close_action(move || {
            let mut inner = owner.shared.inner.lock_poison();
            inner
                .before_install_hooks
                .retain(|current| !Arc::ptr_eq(current, &hook));
        })
    }

    pub fn on_rebuild_complete(&self, hook: Arc<dyn Fn() + Send + Sync>) -> crate::Registration {
        let mut inner = self.shared.inner.lock_poison();
        inner.after_install_hooks.push(Arc::clone(&hook));
        let owner = self.clone();
        crate::Registration::with_close_action(move || {
            let mut inner = owner.shared.inner.lock_poison();
            inner
                .after_install_hooks
                .retain(|current| !Arc::ptr_eq(current, &hook));
            inner
                .replay_completion_hooks
                .retain(|current| !Arc::ptr_eq(current, &hook));
        })
    }

    pub(crate) fn diagnostics(&self) -> &Arc<crate::diagnostics::DiagnosticHub> {
        &self.shared.diagnostics
    }

    pub(crate) fn emit(&self, event: TransportEvent) {
        self.shared.diagnostics.offer(event, false);
    }

    pub fn set_endpoint_peers(&self, peers: Vec<(String, String)>) {
        self.shared.diagnostics.set_endpoint_peers(peers);
    }

    pub fn link_diagnostic_counters(&self) -> crate::LinkCounters {
        self.shared.diagnostics.counters()
    }

    pub fn lock_holder(&self) -> Option<crate::LockHolder> {
        self.shared
            .inner
            .holder()
            .or_else(|| self.shared.rebuild.snapshot())
    }

    pub fn query_status(&self) -> Vec<(usize, usize)> {
        self.shared
            .inner
            .lock_poison()
            .session
            .as_ref()
            .map(|opened| opened.session.query_status())
            .unwrap_or_default()
    }

    pub fn take_callback_workers_still_running(&self) -> Vec<String> {
        std::mem::take(&mut *lock_poison(
            &self.shared.callback_workers_still_running,
        ))
    }

    pub fn set_before_install_hook(&self, hook: Arc<dyn Fn() + Send + Sync>) {
        let mut inner = self.shared.inner.lock_poison();
        inner.before_install_hooks.clear();
        inner.before_install_hooks.push(hook);
    }
}

impl Drop for QueryGuard {
    fn drop(&mut self) {
        let mut inner = self.shared.inner.lock_poison();
        inner.active_queries = inner.active_queries.saturating_sub(1);
        self.shared.query_changed.notify_all();
    }
}

pub(super) enum Announce {
    Reconfigure(&'static str),
    Recovery,
}

/// One opened candidate and its own close-once flag. The flag travels with
/// the candidate through the installed and retiring slots and is cloned by
/// competing closers, so no pointer, zid or generation can suppress a real
/// close event, and no set of used keys has to be kept.
#[derive(Clone)]
pub(super) struct Opened {
    pub session: Arc<dyn Session>,
    pub closed: std::sync::Arc<std::sync::atomic::AtomicBool>,
}

impl Opened {
    pub(super) fn new(session: Arc<dyn Session>) -> Self {
        Self {
            session,
            closed: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
        }
    }

    pub(super) fn zid(&self) -> String {
        self.session
            .zid()
            .unwrap_or_else(|| "unavailable".to_owned())
    }

    pub(super) fn emit_closed(&self, hub: &crate::diagnostics::DiagnosticHub, reason: &str) {
        hub.session_closed(&self.closed, &self.zid(), reason);
    }
}

fn needs_recovery(inner: &Inner) -> bool {
    inner.state == SessionState::Degraded
        || (inner.state == SessionState::Open && inner.recovery_last_error.is_some())
}

/// A panic in a user hook must not end the worker: it would leave ``active``
/// set, and no later recovery could start.
fn run_recovery(weak_shared: Weak<Shared>, control: Arc<RecoveryControl>) {
    while let Some(shared) = weak_shared.upgrade() {
        let (state, generation, delay) = {
            let inner = shared.inner.lock_poison();
            if !needs_recovery(&inner) || control.cancelled.load(Ordering::Acquire) {
                control.active.store(false, Ordering::Release);
                return;
            }
            (
                inner.state.clone(),
                inner.generation,
                recovery_backoff(inner.recovery_attempts),
            )
        };
        drop(shared);
        if !control.clock.wait(delay, &control.cancelled)
            || control.cancelled.load(Ordering::Acquire)
        {
            break;
        }
        let Some(shared) = weak_shared.upgrade() else {
            break;
        };
        let owner = SessionOwner { shared };
        let _ = catch_unwind(AssertUnwindSafe(|| {
            if state == SessionState::Degraded {
                let _ = owner.recover_once(true);
            } else {
                owner.retry_missing_declarations(generation);
            }
        }));
    }
    control.active.store(false, Ordering::Release);
}

fn recovery_backoff(attempt: u32) -> Duration {
    match attempt {
        0 => Duration::from_secs(1),
        1 => Duration::from_secs(2),
        2 => Duration::from_secs(4),
        3 => Duration::from_secs(8),
        4 => Duration::from_secs(16),
        _ => Duration::from_secs(30),
    }
}

fn lock_poison<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn ensure_not_closing(inner: &Inner) -> TransportResult<()> {
    match inner.state {
        SessionState::Closing | SessionState::Closed => Err(TransportError::Closed),
        _ => Ok(()),
    }
}

fn ensure_accepting(inner: &Inner) -> TransportResult<()> {
    match inner.state {
        SessionState::Open => Ok(()),
        SessionState::Closing | SessionState::Closed => Err(TransportError::Closed),
        SessionState::Rebuilding | SessionState::Degraded => Err(unavailable()),
    }
}

fn unavailable() -> TransportError {
    TransportError::Native("transport unavailable".to_owned())
}

pub(super) fn error_type(error: &TransportError) -> String {
    match error {
        TransportError::Closed => "Closed",
        TransportError::Timeout => "Timeout",
        TransportError::RebuildQueryDrainTimeout => "RebuildQueryDrainTimeout",
        TransportError::CloseQueryDrainTimeout => "CloseQueryDrainTimeout",
        TransportError::Overloaded => "Overloaded",
        TransportError::KeyRejected => "KeyRejected",
        TransportError::ConfigInvalid(_) => "ConfigInvalid",
        TransportError::Native(_) => "Native",
        TransportError::Noted { error, .. } => return error_type(error),
    }
    .to_owned()
}

fn short_error(error: &TransportError) -> String {
    error.to_string().chars().take(300).collect()
}
