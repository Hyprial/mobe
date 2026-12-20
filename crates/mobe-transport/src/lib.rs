use std::fmt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub mod config;
pub mod diagnostics;
mod events;
mod keys;
mod lanes;
mod query;
pub mod recovery;
pub mod session;

pub use session::{Registration, Session, SessionFactory};

pub type TransportResult<T> = Result<T, TransportError>;

#[derive(Clone, Debug, PartialEq)]
pub struct TransportConfig {
    pub listen: Vec<String>,
    pub connect: Vec<String>,
    pub mode: String,
    pub lease_ms: u64,
    pub keep_alive: u32,
    pub connect_retry_initial_ms: u64,
    pub connect_retry_max_ms: u64,
    pub connect_retry_multiplier: f64,
    pub multicast_enabled: bool,
    pub gossip_enabled: bool,
    pub shared_memory: bool,
}

impl Default for TransportConfig {
    fn default() -> Self {
        Self {
            listen: Vec::new(),
            connect: Vec::new(),
            mode: "peer".to_owned(),
            lease_ms: 30_000,
            keep_alive: 4,
            connect_retry_initial_ms: 500,
            connect_retry_max_ms: 8_000,
            connect_retry_multiplier: 2.0,
            multicast_enabled: false,
            gossip_enabled: false,
            shared_memory: false,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SampleKind {
    Put,
    Delete,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TransportSample {
    pub key: String,
    pub payload: Vec<u8>,
    pub kind: SampleKind,
    pub generation: u64,
}

#[derive(Clone, Debug, Hash, PartialEq, Eq)]
pub enum TransportEvent {
    SessionOpened,
    SessionClosed,
    SessionRebuilt,
    SessionReopened,
    SessionReplayFailed,
    LinkEvent,
    MapPeerRemap,
    DiagnosticUnavailable,
    DiagnosticDropped,
    SubscriberOverflow,
    SubscriberCallbackFailed,
    QueryableOverflow,
    QueryableCallbackFailed,
    QueryableDropFailed,
    QueryableRetireFailed,
    LockWaitExceeded,
    PutSlow,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TransportError {
    Closed,
    Timeout,
    Overloaded,
    KeyRejected,
    ConfigInvalid(String),
    Native(String),
}

impl fmt::Display for TransportError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Closed => formatter.write_str("transport closed"),
            Self::Timeout => formatter.write_str("transport timeout"),
            Self::Overloaded => formatter.write_str("transport overloaded"),
            Self::KeyRejected => formatter.write_str("transport key rejected"),
            Self::ConfigInvalid(message) => {
                write!(formatter, "invalid transport config: {message}")
            }
            Self::Native(message) => write!(formatter, "native transport error: {message}"),
        }
    }
}

impl std::error::Error for TransportError {}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct LinkCounters {
    pub zenoh_link_delete: u64,
    pub map_peer_remap: u64,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct HealthSnapshot {
    pub state: SessionState,
    pub rebuilding_since_ms: Option<u64>,
    pub recovery_attempts: u32,
    pub recovery_last_error: Option<String>,
    pub generation: u64,
    pub counters: LinkCounters,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub enum SessionState {
    #[default]
    Closed,
    Open,
    Rebuilding,
    Degraded,
    Closing,
}

pub trait Sink: Send + Sync {
    fn send(&self, sample: TransportSample);
}

pub struct Transport {
    config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    session: Mutex<Option<Box<dyn Session>>>,
    closed: AtomicBool,
}

impl Transport {
    pub fn new(config: TransportConfig) -> Self {
        Self::with_factory(config, Arc::new(session::ZenohSessionFactory))
            .expect("the default transport configuration should open")
    }

    pub fn with_factory(
        config: TransportConfig,
        factory: Arc<dyn SessionFactory>,
    ) -> TransportResult<Self> {
        config.validate()?;
        let session = factory.open(&config)?;
        Ok(Self {
            config,
            factory,
            session: Mutex::new(Some(session)),
            closed: AtomicBool::new(false),
        })
    }

    pub fn config(&self) -> &TransportConfig {
        &self.config
    }

    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        if self.closed.load(Ordering::Acquire) {
            return Ok(());
        }
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        let Some(session) = session.take() else {
            self.closed.store(true, Ordering::Release);
            return Ok(());
        };
        let result = self.factory.close(session, deadline);
        if result.is_ok() {
            self.closed.store(true, Ordering::Release);
        }
        result
    }

    pub fn put(&self, key_expr: &str, payload: &[u8]) -> TransportResult<()> {
        keys::validate_key(key_expr, keys::Operation::Put)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .put(key_expr, payload)
    }

    pub fn get(
        &self,
        key_expr: &str,
        timeout: Duration,
        errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::Get)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .get(key_expr, timeout, all_replies, errors)
    }

    pub fn query(
        &self,
        key_expr: &str,
        payload: &[u8],
        timeout: Duration,
        errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::Query)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session.as_mut().ok_or(TransportError::Closed)?.query(
            key_expr,
            payload,
            timeout,
            all_replies,
            errors,
        )
    }

    pub fn get_liveliness(
        &self,
        key_expr: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::GetLiveliness)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .get_liveliness(key_expr, timeout)
    }

    pub fn subscribe(
        &self,
        key_expr: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::Subscribe)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .subscribe(key_expr, sink, generation)
    }

    pub fn declare_queryable(
        &self,
        key_expr: &str,
        handler: QueryableHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::Queryable)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .declare_queryable(key_expr, handler, generation)
    }

    pub fn declare_query_handler(
        &self,
        key_expr: &str,
        handler: QueryHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::QueryHandler)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .declare_query_handler(key_expr, handler, generation)
    }

    pub fn declare_liveliness(&self, key: &str, generation: u64) -> TransportResult<Registration> {
        keys::validate_key(key, keys::Operation::DeclareLiveliness)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .declare_liveliness(key, generation)
    }

    pub fn observe_liveliness(
        &self,
        key_expr: &str,
        sink: Arc<dyn Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::ObserveLiveliness)?;
        self.ensure_open()?;
        let mut session = self
            .session
            .lock()
            .map_err(|_| TransportError::Native("session lock poisoned".to_owned()))?;
        session
            .as_mut()
            .ok_or(TransportError::Closed)?
            .observe_liveliness(key_expr, sink, history, generation)
    }

    pub fn callback_overflow_count(&self) -> u64 {
        self.session
            .lock()
            .ok()
            .and_then(|session| {
                session
                    .as_ref()
                    .map(|session| session.callback_overflow_count())
            })
            .unwrap_or(0)
    }

    pub fn event_count(&self, event: TransportEvent) -> usize {
        self.session
            .lock()
            .ok()
            .and_then(|session| session.as_ref().map(|session| session.event_count(event)))
            .unwrap_or(0)
    }

    pub fn health(&self) -> HealthSnapshot {
        HealthSnapshot {
            state: if self.closed.load(Ordering::Acquire) {
                SessionState::Closed
            } else {
                SessionState::Open
            },
            ..HealthSnapshot::default()
        }
    }

    fn ensure_open(&self) -> TransportResult<()> {
        if self.closed.load(Ordering::Acquire) {
            Err(TransportError::Closed)
        } else {
            Ok(())
        }
    }

    pub fn session_factory(&self) -> &Arc<dyn SessionFactory> {
        &self.factory
    }
}

pub type QueryableHandler = Box<dyn Fn(&str) -> TransportResult<Option<Vec<u8>>> + Send + Sync>;
pub type QueryHandler =
    Box<dyn Fn(&str, Option<&[u8]>) -> TransportResult<Vec<(String, Vec<u8>)>> + Send + Sync>;
