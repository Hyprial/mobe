use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::{
    HealthSnapshot, Session, SessionFactory, SessionState, Sink, TransportConfig, TransportError,
    TransportEvent, TransportResult, TransportSample,
};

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
        if lock_poison(&shared.inner).state != SessionState::Degraded
            || self.active.swap(true, Ordering::AcqRel)
        {
            return;
        }
        if let Some(previous) = handle.take() {
            let _ = previous.join();
        }
        self.cancelled.store(false, Ordering::Release);
        let weak_shared = Arc::downgrade(shared);
        let control = Arc::clone(self);
        *handle = Some(thread::spawn(move || {
            run_recovery(weak_shared, Arc::clone(&control));
            control.active.store(false, Ordering::Release);
        }));
    }

    fn cancel_and_join(&self, end: Instant) -> TransportResult<bool> {
        self.cancelled.store(true, Ordering::Release);
        let mut waited = false;
        loop {
            let mut handle = lock_poison(&self.handle);
            match handle.as_ref() {
                None => return Ok(waited),
                Some(worker) if worker.is_finished() => {
                    let _ = handle.take().unwrap().join();
                    return Ok(true);
                }
                Some(_) => {}
            }
            drop(handle);
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(TransportError::Timeout);
            }
            waited = true;
            thread::sleep(remaining.min(Duration::from_millis(1)));
        }
    }
}

type ReplayDeclaration =
    Arc<dyn Fn(&mut dyn Session) -> TransportResult<crate::Registration> + Send + Sync>;

pub type EventSink = Arc<dyn Fn(TransportEvent) + Send + Sync>;

struct Declaration {
    id: u64,
    replay: ReplayDeclaration,
    registration: Option<crate::Registration>,
}

struct Inner {
    config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    session: Option<Box<dyn Session>>,
    state: SessionState,
    generation: u64,
    recovery_attempts: u32,
    recovery_last_error: Option<String>,
    active_queries: usize,
    declarations: Vec<Declaration>,
    events: Vec<TransportEvent>,
    before_install_hooks: Vec<Arc<dyn Fn() + Send + Sync>>,
    after_install_hooks: Vec<Arc<dyn Fn() + Send + Sync>>,
    event_sink: Option<EventSink>,
    endpoint_peers: Vec<(String, String)>,
    link_counters: crate::LinkCounters,
    next_declaration_id: u64,
}

struct Shared {
    inner: Mutex<Inner>,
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
        let session = factory.open(&config)?;
        Ok(Self {
            shared: Arc::new(Shared {
                inner: Mutex::new(Inner {
                    config,
                    factory,
                    session: Some(session),
                    state: SessionState::Open,
                    generation: 1,
                    recovery_attempts: 0,
                    recovery_last_error: None,
                    active_queries: 0,
                    declarations: Vec::new(),
                    events: vec![TransportEvent::SessionOpened],
                    before_install_hooks: Vec::new(),
                    after_install_hooks: Vec::new(),
                    event_sink: None,
                    endpoint_peers: Vec::new(),
                    link_counters: crate::LinkCounters::default(),
                    next_declaration_id: 1,
                }),
                query_changed: Condvar::new(),
                recovery: Arc::new(RecoveryControl::new(clock)),
            }),
        })
    }

    pub fn config(&self) -> TransportConfig {
        lock_poison(&self.shared.inner).config.clone()
    }

    pub fn health(&self) -> HealthSnapshot {
        let mut inner = lock_poison(&self.shared.inner);
        if let Some(session) = inner.session.as_ref() {
            inner.link_counters = session.link_diagnostic_counters();
        }
        HealthSnapshot {
            state: inner.state.clone(),
            recovery_attempts: inner.recovery_attempts,
            recovery_last_error: inner.recovery_last_error.clone(),
            generation: inner.generation,
            counters: inner.link_counters.clone(),
            ..HealthSnapshot::default()
        }
    }

    pub fn event_count(&self, event: TransportEvent) -> usize {
        let inner = lock_poison(&self.shared.inner);
        let recorded = inner
            .events
            .iter()
            .filter(|current| **current == event)
            .count();
        recorded
            + inner
                .session
                .as_ref()
                .map(|session| session.event_count(event))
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
        lock_poison(&self.shared.inner).session.is_some()
    }

    pub fn accept_query(&self) -> QueryGuard {
        let mut inner = lock_poison(&self.shared.inner);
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

    fn register_declaration(&self, replay: ReplayDeclaration) -> TransportResult<u64> {
        let mut inner = lock_poison(&self.shared.inner);
        ensure_accepting(&inner)?;
        let session = inner.session.as_mut().ok_or(TransportError::Closed)?;
        let registration = replay(session.as_mut())?;
        let id = inner.next_declaration_id;
        inner.next_declaration_id += 1;
        inner.declarations.push(Declaration {
            id,
            replay,
            registration: Some(registration),
        });
        Ok(id)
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
            let mut inner = lock_poison(&self.shared.inner);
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
        let inner = lock_poison(&self.shared.inner);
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

    pub fn put(&self, key: &str, payload: &[u8]) -> TransportResult<()> {
        let mut inner = lock_poison(&self.shared.inner);
        ensure_accepting(&inner)?;
        let session = inner.session.as_mut().ok_or(TransportError::Closed)?;
        match session.put(key, payload) {
            Ok(()) => Ok(()),
            Err(error) if is_session_closed(&error) => {
                reopen_locked(&mut inner)?;
                inner
                    .session
                    .as_mut()
                    .ok_or(TransportError::Closed)?
                    .put(key, payload)
            }
            Err(error) => Err(error),
        }
    }

    pub fn get(
        &self,
        key: &str,
        timeout: Duration,
        errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        let mut inner = lock_poison(&self.shared.inner);
        ensure_accepting(&inner)?;
        let generation = inner.generation;
        let samples = inner.session.as_mut().ok_or(TransportError::Closed)?.get(
            key,
            timeout,
            all_replies,
            errors,
        )?;
        Ok(tag_samples(samples, generation))
    }

    pub fn query(
        &self,
        key: &str,
        payload: &[u8],
        timeout: Duration,
        errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        let mut inner = lock_poison(&self.shared.inner);
        ensure_accepting(&inner)?;
        let generation = inner.generation;
        let samples = inner
            .session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .query(key, payload, timeout, all_replies, errors)?;
        Ok(tag_samples(samples, generation))
    }

    pub fn get_liveliness(
        &self,
        key: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        let mut inner = lock_poison(&self.shared.inner);
        ensure_accepting(&inner)?;
        let generation = inner.generation;
        let samples = inner
            .session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .get_liveliness(key, timeout)?;
        Ok(tag_samples(samples, generation))
    }

    pub fn reconfigure(&self, config: TransportConfig) -> TransportResult<()> {
        let (factory, old_config, old_session, generation) = {
            let mut inner = lock_poison(&self.shared.inner);
            ensure_accepting(&inner)?;
            inner.state = SessionState::Rebuilding;
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.session.take(),
                inner.generation,
            )
        };

        if let Some(session) = old_session {
            let _ = factory.close(session, Some(Duration::from_secs(5)));
        }

        let candidate_error = match factory.open(&config) {
            Ok(session) => {
                return self.install_session(
                    session,
                    config,
                    TransportEvent::SessionRebuilt,
                    generation,
                );
            }
            Err(error) => error,
        };

        validate_rebuild(&lock_poison(&self.shared.inner), generation)?;
        match factory.open(&old_config) {
            Ok(session) => {
                self.install_session(
                    session,
                    old_config,
                    TransportEvent::SessionRebuilt,
                    generation,
                )?;
            }
            Err(fallback_error) => {
                let mut inner = lock_poison(&self.shared.inner);
                validate_rebuild(&inner, generation)?;
                inner.state = SessionState::Degraded;
                inner.recovery_attempts = 0;
                inner.recovery_last_error = Some(short_error(&fallback_error));
                drop(inner);
                self.start_recovery_worker();
            }
        }
        Err(candidate_error)
    }

    pub fn recover(&self) -> TransportResult<()> {
        let result = self.recover_once(false);
        if result.is_err() {
            self.start_recovery_worker();
        }
        result
    }

    fn recover_once(&self, background: bool) -> TransportResult<()> {
        let (factory, config, old_session, generation) = {
            let mut inner = lock_poison(&self.shared.inner);
            if matches!(inner.state, SessionState::Closed | SessionState::Closing) {
                return Err(TransportError::Closed);
            }
            if background && inner.state != SessionState::Degraded {
                return Ok(());
            }
            inner.state = SessionState::Rebuilding;
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.session.take(),
                inner.generation,
            )
        };

        if let Some(session) = old_session {
            let _ = factory.close(session, Some(Duration::from_secs(5)));
        }
        let session = match factory.open(&config) {
            Ok(session) => session,
            Err(error) => {
                let mut inner = lock_poison(&self.shared.inner);
                validate_rebuild(&inner, generation)?;
                inner.state = SessionState::Degraded;
                inner.recovery_attempts = inner.recovery_attempts.saturating_add(1);
                inner.recovery_last_error = Some(short_error(&error));
                return Err(error);
            }
        };
        self.install_session(session, config, TransportEvent::SessionReopened, generation)
    }

    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let budget = deadline.unwrap_or(Duration::from_secs(5));
        let end = Instant::now() + budget;
        {
            let mut inner = lock_poison(&self.shared.inner);
            if inner.state == SessionState::Closed {
                return Ok(());
            }
            inner.state = SessionState::Closing;
        }
        let joined_recovery = self.shared.recovery.cancel_and_join(end)?;
        let mut inner = lock_poison(&self.shared.inner);
        if inner.state == SessionState::Closed {
            return Ok(());
        }
        let drain_queries = inner.active_queries > 0;
        while inner.active_queries > 0 {
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(TransportError::Timeout);
            }
            let (next, result) = self
                .shared
                .query_changed
                .wait_timeout(inner, remaining)
                .unwrap_or_else(PoisonError::into_inner);
            inner = next;
            if result.timed_out() && inner.active_queries > 0 {
                return Err(TransportError::Timeout);
            }
        }
        let remaining = end.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(TransportError::Timeout);
        }
        let session_deadline = if drain_queries || joined_recovery {
            Some(remaining)
        } else {
            deadline
        };
        let mut session = match inner.session.take() {
            Some(session) => session,
            None => {
                inner.state = SessionState::Closed;
                if !inner.events.contains(&TransportEvent::SessionClosed) {
                    inner.events.push(TransportEvent::SessionClosed);
                }
                return Ok(());
            }
        };
        match session.close(session_deadline) {
            Ok(()) => {
                inner.state = SessionState::Closed;
                if !inner.events.contains(&TransportEvent::SessionClosed) {
                    inner.events.push(TransportEvent::SessionClosed);
                }
                Ok(())
            }
            Err(error) => {
                inner.session = Some(session);
                inner.state = SessionState::Closing;
                Err(error)
            }
        }
    }

    pub fn on_rebuild(&self, hook: Arc<dyn Fn() + Send + Sync>) -> crate::Registration {
        let mut inner = lock_poison(&self.shared.inner);
        inner.before_install_hooks.push(Arc::clone(&hook));
        let owner = self.clone();
        crate::Registration::with_close_action(move || {
            let mut inner = lock_poison(&owner.shared.inner);
            inner
                .before_install_hooks
                .retain(|current| !Arc::ptr_eq(current, &hook));
        })
    }

    pub fn on_rebuild_complete(&self, hook: Arc<dyn Fn() + Send + Sync>) -> crate::Registration {
        let mut inner = lock_poison(&self.shared.inner);
        inner.after_install_hooks.push(Arc::clone(&hook));
        let owner = self.clone();
        crate::Registration::with_close_action(move || {
            let mut inner = lock_poison(&owner.shared.inner);
            inner
                .after_install_hooks
                .retain(|current| !Arc::ptr_eq(current, &hook));
        })
    }

    pub fn set_event_sink(&self, sink: EventSink) {
        let mut inner = lock_poison(&self.shared.inner);
        inner.event_sink = Some(Arc::clone(&sink));
        if let Some(session) = inner.session.as_mut() {
            session.set_event_sink(sink);
        }
    }

    pub fn set_endpoint_peers(&self, peers: Vec<(String, String)>) {
        let mut inner = lock_poison(&self.shared.inner);
        inner.endpoint_peers = peers.clone();
        if let Some(session) = inner.session.as_mut() {
            session.set_endpoint_peers(peers);
            inner.link_counters = session.link_diagnostic_counters();
        }
    }

    pub fn link_diagnostic_counters(&self) -> crate::LinkCounters {
        let mut inner = lock_poison(&self.shared.inner);
        if let Some(session) = inner.session.as_ref() {
            inner.link_counters = session.link_diagnostic_counters();
        }
        inner.link_counters.clone()
    }

    pub fn callback_overflow_count(&self) -> u64 {
        lock_poison(&self.shared.inner)
            .session
            .as_ref()
            .map(|session| session.callback_overflow_count())
            .unwrap_or(0)
    }

    pub fn query_status(&self) -> Vec<(usize, usize)> {
        lock_poison(&self.shared.inner)
            .session
            .as_ref()
            .map(|session| session.query_status())
            .unwrap_or_default()
    }

    pub fn set_before_install_hook(&self, hook: Arc<dyn Fn() + Send + Sync>) {
        let mut inner = lock_poison(&self.shared.inner);
        inner.before_install_hooks.clear();
        inner.before_install_hooks.push(hook);
    }

    fn start_recovery_worker(&self) {
        self.shared.recovery.start(&self.shared);
    }

    fn install_session(
        &self,
        mut session: Box<dyn Session>,
        config: TransportConfig,
        event: TransportEvent,
        generation: u64,
    ) -> TransportResult<()> {
        let mut inner = lock_poison(&self.shared.inner);
        let mut permission = validate_rebuild(&inner, generation);
        let mut after_hooks = Vec::new();
        if permission.is_ok() {
            let before_hooks = inner.before_install_hooks.clone();
            after_hooks = inner.after_install_hooks.clone();
            drop(inner);
            for hook in before_hooks {
                hook();
            }
            inner = lock_poison(&self.shared.inner);
            permission = validate_rebuild(&inner, generation);
        }
        if let Err(error) = permission {
            let factory = Arc::clone(&inner.factory);
            drop(inner);
            let _ = factory.close(session, Some(Duration::from_secs(5)));
            if error == TransportError::Closed {
                lock_poison(&self.shared.inner).recovery_last_error =
                    Some("recovery-race-close".to_owned());
            }
            return Err(error);
        }
        if let Some(sink) = inner.event_sink.clone() {
            session.set_event_sink(sink);
        }
        if !inner.endpoint_peers.is_empty() {
            session.set_endpoint_peers(inner.endpoint_peers.clone());
        }
        for declaration in &mut inner.declarations {
            if let Some(mut registration) = declaration.registration.take() {
                registration.disarm();
            }
            match (declaration.replay)(session.as_mut()) {
                Ok(registration) => declaration.registration = Some(registration),
                Err(error) => {
                    inner.session = Some(session);
                    inner.config = config;
                    inner.state = SessionState::Open;
                    inner.generation += 1;
                    inner.events.push(TransportEvent::SessionReplayFailed);
                    inner.recovery_last_error = Some(short_error(&error));
                    inner.events.push(event);
                    return Ok(());
                }
            }
        }
        inner.session = Some(session);
        inner.config = config;
        inner.state = SessionState::Open;
        inner.generation += 1;
        inner.recovery_attempts = 0;
        inner.recovery_last_error = None;
        inner.events.push(event);
        drop(inner);
        for hook in after_hooks {
            hook();
        }
        Ok(())
    }
}

impl Drop for QueryGuard {
    fn drop(&mut self) {
        let mut inner = lock_poison(&self.shared.inner);
        inner.active_queries = inner.active_queries.saturating_sub(1);
        self.shared.query_changed.notify_all();
    }
}

fn run_recovery(weak_shared: Weak<Shared>, control: Arc<RecoveryControl>) {
    let owner = match weak_shared.upgrade() {
        Some(shared) => SessionOwner { shared },
        None => return,
    };
    loop {
        if control.cancelled.load(Ordering::Acquire) {
            return;
        }
        let attempt = {
            let inner = lock_poison(&owner.shared.inner);
            if inner.state != SessionState::Degraded {
                return;
            }
            inner.recovery_attempts
        };
        let delay = recovery_backoff(attempt);
        if !control.clock.wait(delay, &control.cancelled) {
            return;
        }
        if control.cancelled.load(Ordering::Acquire) {
            return;
        }
        match owner.recover_once(true) {
            Ok(()) | Err(TransportError::Closed) => return,
            Err(_) => {}
        }
    }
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
        SessionState::Rebuilding | SessionState::Degraded => {
            Err(TransportError::Native("transport unavailable".to_owned()))
        }
    }
}

fn tag_samples(mut samples: Vec<TransportSample>, generation: u64) -> Vec<TransportSample> {
    for sample in &mut samples {
        sample.generation = generation;
    }
    samples
}

fn is_session_closed(error: &TransportError) -> bool {
    matches!(error, TransportError::Native(message) if message.contains("session closed"))
}

fn short_error(error: &TransportError) -> String {
    error.to_string().chars().take(300).collect()
}

#[cfg(test)]
mod tests {
    use super::SessionOwner;
    use crate::{Session, SessionFactory, SessionState, TransportConfig, TransportResult};
    use std::sync::Arc;
    use std::thread;
    use std::time::Duration;

    struct TestSession;

    impl Session for TestSession {
        fn close(&mut self, _deadline: Option<Duration>) -> TransportResult<()> {
            Ok(())
        }
    }

    struct TestFactory;

    impl SessionFactory for TestFactory {
        fn open(&self, _config: &TransportConfig) -> TransportResult<Box<dyn Session>> {
            Ok(Box::new(TestSession))
        }

        fn close(
            &self,
            mut session: Box<dyn Session>,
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

fn reopen_locked(inner: &mut Inner) -> TransportResult<()> {
    let old_session = inner.session.take().ok_or(TransportError::Closed)?;
    let _ = inner
        .factory
        .close(old_session, Some(Duration::from_secs(5)));
    let mut session = match inner.factory.open(&inner.config) {
        Ok(session) => session,
        Err(error) => {
            inner.state = SessionState::Degraded;
            inner.recovery_last_error = Some(short_error(&error));
            return Err(error);
        }
    };
    if let Some(sink) = inner.event_sink.clone() {
        session.set_event_sink(sink);
    }
    if !inner.endpoint_peers.is_empty() {
        session.set_endpoint_peers(inner.endpoint_peers.clone());
    }
    for declaration in &mut inner.declarations {
        if let Some(mut registration) = declaration.registration.take() {
            registration.disarm();
        }
        match (declaration.replay)(session.as_mut()) {
            Ok(registration) => declaration.registration = Some(registration),
            Err(error) => {
                inner.session = Some(session);
                inner.state = SessionState::Open;
                inner.generation += 1;
                inner.events.push(TransportEvent::SessionReplayFailed);
                inner.recovery_last_error = Some(short_error(&error));
                return Ok(());
            }
        }
    }
    inner.session = Some(session);
    inner.state = SessionState::Open;
    inner.generation += 1;
    inner.recovery_attempts = 0;
    inner.recovery_last_error = None;
    inner.events.push(TransportEvent::SessionReopened);
    Ok(())
}
