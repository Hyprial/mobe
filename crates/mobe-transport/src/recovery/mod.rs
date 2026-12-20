use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use crate::{
    HealthSnapshot, Session, SessionFactory, SessionState, Sink, TransportConfig, TransportError,
    TransportEvent, TransportResult, TransportSample,
};

struct Declaration {
    key: String,
    generation: u64,
}

struct Inner {
    config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    session: Option<Box<dyn Session>>,
    state: SessionState,
    generation: u64,
    recovery_last_error: Option<String>,
    active_queries: usize,
    declarations: Vec<Declaration>,
    events: Vec<TransportEvent>,
    before_install_hook: Option<Arc<dyn Fn() + Send + Sync>>,
}

struct Shared {
    inner: Mutex<Inner>,
    query_changed: Condvar,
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
        let session = factory.open(&config)?;
        Ok(Self {
            shared: Arc::new(Shared {
                inner: Mutex::new(Inner {
                    config,
                    factory,
                    session: Some(session),
                    state: SessionState::Open,
                    generation: 1,
                    recovery_last_error: None,
                    active_queries: 0,
                    declarations: Vec::new(),
                    events: vec![TransportEvent::SessionOpened],
                    before_install_hook: None,
                }),
                query_changed: Condvar::new(),
            }),
        })
    }

    pub fn config(&self) -> TransportConfig {
        self.shared.inner.lock().unwrap().config.clone()
    }

    pub fn health(&self) -> HealthSnapshot {
        let inner = self.shared.inner.lock().unwrap();
        HealthSnapshot {
            state: inner.state.clone(),
            recovery_last_error: inner.recovery_last_error.clone(),
            generation: inner.generation,
            ..HealthSnapshot::default()
        }
    }

    pub fn event_count(&self, event: TransportEvent) -> usize {
        self.shared
            .inner
            .lock()
            .unwrap()
            .events
            .iter()
            .filter(|current| **current == event)
            .count()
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
        self.shared.inner.lock().unwrap().session.is_some()
    }

    pub fn accept_query(&self) -> QueryGuard {
        let mut inner = self.shared.inner.lock().unwrap();
        inner.active_queries += 1;
        QueryGuard {
            shared: Arc::clone(&self.shared),
        }
    }

    pub fn declare(&self, key: &str, generation: u64) -> TransportResult<()> {
        let mut inner = self.shared.inner.lock().unwrap();
        ensure_accepting(&inner)?;
        let session = inner.session.as_mut().ok_or(TransportError::Closed)?;
        session.declare(key, generation)?;
        inner.declarations.push(Declaration {
            key: key.to_owned(),
            generation,
        });
        Ok(())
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

    pub fn dispatch_sample(
        &self,
        subscription: &Subscription,
        sample: TransportSample,
    ) -> TransportResult<()> {
        let inner = self.shared.inner.lock().unwrap();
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
        let mut inner = self.shared.inner.lock().unwrap();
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

    pub fn reconfigure(&self, config: TransportConfig) -> TransportResult<()> {
        let (factory, old_config, old_session) = {
            let mut inner = self.shared.inner.lock().unwrap();
            ensure_accepting(&inner)?;
            inner.state = SessionState::Rebuilding;
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.session.take(),
            )
        };

        if let Some(session) = old_session {
            let _ = factory.close(session, Some(Duration::from_secs(5)));
        }

        let candidate_error = match factory.open(&config) {
            Ok(session) => {
                if self.install_rebuilt_session(
                    session,
                    config.clone(),
                    TransportEvent::SessionRebuilt,
                ) {
                    return Ok(());
                }
                return Err(TransportError::Closed);
            }
            Err(error) => error,
        };

        match factory.open(&old_config) {
            Ok(session) => {
                if self.install_rebuilt_session(session, old_config, TransportEvent::SessionRebuilt)
                {
                    return Err(candidate_error);
                }
                Err(TransportError::Closed)
            }
            Err(fallback_error) => {
                let mut inner = self.shared.inner.lock().unwrap();
                inner.session = None;
                inner.state = SessionState::Degraded;
                inner.recovery_last_error = Some(short_error(&fallback_error));
                Err(candidate_error)
            }
        }
    }

    pub fn recover(&self) -> TransportResult<()> {
        let (factory, config, old_session) = {
            let mut inner = self.shared.inner.lock().unwrap();
            if inner.state == SessionState::Closed || inner.state == SessionState::Closing {
                return Err(TransportError::Closed);
            }
            inner.state = SessionState::Rebuilding;
            (
                Arc::clone(&inner.factory),
                inner.config.clone(),
                inner.session.take(),
            )
        };

        if let Some(session) = old_session {
            let _ = factory.close(session, Some(Duration::from_secs(5)));
        }
        let session = match factory.open(&config) {
            Ok(session) => session,
            Err(error) => {
                let mut inner = self.shared.inner.lock().unwrap();
                inner.session = None;
                inner.state = SessionState::Degraded;
                inner.recovery_last_error = Some(short_error(&error));
                return Err(error);
            }
        };
        let hook = self
            .shared
            .inner
            .lock()
            .unwrap()
            .before_install_hook
            .clone();
        if let Some(hook) = hook {
            hook();
        }
        {
            let inner = self.shared.inner.lock().unwrap();
            if inner.state == SessionState::Closed || inner.state == SessionState::Closing {
                drop(inner);
                let _ = factory.close(session, Some(Duration::from_secs(5)));
                let mut inner = self.shared.inner.lock().unwrap();
                inner.recovery_last_error = Some("recovery-race-close".to_owned());
                return Ok(());
            }
        }
        self.install_session(session, config, TransportEvent::SessionReopened)
    }

    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let budget = deadline.unwrap_or(Duration::from_secs(5));
        let end = Instant::now() + budget;
        let mut inner = self.shared.inner.lock().unwrap();
        if inner.state == SessionState::Closed {
            return Ok(());
        }
        inner.state = SessionState::Closing;
        while inner.active_queries > 0 {
            let remaining = end.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err(TransportError::Timeout);
            }
            let (next, result) = self
                .shared
                .query_changed
                .wait_timeout(inner, remaining)
                .unwrap();
            inner = next;
            if result.timed_out() && inner.active_queries > 0 {
                return Err(TransportError::Timeout);
            }
        }
        let remaining = end.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(TransportError::Timeout);
        }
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
        match session.close(Some(remaining)) {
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

    pub fn set_before_install_hook(&self, hook: Arc<dyn Fn() + Send + Sync>) {
        self.shared.inner.lock().unwrap().before_install_hook = Some(hook);
    }

    fn install_rebuilt_session(
        &self,
        session: Box<dyn Session>,
        config: TransportConfig,
        event: TransportEvent,
    ) -> bool {
        match self.install_session(session, config, event) {
            Ok(()) => true,
            Err(TransportError::Closed) => false,
            Err(_) => true,
        }
    }

    fn install_session(
        &self,
        mut session: Box<dyn Session>,
        config: TransportConfig,
        event: TransportEvent,
    ) -> TransportResult<()> {
        let mut inner = self.shared.inner.lock().unwrap();
        if inner.state == SessionState::Closed || inner.state == SessionState::Closing {
            drop(inner);
            let _ = session.close(Some(Duration::from_secs(5)));
            let mut inner = self.shared.inner.lock().unwrap();
            inner.recovery_last_error = Some("recovery-race-close".to_owned());
            return Err(TransportError::Closed);
        }
        for declaration in &inner.declarations {
            if let Err(error) = session.declare(&declaration.key, declaration.generation) {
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
        inner.session = Some(session);
        inner.config = config;
        inner.state = SessionState::Open;
        inner.generation += 1;
        inner.recovery_last_error = None;
        inner.events.push(event);
        Ok(())
    }
}

impl Drop for QueryGuard {
    fn drop(&mut self) {
        let mut inner = self.shared.inner.lock().unwrap();
        inner.active_queries = inner.active_queries.saturating_sub(1);
        self.shared.query_changed.notify_all();
    }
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

fn is_session_closed(error: &TransportError) -> bool {
    matches!(error, TransportError::Native(message) if message.contains("session closed"))
}

fn short_error(error: &TransportError) -> String {
    error.to_string().chars().take(300).collect()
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
    for declaration in &inner.declarations {
        if let Err(error) = session.declare(&declaration.key, declaration.generation) {
            inner.session = Some(session);
            inner.state = SessionState::Open;
            inner.generation += 1;
            inner.events.push(TransportEvent::SessionReplayFailed);
            inner.recovery_last_error = Some(short_error(&error));
            return Ok(());
        }
    }
    inner.session = Some(session);
    inner.state = SessionState::Open;
    inner.generation += 1;
    inner.events.push(TransportEvent::SessionReopened);
    Ok(())
}
