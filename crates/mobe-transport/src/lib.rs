use std::fmt;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

pub mod config;
pub mod diagnostics;
mod keys;
pub mod recovery;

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

#[derive(Clone, Debug, PartialEq, Eq)]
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

pub trait Session: Send {
    fn close(&mut self, deadline: Option<Duration>) -> TransportResult<()>;

    fn callback_overflow_count(&self) -> u64 {
        0
    }

    fn put(&mut self, _key: &str, _payload: &[u8]) -> TransportResult<()> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn get(
        &mut self,
        _key_expr: &str,
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn query(
        &mut self,
        _key_expr: &str,
        _payload: &[u8],
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn subscribe(
        &mut self,
        _key_expr: &str,
        _sink: Arc<dyn Sink>,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_queryable(
        &mut self,
        _key_expr: &str,
        _handler: QueryableHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_query_handler(
        &mut self,
        _key_expr: &str,
        _handler: QueryHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn get_liveliness(
        &mut self,
        _key_expr: &str,
        _timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_liveliness(
        &mut self,
        _key: &str,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn observe_liveliness(
        &mut self,
        _key_expr: &str,
        _sink: Arc<dyn Sink>,
        _history: bool,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare(&mut self, _key: &str, _generation: u64) -> TransportResult<()> {
        Ok(())
    }
}

pub trait SessionFactory: Send + Sync {
    fn open(&self, config: &TransportConfig) -> TransportResult<Box<dyn Session>>;
    fn close(&self, session: &mut dyn Session, deadline: Option<Duration>) -> TransportResult<()>;
}

pub struct Registration {
    active: bool,
    close_action: Option<Box<dyn FnOnce() + Send>>,
}

impl Registration {
    fn with_close_action(close_action: impl FnOnce() + Send + 'static) -> Self {
        Self {
            active: true,
            close_action: Some(Box::new(close_action)),
        }
    }

    pub fn close(&mut self) {
        if self.active {
            self.active = false;
            if let Some(close_action) = self.close_action.take() {
                close_action();
            }
        }
    }
}

impl Drop for Registration {
    fn drop(&mut self) {
        self.close();
    }
}

struct ZenohSessionFactory;

impl SessionFactory for ZenohSessionFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Box<dyn Session>> {
        use zenoh::Wait;

        let native_config = zenoh::config::Config::from_json5(&config.to_json5()?)
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let session = zenoh::open(native_config)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Box::new(ZenohSession {
            session,
            overflow_count: Arc::new(AtomicU64::new(0)),
        }))
    }

    fn close(&self, session: &mut dyn Session, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

struct ZenohSession {
    session: zenoh::Session,
    overflow_count: Arc<AtomicU64>,
}

impl Session for ZenohSession {
    fn close(&mut self, _deadline: Option<Duration>) -> TransportResult<()> {
        use zenoh::Wait;

        self.session
            .close()
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    }

    fn callback_overflow_count(&self) -> u64 {
        self.overflow_count.load(Ordering::Acquire)
    }

    fn put(&mut self, key: &str, payload: &[u8]) -> TransportResult<()> {
        use zenoh::Wait;

        self.session
            .put(key, payload.to_vec())
            .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    }

    fn get(
        &mut self,
        key_expr: &str,
        timeout: Duration,
        all_replies: bool,
        errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        use zenoh::query::{ConsolidationMode, QueryTarget};
        use zenoh::Wait;

        let consolidation = if all_replies {
            ConsolidationMode::None
        } else {
            ConsolidationMode::Auto
        };
        let replies = self
            .session
            .get(key_expr)
            .target(QueryTarget::All)
            .consolidation(consolidation)
            .timeout(timeout)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        collect_replies(replies, errors)
    }

    fn query(
        &mut self,
        key_expr: &str,
        payload: &[u8],
        timeout: Duration,
        all_replies: bool,
        errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<TransportSample>> {
        use zenoh::query::{ConsolidationMode, QueryTarget};
        use zenoh::Wait;

        let consolidation = if all_replies {
            ConsolidationMode::None
        } else {
            ConsolidationMode::Auto
        };
        let replies = self
            .session
            .get(key_expr)
            .payload(payload.to_vec())
            .target(QueryTarget::All)
            .consolidation(consolidation)
            .timeout(timeout)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        collect_replies(replies, errors)
    }

    fn subscribe(
        &mut self,
        key_expr: &str,
        sink: Arc<dyn Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::mpsc::sync_channel;
        use zenoh::Wait;

        let (sender, receiver) = sync_channel(4096);
        let overflow_count = Arc::clone(&self.overflow_count);
        let subscriber = self
            .session
            .declare_subscriber(key_expr)
            .callback(move |sample| {
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(sample) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let stopped = Arc::new(AtomicBool::new(false));
        let thread_stopped = Arc::clone(&stopped);
        let callback_thread = thread::Builder::new()
            .name("mobe-transport-subscriber".to_owned())
            .spawn(move || {
                while !thread_stopped.load(Ordering::Acquire) {
                    match receiver.recv_timeout(Duration::from_millis(50)) {
                        Ok(sample) => sink.send(sample_to_transport(sample, generation)),
                        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
                        Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                    }
                }
            })
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            stopped.store(true, Ordering::Release);
            let _ = subscriber.undeclare().wait();
            let _ = callback_thread.join();
        }))
    }

    fn get_liveliness(
        &mut self,
        key_expr: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        use zenoh::Wait;

        let replies = self
            .session
            .liveliness()
            .get(key_expr)
            .timeout(timeout)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        collect_replies(replies, None)
    }

    fn declare_liveliness(&mut self, key: &str, _generation: u64) -> TransportResult<Registration> {
        use zenoh::Wait;

        let token = self
            .session
            .liveliness()
            .declare_token(key)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            let _ = token.undeclare().wait();
        }))
    }

    fn observe_liveliness(
        &mut self,
        key_expr: &str,
        sink: Arc<dyn Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::mpsc::sync_channel;
        use zenoh::Wait;

        let (sender, receiver) = sync_channel(4096);
        let overflow_count = Arc::clone(&self.overflow_count);
        let subscriber = self
            .session
            .liveliness()
            .declare_subscriber(key_expr)
            .history(history)
            .callback(move |sample| {
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(sample) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let stopped = Arc::new(AtomicBool::new(false));
        let thread_stopped = Arc::clone(&stopped);
        let callback_thread = thread::Builder::new()
            .name("mobe-transport-liveliness".to_owned())
            .spawn(move || {
                while !thread_stopped.load(Ordering::Acquire) {
                    match receiver.recv_timeout(Duration::from_millis(50)) {
                        Ok(sample) => sink.send(sample_to_transport(sample, generation)),
                        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
                        Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                    }
                }
            })
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            stopped.store(true, Ordering::Release);
            let _ = subscriber.undeclare().wait();
            let _ = callback_thread.join();
        }))
    }

    fn declare_queryable(
        &mut self,
        key_expr: &str,
        handler: QueryableHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::mpsc::sync_channel;
        use zenoh::Wait;

        let (sender, receiver) = sync_channel(256);
        let overflow_count = Arc::clone(&self.overflow_count);
        let queryable = self
            .session
            .declare_queryable(key_expr)
            .complete(true)
            .callback(move |query| {
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(query) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let stopped = Arc::new(AtomicBool::new(false));
        let thread_stopped = Arc::clone(&stopped);
        let callback_thread = thread::Builder::new()
            .name("mobe-transport-queryable".to_owned())
            .spawn(move || {
                while !thread_stopped.load(Ordering::Acquire) {
                    let query = match receiver.recv_timeout(Duration::from_millis(50)) {
                        Ok(query) => query,
                        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
                        Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                    };
                    let reply_key = query.key_expr().as_str().to_owned();
                    match handler(&reply_key) {
                        Ok(Some(payload)) => {
                            let _ = query
                                .reply(reply_key, payload)
                                .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
                                .wait();
                        }
                        Ok(None) => {}
                        Err(_) => {
                            let _ = query.reply_err(b"QUERY_HANDLER_FAILED").wait();
                        }
                    }
                }
            })
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            stopped.store(true, Ordering::Release);
            let _ = queryable.undeclare().wait();
            let _ = callback_thread.join();
        }))
    }

    fn declare_query_handler(
        &mut self,
        key_expr: &str,
        handler: QueryHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::mpsc::sync_channel;
        use zenoh::Wait;

        let (sender, receiver) = sync_channel(256);
        let overflow_count = Arc::clone(&self.overflow_count);
        let queryable = self
            .session
            .declare_queryable(key_expr)
            .complete(true)
            .callback(move |query| {
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(query) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let stopped = Arc::new(AtomicBool::new(false));
        let thread_stopped = Arc::clone(&stopped);
        let callback_thread = thread::Builder::new()
            .name("mobe-transport-query-handler".to_owned())
            .spawn(move || {
                while !thread_stopped.load(Ordering::Acquire) {
                    let query = match receiver.recv_timeout(Duration::from_millis(50)) {
                        Ok(query) => query,
                        Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
                        Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                    };
                    let query_key = query.key_expr().as_str().to_owned();
                    let payload = query.payload().map(|value| value.to_bytes().to_vec());
                    let replies = match handler(&query_key, payload.as_deref()) {
                        Ok(replies) => replies,
                        Err(_) => {
                            let _ = query.reply_err(b"QUERY_HANDLER_FAILED").wait();
                            continue;
                        }
                    };
                    let mut failed = false;
                    for (reply_key, reply_payload) in replies {
                        let reply_expr = match zenoh::key_expr::KeyExpr::new(reply_key.as_str()) {
                            Ok(reply_expr) => reply_expr,
                            Err(_) => {
                                failed = true;
                                break;
                            }
                        };
                        if !query.key_expr().intersects(&reply_expr) {
                            failed = true;
                            break;
                        }
                        if query
                            .reply(reply_key, reply_payload)
                            .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
                            .wait()
                            .is_err()
                        {
                            failed = true;
                            break;
                        }
                    }
                    if failed {
                        let _ = query.reply_err(b"QUERY_HANDLER_FAILED").wait();
                    }
                }
            })
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            stopped.store(true, Ordering::Release);
            let _ = queryable.undeclare().wait();
            let _ = callback_thread.join();
        }))
    }
}

fn sample_to_transport(sample: zenoh::sample::Sample, generation: u64) -> TransportSample {
    let kind = match sample.kind() {
        zenoh::sample::SampleKind::Put => SampleKind::Put,
        zenoh::sample::SampleKind::Delete => SampleKind::Delete,
    };
    TransportSample {
        key: sample.key_expr().as_str().to_owned(),
        payload: sample.payload().to_bytes().to_vec(),
        kind,
        generation,
    }
}

fn collect_replies(
    replies: zenoh::handlers::FifoChannelHandler<zenoh::query::Reply>,
    mut errors: Option<&mut Vec<String>>,
) -> TransportResult<Vec<TransportSample>> {
    let mut samples = Vec::new();
    for reply in replies {
        match reply.into_result() {
            Ok(sample) => {
                let kind = match sample.kind() {
                    zenoh::sample::SampleKind::Put => SampleKind::Put,
                    zenoh::sample::SampleKind::Delete => SampleKind::Delete,
                };
                samples.push(TransportSample {
                    key: sample.key_expr().as_str().to_owned(),
                    payload: sample.payload().to_bytes().to_vec(),
                    kind,
                    generation: 0,
                });
            }
            Err(error) => {
                let payload = error.payload().to_bytes();
                if let Some(errors) = &mut errors {
                    errors.push(String::from_utf8_lossy(&payload).into_owned());
                }
            }
        }
    }
    Ok(samples)
}

pub struct Transport {
    config: TransportConfig,
    factory: Arc<dyn SessionFactory>,
    session: Mutex<Option<Box<dyn Session>>>,
    closed: AtomicBool,
}

impl Transport {
    pub fn new(config: TransportConfig) -> Self {
        Self::with_factory(config, Arc::new(ZenohSessionFactory))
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
        let result = match session.as_mut() {
            Some(session) => self.factory.close(session.as_mut(), deadline),
            None => {
                self.closed.store(true, Ordering::Release);
                return Ok(());
            }
        };
        if result.is_ok() {
            session.take();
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
