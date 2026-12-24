use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::deadline::{lock_before, TrackedGuard, TrackedMutex};
use crate::{
    HealthSnapshot, Session, SessionFactory, SessionState, Sink, TransportConfig, TransportError,
    TransportEvent, TransportResult, TransportSample,
};

mod close;
mod data;
mod replay;

use data::ForegroundRebuild;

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
    handle: Mutex<Option<JoinHandle<()>>>,
}

impl RecoveryControl {
    fn new(clock: Arc<dyn RecoveryClock>) -> Self {
        Self {
            clock,
            cancelled: AtomicBool::new(false),
            active: AtomicBool::new(false),
            handle: Mutex::new(None),
        }
    }

    fn start(self: &Arc<Self>, shared: &Arc<Shared>) {
        let mut handle = lock_poison(&self.handle);
        let inner = shared.inner.lock_poison();
        if !needs_recovery(&inner) || self.active.swap(true, Ordering::AcqRel) {
            return;
        }
        drop(inner);
        if let Some(previous) = handle.take() {
            let _ = previous.join();
        }
        self.cancelled.store(false, Ordering::Release);
        let weak_shared = Arc::downgrade(shared);
        let control = Arc::clone(self);
        match thread::Builder::new()
            .name("mobe-zenoh-recovery".to_owned())
            .spawn(move || run_recovery(weak_shared, control))
        {
            Ok(worker) => *handle = Some(worker),
            Err(_) => self.active.store(false, Ordering::Release),
        }
    }

    fn cancel_and_join(&self, end: Instant) -> TransportResult<()> {
        self.cancelled.store(true, Ordering::Release);
        loop {
            let mut handle = lock_before(&self.handle, end)?;
            match handle.as_ref() {
                None => return Ok(()),
                Some(worker) if worker.is_finished() => {
                    let _ = handle.take().unwrap().join();
                    return Ok(());
                }
                Some(_) => {}
            }
            drop(handle);
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(TransportError::Timeout);
            }
            thread::sleep(remaining.min(Duration::from_millis(1)));
        }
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
    state: SessionState,
    rebuilding_since_ms: Option<u64>,
    generation: u64,
    recovery_attempts: u32,
    recovery_last_error: Option<String>,
    recovery_error_type: Option<String>,
    foreground_rebuild: Option<Arc<ForegroundRebuild>>,
    draining_for_reconfigure: bool,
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
    closing: Mutex<()>,
    query_changed: Condvar,
    recovery: Arc<RecoveryControl>,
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
        let zid = session.zid().unwrap_or_else(|| "unavailable".to_owned());
        let opened = Opened::new(session);
        diagnostics.session_opened(&zid, &config, "initial");
        Ok(Self {
            shared: Arc::new(Shared {
                diagnostics,
                lock_wait_seconds: AtomicU64::new(config.lock_wait_seconds.to_bits()),
                rebuild: crate::deadline::RebuildRecord::new(),
                inner: TrackedMutex::new(Inner {
                    config,
                    factory,
                    session: Some(opened),
                    retiring_session: None,
                    state: SessionState::Open,
                    rebuilding_since_ms: None,
                    generation: INITIAL_SESSION_GENERATION,
                    recovery_attempts: 0,
                    recovery_last_error: None,
                    recovery_error_type: None,
                    foreground_rebuild: None,
                    draining_for_reconfigure: false,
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
            }),
        })
    }

    pub fn config(&self) -> TransportConfig {
        self.shared.inner.lock_poison().config.clone()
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

    pub fn declare(&self, key: &str, generation: u64) -> TransportResult<()> {
        let key = key.to_owned();
        let replay_key = key.clone();
        self.register_declaration(Arc::new(move |session| {
            session
                .declare(&replay_key, generation)
                .map(|_| crate::Registration::with_close_action(|| {}))
        }))
        .map(|_| ())
    }

    fn declare_with_replay(
        &self,
        _key: String,
        _generation: u64,
        replay: ReplayDeclaration,
    ) -> TransportResult<crate::Registration> {
        let id = self.register_declaration(replay)?;
        let owner = self.clone();
        Ok(crate::Registration::with_close_action(move || {
            owner.retire_declaration(id);
        }))
    }

    pub fn subscribe(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<Subscription> {
        self.declare(key, generation)?;
        Ok(Subscription {
            key: key.to_owned(),
            generation,
            sink,
        })
    }

    pub fn subscribe_native(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_sink = Arc::clone(&sink);
        let replay_key = key.clone();
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| {
                session.subscribe(&replay_key, Arc::clone(&replay_sink), generation)
            }),
        )
    }

    pub fn observe_liveliness_native(
        &self,
        key: &str,
        sink: Arc<dyn Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_sink = Arc::clone(&sink);
        let replay_key = key.clone();
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| {
                session.observe_liveliness(
                    &replay_key,
                    Arc::clone(&replay_sink),
                    history,
                    generation,
                )
            }),
        )
    }

    pub fn declare_queryable_native(
        &self,
        key: &str,
        handler: crate::QueryableHandler,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_key = key.clone();
        let handler: Arc<dyn Fn(&str) -> TransportResult<Option<Vec<u8>>> + Send + Sync> =
            handler.into();
        let replay_handler = Arc::clone(&handler);
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| {
                let handler = Arc::clone(&replay_handler);
                session.declare_queryable(
                    &replay_key,
                    Box::new(move |selector| handler(selector)),
                    generation,
                )
            }),
        )
    }

    pub fn declare_query_handler_native(
        &self,
        key: &str,
        handler: crate::QueryHandler,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_key = key.clone();
        let handler: Arc<
            dyn Fn(&str, Option<&[u8]>) -> TransportResult<Vec<(String, Vec<u8>)>> + Send + Sync,
        > = handler.into();
        let replay_handler = Arc::clone(&handler);
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| {
                let handler = Arc::clone(&replay_handler);
                session.declare_query_handler(
                    &replay_key,
                    Box::new(move |selector, payload| handler(selector, payload)),
                    generation,
                )
            }),
        )
    }

    pub fn declare_streaming_query_handler(
        &self,
        key: &str,
        handler: Box<crate::StreamingQueryHandler>,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_key = key.clone();
        let handler: Arc<crate::StreamingQueryHandler> = handler.into();
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| {
                let handler = Arc::clone(&handler);
                session.declare_streaming_query_handler(
                    &replay_key,
                    Box::new(move |selector, payload, reply| handler(selector, payload, reply)),
                    generation,
                )
            }),
        )
    }

    pub fn declare_liveliness_native(
        &self,
        key: &str,
        generation: u64,
    ) -> TransportResult<crate::Registration> {
        let key = key.to_owned();
        let replay_key = key.clone();
        self.declare_with_replay(
            key,
            generation,
            Arc::new(move |session| session.declare_liveliness(&replay_key, generation)),
        )
    }

    fn retire_declaration(&self, id: u64) {
        let registration = {
            let mut inner = self.shared.inner.lock_poison();
            let Some(position) = inner
                .declarations
                .iter()
                .position(|declaration| declaration.id == id)
            else {
                return;
            };
            inner.declarations.remove(position).registration
        };
        if let Some(mut registration) = registration {
            registration.close();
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
        let (factory, old_config, old_session, generation) = {
            let mut inner = self.lock_drained_for_reconfigure()?;
            inner.begin_foreground_rebuild();
            _attempt = self.shared.rebuild.begin();
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.retire_session(),
                inner.generation,
            )
        };

        if let Some(opened) = old_session.as_ref() {
            opened.session.mark_closing("reconfigure");
        }
        let closed = self.finish_retiring_session(factory.as_ref(), old_session.clone(), generation);
        if let Some(opened) = old_session.as_ref() {
            self.emit_closed(opened, "reconfigure");
        }
        let close_error = match closed {
            Ok(close_error) => close_error,
            Err(error) => {
                self.fail_foreground_rebuild(generation, error.clone())?;
                return Err(error);
            }
        };

        let candidate_error = match factory.open(&config) {
            Ok(session) => {
                return self.install_session(
                    session,
                    config,
                    TransportEvent::SessionRebuilt,
                    generation,
                    Some(Announce::Reconfigure("reconfigure")),
                );
            }
            Err(error) => error,
        };

        validate_rebuild(&self.shared.inner.lock_poison(), generation)?;
        let fallback_error = match factory.open(&old_config) {
            Ok(session) => {
                self.install_session(
                    session,
                    old_config,
                    TransportEvent::SessionRebuilt,
                    generation,
                    Some(Announce::Reconfigure("reconfigure-restored")),
                )?;
                return Err(candidate_error);
            }
            Err(error) => error,
        };
        let mut message =
            format!("requested open: {candidate_error}; fallback open: {fallback_error}");
        if let Some(error) = close_error {
            message.push_str(&format!("; old close: {error}"));
        }
        let error = TransportError::Native(format!("session rebuild failed ({message})"));
        let mut inner = self.shared.inner.lock_poison();
        validate_rebuild(&inner, generation)?;
        inner.state = SessionState::Degraded;
        inner.recovery_attempts = 0;
        inner.recovery_last_error = Some(short_error(&error));
        inner.finish_foreground_rebuild(Err(unavailable()));
        drop(inner);
        self.start_recovery_worker();
        Err(error)
    }

    pub fn recover(&self) -> TransportResult<()> {
        let result = self.recover_once(false);
        if result.is_err() {
            self.start_recovery_worker();
        }
        result
    }

    fn recover_once(&self, background: bool) -> TransportResult<()> {
        let _attempt;
        let (factory, config, old_session, generation) = {
            let mut inner = self.shared.inner.lock_poison();
            if matches!(inner.state, SessionState::Closed | SessionState::Closing) {
                return Err(TransportError::Closed);
            }
            if inner.foreground_rebuild.is_some() {
                return Err(unavailable());
            }
            if background && inner.state != SessionState::Degraded {
                return Ok(());
            }
            if inner.draining_for_reconfigure
                || (inner.state == SessionState::Rebuilding && inner.retiring_session.is_some())
            {
                return Err(unavailable());
            }
            inner.enter_rebuilding();
            _attempt = self.shared.rebuild.begin();
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.retire_session(),
                inner.generation,
            )
        };

        let session = match self
            .finish_retiring_session(factory.as_ref(), old_session, generation)
            .and_then(|_| factory.open(&config))
        {
            Ok(session) => session,
            Err(error) => {
                let mut inner = self.shared.inner.lock_poison();
                validate_rebuild(&inner, generation)?;
                if inner.foreground_rebuild.is_none() {
                    inner.state = SessionState::Degraded;
                    inner.recovery_attempts = inner.recovery_attempts.saturating_add(1);
                    inner.recovery_last_error = Some(short_error(&error));
                }
                return Err(error);
            }
        };
        self.install_session(
            session,
            config,
            TransportEvent::SessionReopened,
            generation,
            Some(Announce::Recovery),
        )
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

    /// Replace the sink for later events only. Nothing is replayed: the hub
    /// had its sink before the first session opened.
    /// One sink for every event of the transport, changed as a queue entry.
    pub fn set_event_sink(&self, sink: EventSink) {
        self.shared.diagnostics.set_sink(sink);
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
        self.shared.inner.lock_poison()
            .session
            .as_ref()
            .map(|opened| opened.session.query_status())
            .unwrap_or_default()
    }

    pub fn set_before_install_hook(&self, hook: Arc<dyn Fn() + Send + Sync>) {
        let mut inner = self.shared.inner.lock_poison();
        inner.before_install_hooks.clear();
        inner.before_install_hooks.push(hook);
    }

    fn start_recovery_worker(&self) {
        self.shared.recovery.start(&self.shared);
    }

    fn install_session(
        &self,
        session: Arc<dyn Session>,
        config: TransportConfig,
        event: TransportEvent,
        generation: u64,
        announce: Option<Announce>,
    ) -> TransportResult<()> {
        let opened = Opened::new(session);
        let mut inner = self.shared.inner.lock_poison();
        let mut permission = validate_rebuild(&inner, generation);
        let mut after_hooks = Vec::new();
        if permission.is_ok() {
            let before_hooks = inner.before_install_hooks.clone();
            after_hooks = inner.after_install_hooks.clone();
            if let Some(rebuild) = inner.foreground_rebuild.as_ref() {
                rebuild.mark_hooks();
            }
            drop(inner);
            for hook in before_hooks {
                hook();
            }
            inner = self.shared.inner.lock_poison();
            permission = validate_rebuild(&inner, generation);
        }
        if let Err(error) = permission {
            let factory = Arc::clone(&inner.factory);
            drop(inner);
            let reason = match announce {
                Some(Announce::Reconfigure(_)) => "transport-close-during-reconfigure",
                _ => "recovery-race-close",
            };
            opened.session.mark_closing(reason);
            let closed = factory.close(
                Arc::clone(&opened.session),
                Some(close::SESSION_CLOSE_BUDGET),
            );
            if closed.is_ok() && matches!(announce, Some(Announce::Reconfigure(_))) {
                self.emit_closed(&opened, reason);
            }
            let mut inner = self.shared.inner.lock_poison();
            if error == TransportError::Closed {
                inner.recovery_last_error = Some("recovery-race-close".to_owned());
            }
            inner.finish_foreground_rebuild(Err(error.clone()));
            return Err(error);
        }
        self.shared
            .lock_wait_seconds
            .store(config.lock_wait_seconds.to_bits(), Ordering::Relaxed);
        let announced = config.clone();
        inner.config = config;
        after_hooks.retain(|hook| {
            inner
                .after_install_hooks
                .iter()
                .any(|current| Arc::ptr_eq(current, hook))
        });
        inner.replay_completion_hooks = after_hooks;
        self.finish_install(inner, opened, event, announced, announce);
        Ok(())
    }

    pub(crate) fn emit_closed(&self, opened: &Opened, reason: &str) {
        let zid = opened
            .session
            .zid()
            .unwrap_or_else(|| "unavailable".to_owned());
        self.shared
            .diagnostics
            .session_closed(&opened.closed, &zid, reason);
    }

    fn finish_install(
        &self,
        mut inner: TrackedGuard<'_, Inner>,
        opened: Opened,
        event: TransportEvent,
        announced: TransportConfig,
        announce: Option<Announce>,
    ) {
        inner.install_open_session(
            opened,
            event,
            announced,
            announce,
            &self.shared.diagnostics,
        );
        let needs_retry = inner.recovery_last_error.is_some();
        let hooks = inner.take_completed_replay_hooks();
        drop(inner);
        if needs_retry {
            self.start_recovery_worker();
        }
        for hook in hooks {
            hook();
        }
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
}

impl Clone for Opened {
    fn clone(&self) -> Self {
        Self {
            session: Arc::clone(&self.session),
            closed: std::sync::Arc::clone(&self.closed),
        }
    }
}

fn needs_recovery(inner: &Inner) -> bool {
    inner.state == SessionState::Degraded
        || (inner.state == SessionState::Open && inner.recovery_last_error.is_some())
}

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
        if state == SessionState::Degraded {
            let _ = owner.recover_once(true);
        } else {
            owner.retry_missing_declarations(generation);
        }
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

fn validate_rebuild(inner: &Inner, generation: u64) -> TransportResult<()> {
    if matches!(inner.state, SessionState::Closed | SessionState::Closing) {
        return Err(TransportError::Closed);
    }
    if inner.generation != generation {
        return Err(TransportError::Native(
            "transport rebuild superseded".to_owned(),
        ));
    }
    Ok(())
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
    }
    .to_owned()
}

fn short_error(error: &TransportError) -> String {
    error.to_string().chars().take(300).collect()
}

#[cfg(test)]
pub(crate) mod tests {
    use super::SessionOwner;
    use crate::{Session, SessionFactory, SessionState, TransportConfig, TransportResult};
    use std::sync::Arc;
    use std::thread;
    use std::time::Duration;

    struct TestSession;

    impl Session for TestSession {
        fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
            Ok(())
        }
    }

    pub(crate) struct TestFactory;

    impl SessionFactory for TestFactory {
        fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
            Ok(Arc::new(TestSession))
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
}

#[cfg(test)]
mod recovery_event_tests {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use super::tests::TestFactory;
    use super::*;
    use crate::TransportEvent;

    fn owner() -> (SessionOwner, Arc<Mutex<Vec<TransportEvent>>>) {
        let owner =
            SessionOwner::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink_seen = Arc::clone(&seen);
        owner.set_event_sink(Arc::new(move |event| {
            sink_seen.lock().unwrap().push(event);
        }));
        (owner, seen)
    }

    fn field(
        seen: &Arc<Mutex<Vec<TransportEvent>>>,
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

    fn flush(owner: &SessionOwner) {
        let diagnostics = Arc::clone(owner.diagnostics());
        diagnostics.stop(Instant::now() + Duration::from_secs(5));
    }

    #[test]
    fn recovery_emits_reopened_with_the_attempt_number() {
        let (owner, seen) = owner();
        owner.recover().unwrap();
        flush(&owner);
        assert_eq!(
            field(&seen, "zenoh.session.reopened", "attempts"),
            Some(crate::DiagnosticValue::Integer(1)),
            "a successful degraded recovery reports its attempt: {:?}",
            seen.lock().unwrap()
        );
        assert!(field(&seen, "zenoh.session.reopened", "zid").is_some());
    }

    #[test]
    fn a_failed_replay_emits_replay_failed_before_reopened() {
        let (owner, seen) = owner();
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
        flush(&owner);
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
        let names = seen
            .lock()
            .unwrap()
            .iter()
            .filter_map(|event| match event {
                TransportEvent::Diagnostic { name, .. } => Some(*name),
                _ => None,
            })
            .collect::<Vec<_>>();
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
}


#[cfg(test)]
mod second_round_tests {
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::recovery::tests::TestFactory;

    fn owner() -> (SessionOwner, Arc<Mutex<Vec<&'static str>>>) {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink_seen = Arc::clone(&seen);
        let diagnostics = crate::diagnostics::DiagnosticHub::new(Some(Arc::new(
            move |event| {
                if let TransportEvent::Diagnostic { name, .. } = event {
                    sink_seen.lock().unwrap().push(name);
                }
            },
        )))
        .unwrap();
        let owner = SessionOwner::with_factory_and_diagnostics(
            TransportConfig::default(),
            Arc::new(TestFactory),
            diagnostics,
        )
        .unwrap();
        (owner, seen)
    }

    fn stop(owner: &SessionOwner) {
        owner
            .diagnostics()
            .stop(Instant::now() + Duration::from_secs(5));
    }

    fn count(seen: &[&'static str], name: &str) -> usize {
        seen.iter().filter(|current| **current == name).count()
    }

    #[test]
    fn forty_reconfigures_report_forty_one_opens_and_forty_one_closes() {
        let (owner, seen) = owner();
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
        let (owner, seen) = owner();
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
        let (owner, seen) = owner();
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
        assert!(
            !seen.contains(&"zenoh.session.rebuilt"),
            "a cancelled installation reports no rebuilt: {seen:?}"
        );
    }

    #[test]
    fn a_before_install_hook_closing_through_another_lane_cancels_its_own_attempt() {
        let (owner, seen) = owner();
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
        assert!(
            !seen.contains(&"zenoh.session.rebuilt"),
            "a cancelled installation reports no rebuilt: {seen:?}"
        );
    }

    #[test]
    fn a_completion_hook_closing_through_another_lane_sees_the_install_events() {
        let (owner, seen) = owner();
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
}
