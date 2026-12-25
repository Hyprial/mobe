// Cache the native worker's result. A second Zenoh close can return success
// after a failed close has already taken the session primitives, even if that
// failed close did not finish shutting down the runtime and its listeners.
// A factory may report a close error inside Ok only when it has confirmed that
// the retiring session no longer owns any listeners. Err keeps it quarantined.
// `Session::retired` is that confirmation: the native close has succeeded, and
// what is left, such as a handler still running, does not hold up a rebuild.
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering as AtomicOrdering};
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

    /// Start no query handler of this session from now on and wait for the
    /// running ones. The error names those that are still running.
    fn finish_query_handlers(&self, _deadline: Instant) -> TransportResult<()> {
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

    fn callback_workers_still_running(&self) -> Vec<String> {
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

    fn declare_queryable_with_state(
        &self,
        key_expr: &str,
        handler: QueryableHandler,
        generation: u64,
        _outstanding: Arc<AtomicUsize>,
    ) -> TransportResult<Registration> {
        self.declare_queryable(key_expr, handler, generation)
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

    fn declare_streaming_query_handler_with_state(
        &self,
        key_expr: &str,
        handler: Box<crate::StreamingQueryHandler>,
        generation: u64,
        _outstanding: Arc<AtomicUsize>,
    ) -> TransportResult<Registration> {
        self.declare_streaming_query_handler(key_expr, handler, generation)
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
        let closed = if force_native {
            session.close_for_rebuild(deadline, true)
        } else {
            self.close(Arc::clone(&session), deadline)
        };
        match closed {
            Ok(()) => Ok(None),
            Err(error) if session.retired() => Ok(Some(error)),
            Err(error) => Err(error),
        }
    }

    fn close_candidate(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        self.close(session, deadline)
    }

    /// Stop the workers this factory's sessions share, for good: it opens no
    /// session afterwards. Answers the callback workers that are still busy.
    fn shutdown_workers(&self, _end: Instant) -> TransportResult<Vec<String>> {
        Ok(Vec::new())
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
    callback_lanes: Mutex<Option<Arc<crate::lanes::CallbackLanes>>>,
    query_pool: Mutex<Option<Arc<crate::query::QueryPool>>>,
    lifecycle: Mutex<()>,
    closed: AtomicBool,
}

impl ZenohSessionFactory {
    pub(crate) fn open_native(
        &self,
        config: &TransportConfig,
    ) -> TransportResult<Arc<ZenohSession>> {
        use zenoh::Wait;

        if self.closed.load(AtomicOrdering::Acquire) {
            return Err(TransportError::Closed);
        }
        let native_config = zenoh::config::Config::from_json5(&config.to_json5()?)
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let session = zenoh::open(native_config)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let _lifecycle = self
            .lifecycle
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if self.closed.load(AtomicOrdering::Acquire) {
            drop(_lifecycle);
            let _ = session.close().wait();
            return Err(TransportError::Closed);
        }
        let drops = self
            .drops
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
            .unwrap_or_default();
        let mut shared_lanes = self
            .callback_lanes
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if shared_lanes
            .as_ref()
            .is_none_or(|lanes| lanes.is_shutdown())
        {
            *shared_lanes = Some(Arc::new(crate::lanes::CallbackLanes::new(
                config.callback_queue_capacity,
            )?));
        }
        let callback_lanes = Arc::clone(shared_lanes.as_ref().expect("callback lanes installed"));
        drop(shared_lanes);
        let mut shared_pool = self
            .query_pool
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if shared_pool.as_ref().is_none_or(|pool| pool.is_shutdown()) {
            *shared_pool = Some(Arc::new(crate::query::QueryPool::new(
                config.query_queue_capacity,
            )?));
        }
        let query_pool = Arc::clone(shared_pool.as_ref().expect("query pool installed"));
        drop(shared_pool);
        let query_admission = Arc::new(crate::query::QueryAdmission::with_shared(
            config.query_queue_capacity + crate::query::QUERY_WORKER_COUNT,
            query_pool.shared_outstanding(),
        ));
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
            query_admission,
            native_close: Arc::new(Mutex::new(NativeClose::Ready)),
            closing,
            listeners,
        }))
    }
}

impl SessionFactory for ZenohSessionFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        self.open_native(config)
            .map(|session| -> Arc<dyn Session> { session })
    }

    fn share_drops(&self, drops: Arc<CallbackDrops>) {
        *self.drops.lock().unwrap_or_else(PoisonError::into_inner) = Some(drops);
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

    fn close_candidate(
        &self,
        session: Arc<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        if self.closed.load(AtomicOrdering::Acquire) {
            session.close(deadline)
        } else {
            session.close_for_rebuild(deadline, false)
        }
    }

    fn shutdown_workers(&self, end: Instant) -> TransportResult<Vec<String>> {
        let _lifecycle = self
            .lifecycle
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        self.closed.store(true, AtomicOrdering::Release);
        let queries_stopped = self
            .query_pool
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
            .is_none_or(|pool| pool.shutdown(end.saturating_duration_since(Instant::now())));
        let still_running = self
            .callback_lanes
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
            .map(|lanes| {
                let _ = lanes.shutdown(end.saturating_duration_since(Instant::now()));
                lanes.still_running()
            })
            .unwrap_or_default();
        if queries_stopped {
            Ok(still_running)
        } else {
            Err(TransportError::Timeout)
        }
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
    pub(crate) query_admission: Arc<crate::query::QueryAdmission>,
    pub(crate) native_close: Arc<Mutex<NativeClose>>,
    pub(crate) closing: crate::diagnostics::zenoh::CloseReason,
    #[allow(dead_code)]
    pub(crate) listeners: Option<crate::diagnostics::zenoh::Listeners>,
}

impl ZenohSession {
    /// Start the native close, or start it again after one that failed.
    pub(crate) fn start_native_close(&self, end: Instant) -> TransportResult<()> {
        use zenoh::Wait;

        let mut close = crate::deadline::lock_before(&self.native_close, end)?;
        if matches!(*close, NativeClose::Ready | NativeClose::Complete(Err(_))) {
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn completed_native_close_is_reported_after_its_deadline() {
        let factory = ZenohSessionFactory::default();
        let session = factory.open_native(&TransportConfig::default()).unwrap();
        session
            .close_native(Instant::now() + Duration::from_millis(100))
            .unwrap();

        assert_eq!(
            session.close_native(Instant::now() - Duration::from_secs(1)),
            Ok(())
        );
        assert!(session.query_pool.shutdown(Duration::from_secs(5)));
        let _ = session.callback_lanes.shutdown(Duration::ZERO);
    }

    #[test]
    fn replacement_sessions_share_workers_until_the_final_close() {
        let factory = ZenohSessionFactory::default();
        let config = TransportConfig::default();
        let first = factory.open_native(&config).unwrap();
        let second = factory.open_native(&config).unwrap();
        assert!(Arc::ptr_eq(&first.query_pool, &second.query_pool));
        assert!(Arc::ptr_eq(&first.callback_lanes, &second.callback_lanes));
        assert!(!Arc::ptr_eq(
            &first.query_admission,
            &second.query_admission
        ));

        first
            .close_for_rebuild(Some(Duration::from_millis(100)), true)
            .unwrap();
        let third = factory.open_native(&config).unwrap();
        assert!(Arc::ptr_eq(&first.query_pool, &third.query_pool));
        assert!(Arc::ptr_eq(&first.callback_lanes, &third.callback_lanes));

        second
            .close_for_rebuild(Some(Duration::from_millis(100)), true)
            .unwrap();
        third.close(Some(Duration::from_secs(5))).unwrap();
        assert!(factory
            .query_pool
            .lock()
            .unwrap()
            .as_ref()
            .unwrap()
            .is_shutdown());
        assert!(factory
            .callback_lanes
            .lock()
            .unwrap()
            .as_ref()
            .unwrap()
            .is_shutdown());
    }
}
