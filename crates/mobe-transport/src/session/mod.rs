use std::sync::atomic::AtomicU64;
use std::sync::Arc;
use std::time::Duration;

use crate::{QueryHandler, QueryableHandler, TransportConfig, TransportError, TransportResult};

pub trait Session: Send {
    fn close(&mut self, deadline: Option<Duration>) -> TransportResult<()>;

    fn callback_overflow_count(&self) -> u64 {
        0
    }

    fn query_status(&self) -> Vec<(usize, usize)> {
        Vec::new()
    }

    fn event_count(&self, _event: crate::TransportEvent) -> usize {
        0
    }

    fn set_event_sink(&mut self, _sink: Arc<dyn Fn(crate::TransportEvent) + Send + Sync>) {}

    fn set_endpoint_peers(&mut self, _peers: Vec<(String, String)>) {}

    fn link_diagnostic_counters(&self) -> crate::LinkCounters {
        crate::LinkCounters::default()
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
    ) -> TransportResult<Vec<crate::TransportSample>> {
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
    ) -> TransportResult<Vec<crate::TransportSample>> {
        Err(TransportError::Native(
            "session operation unavailable".to_owned(),
        ))
    }

    fn subscribe(
        &mut self,
        _key_expr: &str,
        _sink: Arc<dyn crate::Sink>,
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

    fn declare_streaming_query_handler(
        &mut self,
        _key_expr: &str,
        _handler: Box<crate::StreamingQueryHandler>,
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
    ) -> TransportResult<Vec<crate::TransportSample>> {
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
        _sink: Arc<dyn crate::Sink>,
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
    fn close(&self, session: Box<dyn Session>, deadline: Option<Duration>) -> TransportResult<()>;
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
    fn open(&self, config: &TransportConfig) -> TransportResult<Box<dyn Session>> {
        use zenoh::Wait;

        let native_config = zenoh::config::Config::from_json5(&config.to_json5()?)
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let session = zenoh::open(native_config)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let overflow_count = Arc::new(AtomicU64::new(0));
        let events = crate::events::EventRecorder::default();
        let callback_lanes = Arc::new(crate::lanes::CallbackLanes::new()?);
        let query_pool = Arc::new(crate::query::QueryPool::new()?);
        Ok(Box::new(ZenohSession {
            session,
            overflow_count,
            events,
            callback_lanes,
            query_pool,
            link_counters: std::sync::Mutex::new(crate::LinkCounters::default()),
        }))
    }

    fn close(
        &self,
        mut session: Box<dyn Session>,
        deadline: Option<Duration>,
    ) -> TransportResult<()> {
        session.close(deadline)
    }
}

pub(crate) struct ZenohSession {
    pub(crate) session: zenoh::Session,
    pub(crate) overflow_count: Arc<AtomicU64>,
    pub(crate) events: crate::events::EventRecorder,
    pub(crate) callback_lanes: Arc<crate::lanes::CallbackLanes>,
    pub(crate) query_pool: Arc<crate::query::QueryPool>,
    pub(crate) link_counters: std::sync::Mutex<crate::LinkCounters>,
}
