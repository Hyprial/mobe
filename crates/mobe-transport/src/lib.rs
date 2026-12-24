use std::fmt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub mod config;
mod deadline;
pub mod diagnostics;
mod events;
mod keys;
mod lanes;
mod query;
pub mod recovery;
pub mod session;

pub use recovery::EventSink;
pub use session::{Registration, Session, SessionFactory};

pub type TransportResult<T> = Result<T, TransportError>;

/// The locked Zenoh release version, without the Git build suffix.
pub fn zenoh_version() -> &'static str {
    zenoh::GIT_VERSION
        .strip_prefix('v')
        .and_then(|build| build.split_once('-'))
        .map(|(version, _)| version)
        .expect("Zenoh GIT_VERSION must contain a release version and build suffix")
}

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
    pub lock_wait_seconds: f64,
    pub put_slow_seconds: f64,
    pub callback_queue_capacity: usize,
    pub query_queue_capacity: usize,
}

impl PartialEq<&TransportConfig> for TransportConfig {
    fn eq(&self, other: &&TransportConfig) -> bool {
        self == *other
    }
}

impl TransportConfig {
    pub const DEFAULT_LEASE_MS: u64 = 30_000;
    pub const DEFAULT_CONNECT_RETRY_MAX_MS: u64 = 8_000;
    pub const DEFAULT_LOCK_WAIT_SECONDS: f64 = 30.0;
    pub const DEFAULT_PUT_SLOW_SECONDS: f64 = 5.0;
    pub const DEFAULT_CALLBACK_QUEUE_CAPACITY: usize = 4096;
    pub const DEFAULT_QUERY_QUEUE_CAPACITY: usize = 512;
}

impl Default for TransportConfig {
    fn default() -> Self {
        Self {
            listen: Vec::new(),
            connect: Vec::new(),
            mode: "peer".to_owned(),
            lease_ms: Self::DEFAULT_LEASE_MS,
            keep_alive: 4,
            connect_retry_initial_ms: 500,
            connect_retry_max_ms: Self::DEFAULT_CONNECT_RETRY_MAX_MS,
            connect_retry_multiplier: 2.0,
            multicast_enabled: false,
            gossip_enabled: false,
            shared_memory: false,
            lock_wait_seconds: Self::DEFAULT_LOCK_WAIT_SECONDS,
            put_slow_seconds: Self::DEFAULT_PUT_SLOW_SECONDS,
            callback_queue_capacity: Self::DEFAULT_CALLBACK_QUEUE_CAPACITY,
            query_queue_capacity: Self::DEFAULT_QUERY_QUEUE_CAPACITY,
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

#[derive(Clone, Debug, PartialEq)]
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
    PutSlow {
        key: String,
        elapsed_seconds: f64,
        threshold_seconds: f64,
    },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum TransportError {
    Closed,
    Timeout,
    RebuildQueryDrainTimeout,
    CloseQueryDrainTimeout,
    Overloaded,
    KeyRejected,
    ConfigInvalid(String),
    Native(String),
}

impl fmt::Display for TransportError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Closed => formatter.write_str("session closed"),
            Self::Timeout => formatter.write_str("transport timeout"),
            Self::RebuildQueryDrainTimeout => {
                formatter.write_str("native query effects did not drain before rebuild")
            }
            Self::CloseQueryDrainTimeout => {
                formatter.write_str("native query effects did not drain")
            }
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

    fn callback_failed(&self) -> bool {
        false
    }
}

pub struct Transport {
    initial_config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    owner: recovery::SessionOwner,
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
        let owner = recovery::SessionOwner::with_factory(config.clone(), Arc::clone(&factory))?;
        Ok(Self {
            initial_config: config,
            factory,
            owner,
            closed: AtomicBool::new(false),
        })
    }

    pub fn config(&self) -> TransportConfig {
        self.owner.config()
    }

    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        if self.closed.load(Ordering::Acquire) {
            return Ok(());
        }
        let result = self.owner.close(deadline);
        if result.is_ok() {
            self.closed.store(true, Ordering::Release);
        }
        result
    }

    pub fn put(&self, key_expr: &str, payload: &[u8]) -> TransportResult<()> {
        keys::validate_key(key_expr, keys::Operation::Put)?;
        self.ensure_open()?;
        let started = Instant::now();
        self.owner.put(key_expr, payload)?;
        self.report_slow_put(key_expr, started);
        Ok(())
    }

    fn report_slow_put(&self, key_expr: &str, started: Instant) {
        let threshold_seconds = self.initial_config.put_slow_seconds;
        let elapsed_seconds = started.elapsed().as_secs_f64();
        if elapsed_seconds > threshold_seconds {
            self.owner.emit(TransportEvent::PutSlow {
                key: key_expr.to_owned(),
                elapsed_seconds,
                threshold_seconds,
            });
        }
    }

    /// Put that is never sent after `end`; see [`recovery::SessionOwner::put_before`].
    pub fn put_before(&self, key_expr: &str, payload: &[u8], end: Instant) -> TransportResult<()> {
        keys::validate_key(key_expr, keys::Operation::Put)?;
        self.ensure_open()?;
        let started = Instant::now();
        self.owner.send_before(key_expr, payload, end)?;
        self.report_slow_put(key_expr, started);
        recovery::still_before(end)
    }

    pub fn get(
        &self,
        key_expr: &str,
        timeout: Duration,
        mut errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::Get)?;
        self.ensure_open()?;
        self.owner
            .get(key_expr, timeout, errors.as_deref_mut(), all_replies)
    }

    pub fn query(
        &self,
        key_expr: &str,
        payload: &[u8],
        timeout: Duration,
        mut errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::Query)?;
        self.ensure_open()?;
        self.owner.query(
            key_expr,
            payload,
            timeout,
            errors.as_deref_mut(),
            all_replies,
        )
    }

    pub fn get_liveliness(
        &self,
        key_expr: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        keys::validate_key(key_expr, keys::Operation::GetLiveliness)?;
        self.ensure_open()?;
        self.owner.get_liveliness(key_expr, timeout)
    }

    pub fn subscribe(
        &self,
        key_expr: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::Subscribe)?;
        self.ensure_open()?;
        self.owner.subscribe_native(key_expr, sink, generation)
    }

    pub fn declare_queryable(
        &self,
        key_expr: &str,
        handler: QueryableHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::Queryable)?;
        self.ensure_open()?;
        self.owner
            .declare_queryable_native(key_expr, handler, generation)
    }

    pub fn declare_query_handler(
        &self,
        key_expr: &str,
        handler: QueryHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::QueryHandler)?;
        self.ensure_open()?;
        self.owner
            .declare_query_handler_native(key_expr, handler, generation)
    }

    pub fn declare_streaming_query_handler(
        &self,
        key_expr: &str,
        handler: Box<StreamingQueryHandler>,
        generation: u64,
    ) -> TransportResult<Registration> {
        keys::validate_key(key_expr, keys::Operation::QueryHandler)?;
        self.ensure_open()?;
        self.owner
            .declare_streaming_query_handler(key_expr, handler, generation)
    }

    pub fn declare_liveliness(&self, key: &str, generation: u64) -> TransportResult<Registration> {
        keys::validate_key(key, keys::Operation::DeclareLiveliness)?;
        self.ensure_open()?;
        self.owner.declare_liveliness_native(key, generation)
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
        self.owner
            .observe_liveliness_native(key_expr, sink, history, generation)
    }

    /// Check that this transport could open with `endpoints`; change nothing.
    pub fn validate_endpoints(&self, endpoints: Vec<String>) -> TransportResult<()> {
        let candidate = TransportConfig {
            connect: endpoints,
            ..self.config()
        };
        candidate.validate()
    }

    /// Refuse new queries and wait up to 5 seconds until the accepted ones are
    /// finished. The refusal lasts until [`Self::resume_queries`], also across a
    /// new session.
    pub fn drain_queries(&self) -> TransportResult<()> {
        self.owner.drain_queries()
    }

    pub fn resume_queries(&self) {
        self.owner.resume_queries();
    }

    pub fn reconfigure_connect(&self, endpoints: Vec<String>) -> TransportResult<()> {
        self.ensure_open()?;
        let config = TransportConfig {
            connect: endpoints,
            ..self.initial_config.clone()
        };
        config.validate()?;
        self.owner.reconfigure(config)
    }

    pub fn on_rebuild(&self, hook: Arc<dyn Fn() + Send + Sync>) -> Registration {
        self.owner.on_rebuild(hook)
    }

    pub fn on_rebuild_complete(&self, hook: Arc<dyn Fn() + Send + Sync>) -> Registration {
        self.owner.on_rebuild_complete(hook)
    }

    pub fn session_health(&self) -> HealthSnapshot {
        self.owner.health()
    }

    pub fn health(&self) -> HealthSnapshot {
        self.session_health()
    }

    pub fn set_endpoint_peers(&self, peers: Vec<(String, String)>) {
        self.owner.set_endpoint_peers(peers);
    }

    pub fn link_diagnostic_counters(&self) -> LinkCounters {
        self.owner.link_diagnostic_counters()
    }

    pub fn callback_overflow_count(&self) -> u64 {
        self.owner.callback_overflow_count()
    }

    pub fn lock_holder(&self) -> Option<std::collections::BTreeMap<String, String>> {
        None
    }

    pub fn query_status(&self) -> Vec<(usize, usize)> {
        self.owner.query_status()
    }

    pub fn set_event_sink(&self, sink: EventSink) {
        self.owner.set_event_sink(sink);
    }

    pub fn event_count(&self, event: TransportEvent) -> usize {
        self.owner.event_count(event)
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
pub type QueryReply<'a> = dyn FnMut(String, Vec<u8>) -> TransportResult<()> + Send + 'a;
pub type StreamingQueryHandler =
    dyn Fn(&str, Option<&[u8]>, &mut QueryReply<'_>) -> TransportResult<()> + Send + Sync;
