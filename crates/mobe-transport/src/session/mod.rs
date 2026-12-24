// Cache the native worker's result. A second Zenoh close can return success
// after a failed close has already taken the session primitives, even if that
// failed close did not finish shutting down the runtime and its listeners.
// A factory may report a close error inside Ok only when it has confirmed that
// the retiring session no longer owns any listeners. Err keeps it quarantined.
// `Session::retired` is that confirmation: the native close has succeeded, and
// what is left, such as a handler still running, does not hold up a rebuild.
use std::sync::atomic::{AtomicU64, Ordering as AtomicOrdering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use crate::{QueryHandler, QueryableHandler, TransportConfig, TransportError, TransportResult};

/// What a session's hand-off queues dropped, split by what was lost.
///
/// The session authority reads ``callbacks`` after every projection and
/// re-reads history as soon as it moves: a dropped subscriber callback is
/// lost inbox data. A dropped query is refused work that the caller sees at
/// once, so it is counted apart and never reported as a lost callback. Both
/// counts only ever rise. The record is shared by every session one
/// transport opens, so a rebuild does not reset what the authority has
/// already seen.
#[derive(Debug, Default)]
pub struct CallbackDrops {
    callbacks: AtomicU64,
    queries: AtomicU64,
}

impl CallbackDrops {
    pub(crate) fn drop_callback(&self) {
        self.callbacks.fetch_add(1, AtomicOrdering::Relaxed);
    }

    pub(crate) fn drop_query(&self) {
        self.queries.fetch_add(1, AtomicOrdering::Relaxed);
    }

    /// Subscriber and liveliness callbacks dropped since the transport opened.
    pub fn callbacks(&self) -> u64 {
        self.callbacks.load(AtomicOrdering::Acquire)
    }

    /// Queries dropped since the transport opened.
    pub fn queries(&self) -> u64 {
        self.queries.load(AtomicOrdering::Acquire)
    }
}

pub trait Session: Send + Sync {
    fn close(&self, deadline: Option<Duration>) -> TransportResult<()>;

    fn close_for_rebuild(
        &self,
        deadline: Option<Duration>,
        _force_native: bool,
    ) -> TransportResult<()> {
        self.close(deadline)
    }

    fn is_closed(&self) -> bool {
        false
    }

    fn pause_query_admission(&self) {}

    fn resume_query_admission(&self) {}

    fn stop_query_admission(&self) {}

    fn query_admission(&self) -> Option<Arc<crate::query::QueryAdmission>> {
        None
    }

    fn retired(&self) -> bool {
        false
    }

    fn wait_for_rebuild_queries(&self, _deadline: Instant) -> TransportResult<()> {
        Ok(())
    }

    fn callback_overflow_count(&self) -> u64 {
        0
    }

    fn query_overflow_count(&self) -> u64 {
        0
    }

    fn query_status(&self) -> Vec<(usize, usize)> {
        Vec::new()
    }

    fn event_count(&self, _event: crate::TransportEvent) -> usize {
        0
    }

    /// Record why this session is being closed, for link DELETEs that arrive
    /// afterwards. Called before the native close starts.
    fn mark_closing(&self, _reason: &str) {}

    fn zid(&self) -> Option<String> {
        None
    }

    fn put(&self, _key: &str, _payload: &[u8]) -> TransportResult<()> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn get(
        &self,
        _key_expr: &str,
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<crate::TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn query(
        &self,
        _key_expr: &str,
        _payload: &[u8],
        _timeout: Duration,
        _all_replies: bool,
        _errors: Option<&mut Vec<String>>,
    ) -> TransportResult<Vec<crate::TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn subscribe(
        &self,
        _key_expr: &str,
        _sink: Arc<dyn crate::Sink>,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_queryable(
        &self,
        _key_expr: &str,
        _handler: QueryableHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_query_handler(
        &self,
        _key_expr: &str,
        _handler: QueryHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_streaming_query_handler(
        &self,
        _key_expr: &str,
        _handler: Box<crate::StreamingQueryHandler>,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn get_liveliness(
        &self,
        _key_expr: &str,
        _timeout: Duration,
    ) -> TransportResult<Vec<crate::TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare_liveliness(&self, _key: &str, _generation: u64) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn observe_liveliness(
        &self,
        _key_expr: &str,
        _sink: Arc<dyn crate::Sink>,
        _history: bool,
        _generation: u64,
    ) -> TransportResult<Registration> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn declare(&self, _key: &str, _generation: u64) -> TransportResult<()> {
        Ok(())
    }
}

pub trait SessionFactory: Send + Sync {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>>;
    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()>;

    fn close_for_rebuild(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<Option<TransportError>> {
        match session.close_for_rebuild(deadline, force_native) {
            Ok(()) => Ok(None),
            Err(error) if session.retired() => Ok(Some(error)),
            Err(error) => Err(error),
        }
    }

    /// Hand every session this factory opens from now on the record of what
    /// the transport dropped. Called once by the transport that owns the
    /// factory, before the first session is opened. A factory that does not
    /// implement it opens sessions that each count their own drops.
    fn share_drops(&self, _drops: Arc<CallbackDrops>) {}

    /// Hand every session this factory opens the transport's diagnostics hub.
    /// Called once by the transport that owns the factory, before the first
    /// session is opened; without it a session reports no link diagnostics.
    fn share_diagnostics(&self, _diagnostics: Arc<crate::diagnostics::DiagnosticHub>) {}
}

pub struct Registration {
    active: bool,
    close_action: Option<Box<dyn FnOnce() + Send>>,
}

impl Registration {
    pub(crate) fn with_close_action(close_action: impl FnOnce() + Send + 'static) -> Self {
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

    pub(crate) fn disarm(&mut self) {
        self.active = false;
        self.close_action = None;
    }
}

impl Drop for Registration {
    fn drop(&mut self) {
        self.close();
    }
}

#[derive(Default)]
pub struct ZenohSessionFactory {
    drops: Mutex<Option<Arc<CallbackDrops>>>,
    diagnostics: Mutex<Option<Arc<crate::diagnostics::DiagnosticHub>>>,
}

impl SessionFactory for ZenohSessionFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        use zenoh::Wait;

        let native_config = zenoh::config::Config::from_json5(&config.to_json5()?)
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let session = zenoh::open(native_config)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let drops = self
            .drops
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
            .unwrap_or_default();
        let callback_lanes = Arc::new(crate::lanes::CallbackLanes::new(
            config.callback_queue_capacity,
        )?);
        let query_pool = Arc::new(crate::query::QueryPool::new(config.query_queue_capacity)?);
        let diagnostics = self
            .diagnostics
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        let events = diagnostics
            .as_ref()
            .map(|hub| crate::events::EventRecorder::with_hub(Arc::clone(hub)))
            .unwrap_or_default();
        let closing = crate::diagnostics::zenoh::close_reason();
        let listeners = diagnostics
            .as_ref()
            .map(|hub| crate::diagnostics::zenoh::declare(&session, hub, Arc::clone(&closing)));
        Ok(Arc::new(ZenohSession {
            session,
            drops,
            events,
            callback_lanes,
            query_pool,
            native_close: Mutex::new(NativeClose::Ready),
            closing,
            listeners,
        }))
    }

    fn share_drops(&self, drops: Arc<CallbackDrops>) {
        *self
            .drops
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(drops);
    }

    fn share_diagnostics(&self, diagnostics: Arc<crate::diagnostics::DiagnosticHub>) {
        *self
            .diagnostics
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(diagnostics);
    }

    fn close(&self, session: Arc<dyn Session>, deadline: Option<Duration>) -> TransportResult<()> {
        session.close(deadline)
    }
}

pub(crate) enum NativeClose {
    Ready,
    Pending(Receiver<TransportResult<()>>),
    Complete(TransportResult<()>),
}

pub(crate) struct ZenohSession {
    pub(crate) session: zenoh::Session,
    pub(crate) drops: Arc<CallbackDrops>,
    pub(crate) events: crate::events::EventRecorder,
    pub(crate) callback_lanes: Arc<crate::lanes::CallbackLanes>,
    pub(crate) query_pool: Arc<crate::query::QueryPool>,
    pub(crate) native_close: Mutex<NativeClose>,
    pub(crate) closing: crate::diagnostics::zenoh::CloseReason,
    #[allow(dead_code)]
    pub(crate) listeners: Option<crate::diagnostics::zenoh::Listeners>,
}

impl ZenohSession {
    fn start_native_close(&self, end: Instant) -> TransportResult<()> {
        use zenoh::Wait;

        let mut close = crate::deadline::lock_before(&self.native_close, end)?;
        if matches!(*close, NativeClose::Ready) {
            let session = self.session.clone();
            let (done, completion) = mpsc::channel();
            thread::Builder::new()
                .name("mobe-zenoh-close".to_owned())
                .spawn(move || {
                    let result = session
                        .close()
                        .wait()
                        .map_err(|error| TransportError::Native(error.to_string()));
                    let _ = done.send(result);
                })
                .map_err(|error| TransportError::Native(error.to_string()))?;
            *close = NativeClose::Pending(completion);
        }
        Ok(())
    }

    pub(crate) fn close_native(&self, end: Instant) -> TransportResult<()> {
        self.start_native_close(end)?;
        let mut close = crate::deadline::lock_before(&self.native_close, end)?;
        let result = match &*close {
            NativeClose::Ready => unreachable!("native close worker has started"),
            NativeClose::Complete(result) => return result.clone(),
            NativeClose::Pending(completion) => {
                match completion.recv_timeout(end.saturating_duration_since(Instant::now())) {
                    Ok(result) => result,
                    Err(RecvTimeoutError::Timeout) => return Err(TransportError::Timeout),
                    Err(RecvTimeoutError::Disconnected) => Err(TransportError::Native(
                        "native close worker exited".to_owned(),
                    )),
                }
            }
        };
        *close = NativeClose::Complete(result.clone());
        result
    }
}
