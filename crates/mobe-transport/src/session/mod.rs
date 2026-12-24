// Cache the native worker's result. A second Zenoh close can return success
// after a failed close has already taken the session primitives, even if that
// failed close did not finish shutting down the runtime and its listeners.
// A factory may report a close error inside Ok only when it has confirmed that
// the retiring session no longer owns any listeners. Err keeps it quarantined.
// `Session::retired` is that confirmation: the native close has succeeded, and
// what is left, such as a handler still running, does not hold up a rebuild.
use std::sync::atomic::AtomicU64;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use crate::{QueryHandler, QueryableHandler, TransportConfig, TransportError, TransportResult};

pub trait Session: Send + Sync {
    fn close(&self, deadline: Option<Duration>) -> TransportResult<()>;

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

    fn query_status(&self) -> Vec<(usize, usize)> {
        Vec::new()
    }

    fn event_count(&self, _event: crate::TransportEvent) -> usize {
        0
    }

    fn set_event_sink(&self, _sink: Arc<dyn Fn(crate::TransportEvent) + Send + Sync>) {}

    fn set_endpoint_peers(&self, _peers: Vec<(String, String)>) {}

    fn link_diagnostic_counters(&self) -> crate::LinkCounters {
        crate::LinkCounters::default()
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
    ) -> TransportResult<Option<TransportError>> {
        match self.close(Arc::clone(&session), deadline) {
            Ok(()) => Ok(None),
            Err(error) if session.retired() => Ok(Some(error)),
            Err(error) => Err(error),
        }
    }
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

pub struct ZenohSessionFactory;

impl SessionFactory for ZenohSessionFactory {
    fn open(&self, config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
        use zenoh::Wait;

        let native_config = zenoh::config::Config::from_json5(&config.to_json5()?)
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let session = zenoh::open(native_config)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let overflow_count = Arc::new(AtomicU64::new(0));
        let events = crate::events::EventRecorder::default();
        let callback_lanes = Arc::new(crate::lanes::CallbackLanes::new(
            config.callback_queue_capacity,
        )?);
        let query_pool = Arc::new(crate::query::QueryPool::new(config.query_queue_capacity)?);
        Ok(Arc::new(ZenohSession {
            session,
            overflow_count,
            events,
            callback_lanes,
            query_pool,
            link_counters: Mutex::new(crate::LinkCounters::default()),
            native_close: Mutex::new(NativeClose::Ready),
        }))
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
    pub(crate) overflow_count: Arc<AtomicU64>,
    pub(crate) events: crate::events::EventRecorder,
    pub(crate) callback_lanes: Arc<crate::lanes::CallbackLanes>,
    pub(crate) query_pool: Arc<crate::query::QueryPool>,
    pub(crate) link_counters: Mutex<crate::LinkCounters>,
    pub(crate) native_close: Mutex<NativeClose>,
}

impl ZenohSession {
    pub(crate) fn close_native(&self, end: Instant) -> TransportResult<()> {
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
