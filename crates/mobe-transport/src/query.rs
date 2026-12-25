// No handler of an earlier session runs beside a later one. A worker registers a
// query as running and checks that its session is not retired in one step, under
// the admission lock. A rebuild retires the admission of the session it replaced
// under the same lock and waits until nothing is registered; only then it opens
// the next session. A query taken from the queue after that, or whose session is
// closed, is dropped: it could not be answered, and its handler would act for a
// generation that is over. A handler is never interrupted, so one that does not
// return keeps the transport without a session, as in the Python transport.
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender, TrySendError};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::session::{NativeClose, Registration, Session, ZenohSession};
use crate::{
    QueryHandler, QueryableHandler, StreamingQueryHandler, TransportError, TransportResult,
    TransportSample,
};

pub(crate) const QUERY_WORKER_COUNT: usize = 4;
const QUERY_HANDLER_CAPACITY: usize = 256;

type SingleHandler = Arc<dyn Fn(&str) -> TransportResult<Option<Vec<u8>>> + Send + Sync>;

#[derive(Clone)]
enum Handler {
    Single(SingleHandler),
    Multi(Arc<StreamingQueryHandler>),
}

struct HandlerPlace(Arc<AtomicUsize>);

impl HandlerPlace {
    fn acquire(outstanding: &Arc<AtomicUsize>) -> Option<Self> {
        outstanding
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |count| {
                (count < QUERY_HANDLER_CAPACITY).then_some(count + 1)
            })
            .ok()?;
        Some(Self(Arc::clone(outstanding)))
    }
}

impl Drop for HandlerPlace {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(crate) enum Admission {
    #[default]
    Open,
    Paused,
    Closed,
}

pub struct QueryAdmission {
    limit: usize,
    shared_outstanding: Arc<AtomicUsize>,
    state: Mutex<AdmissionState>,
    changed: Condvar,
}

#[derive(Default)]
struct AdmissionState {
    mode: Admission,
    outstanding: usize,
    retired: bool,
    started: u64,
    running: Vec<RunningHandler>,
}

struct RunningHandler {
    id: u64,
    key: Arc<str>,
    since: Instant,
}

impl QueryAdmission {
    #[cfg(test)]
    pub(crate) fn new(limit: usize) -> Self {
        Self::with_shared(limit, Arc::new(AtomicUsize::new(0)))
    }

    pub(crate) fn with_shared(limit: usize, shared_outstanding: Arc<AtomicUsize>) -> Self {
        Self {
            limit,
            shared_outstanding,
            state: Mutex::default(),
            changed: Condvar::new(),
        }
    }

    pub(crate) fn set_mode(&self, mode: Admission) {
        let mut state = self.state.lock().unwrap_or_else(PoisonError::into_inner);
        if state.mode != Admission::Closed {
            state.mode = mode;
            self.changed.notify_all();
        }
    }

    fn reserve(self: &Arc<Self>) -> TransportResult<QueryPlace> {
        let mut state = self.state.lock().unwrap_or_else(PoisonError::into_inner);
        match state.mode {
            Admission::Closed => return Err(TransportError::Closed),
            Admission::Paused => return Err(TransportError::Overloaded),
            Admission::Open if state.outstanding >= self.limit => {
                return Err(TransportError::Overloaded);
            }
            Admission::Open => {}
        }
        self.shared_outstanding
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |count| {
                (count < self.limit).then_some(count + 1)
            })
            .map_err(|_| TransportError::Overloaded)?;
        state.outstanding += 1;
        Ok(QueryPlace {
            admission: self.clone(),
            shared_outstanding: Arc::clone(&self.shared_outstanding),
            running: None,
        })
    }

    /// Start no handler from now on and wait for the running ones. The error
    /// names those that are still running at the deadline.
    pub(crate) fn finish_handlers(&self, deadline: Instant) -> TransportResult<()> {
        let mut state = self.state.lock().unwrap_or_else(PoisonError::into_inner);
        state.retired = true;
        let (state, _) = self
            .changed
            .wait_timeout_while(
                state,
                deadline.saturating_duration_since(Instant::now()),
                |state| !state.running.is_empty() && state.mode != Admission::Closed,
            )
            .unwrap_or_else(PoisonError::into_inner);
        if state.running.is_empty() {
            return Ok(());
        }
        if state.mode == Admission::Closed {
            return Err(TransportError::Closed);
        }
        let running: Vec<_> = state
            .running
            .iter()
            .map(|handler| {
                let seconds = handler.since.elapsed().as_secs();
                format!("{} (running for {seconds} s)", handler.key)
            })
            .collect();
        Err(
            TransportError::RebuildQueryDrainTimeout.with_note(format!(
                "query handlers of the old session have not returned: {}; no new session is opened before they do, restart the daemon if they never return",
                running.join(", ")
            )),
        )
    }

    pub(crate) fn drain(&self, deadline: Instant, rebuilding: bool) -> TransportResult<()> {
        let state = self.state.lock().unwrap_or_else(PoisonError::into_inner);
        let (state, _) = self
            .changed
            .wait_timeout_while(
                state,
                deadline.saturating_duration_since(Instant::now()),
                |state| state.outstanding > 0 && !(rebuilding && state.mode == Admission::Closed),
            )
            .unwrap_or_else(PoisonError::into_inner);
        if rebuilding && state.mode == Admission::Closed {
            return Err(TransportError::Closed);
        }
        if state.outstanding == 0 {
            return Ok(());
        }
        Err(if rebuilding {
            TransportError::RebuildQueryDrainTimeout
        } else {
            TransportError::CloseQueryDrainTimeout
        })
    }
}

struct QueryPlace {
    admission: Arc<QueryAdmission>,
    shared_outstanding: Arc<AtomicUsize>,
    running: Option<u64>,
}

impl QueryPlace {
    /// Register the handler as running, unless its session is retired.
    fn start(&mut self, key: &Arc<str>) -> bool {
        let mut state = self
            .admission
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if state.retired {
            return false;
        }
        let id = state.started;
        state.started += 1;
        state.running.push(RunningHandler {
            id,
            key: Arc::clone(key),
            since: Instant::now(),
        });
        self.running = Some(id);
        true
    }
}

impl Drop for QueryPlace {
    fn drop(&mut self) {
        self.shared_outstanding.fetch_sub(1, Ordering::Relaxed);
        let mut state = self
            .admission
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        state.outstanding -= 1;
        if let Some(id) = self.running {
            state.running.retain(|handler| handler.id != id);
        }
        if state.outstanding == 0 || self.running.is_some() {
            self.admission.changed.notify_all();
        }
    }
}

struct QueryTask {
    key: Arc<str>,
    query: zenoh::query::Query,
    handler: Handler,
    events: crate::events::EventRecorder,
    session: zenoh::Session,
    native_close: Arc<Mutex<NativeClose>>,
    place: HandlerPlace,
    pool_place: QueryPlace,
}

impl QueryTask {
    fn process(self) {
        let Self {
            key,
            query,
            handler,
            events,
            session,
            native_close,
            mut pool_place,
            place: _place,
        } = self;
        let mut guard = QueryGuard::new(query, events, session, native_close);
        if guard.when_open(|| Ok(())).is_none() || !pool_place.start(&key) {
            guard.finish();
            return;
        }
        match handler {
            Handler::Single(handler) => process_single(guard, handler),
            Handler::Multi(handler) => process_multi(guard, handler),
        }
    }
}

pub(crate) struct QueryPool {
    capacity: usize,
    shared_outstanding: Arc<AtomicUsize>,
    sender: Mutex<Option<SyncSender<QueryTask>>>,
    workers: Mutex<Vec<JoinHandle<()>>>,
}

impl QueryPool {
    pub(crate) fn new(capacity: usize) -> TransportResult<Self> {
        let limit = capacity + QUERY_WORKER_COUNT;
        let (sender, receiver) = sync_channel::<QueryTask>(limit);
        let receiver = Arc::new(Mutex::new(receiver));
        let mut workers = Vec::with_capacity(QUERY_WORKER_COUNT);
        for worker in 0..QUERY_WORKER_COUNT {
            let receiver = Arc::clone(&receiver);
            let handle = thread::Builder::new()
                .name(format!("mobe-transport-query-{worker}"))
                .spawn(move || query_worker(receiver))
                .map_err(|error| TransportError::Native(error.to_string()))?;
            workers.push(handle);
        }
        Ok(Self {
            capacity,
            shared_outstanding: Arc::new(AtomicUsize::new(0)),
            sender: Mutex::new(Some(sender)),
            workers: Mutex::new(workers),
        })
    }

    pub(crate) fn shared_outstanding(&self) -> Arc<AtomicUsize> {
        Arc::clone(&self.shared_outstanding)
    }

    fn sender(&self) -> TransportResult<SyncSender<QueryTask>> {
        self.sender
            .lock()
            .map_err(|_| TransportError::Native("query pool lock poisoned".to_owned()))?
            .as_ref()
            .cloned()
            .ok_or(TransportError::Closed)
    }

    pub(crate) fn is_shutdown(&self) -> bool {
        self.sender.lock().map_or(true, |sender| sender.is_none())
    }

    pub(crate) fn status(&self) -> Vec<(usize, usize)> {
        let workers = self
            .workers
            .lock()
            .map(|workers| workers.len())
            .unwrap_or(0);
        vec![(workers, self.capacity)]
    }

    pub(crate) fn shutdown(&self, deadline: Duration) -> bool {
        if let Ok(mut sender) = self.sender.lock() {
            sender.take();
        } else {
            return false;
        }
        let end = Instant::now() + deadline;
        loop {
            let mut workers = match self.workers.lock() {
                Ok(workers) => workers,
                Err(_) => return false,
            };
            let mut remaining = Vec::with_capacity(workers.len());
            for worker in workers.drain(..) {
                if worker.is_finished() {
                    let _ = worker.join();
                } else {
                    remaining.push(worker);
                }
            }
            *workers = remaining;
            if workers.is_empty() {
                return true;
            }
            if Instant::now() >= end {
                return false;
            }
            drop(workers);
            thread::sleep(Duration::from_millis(1));
        }
    }
}

#[cfg(test)]
mod tests;

fn query_worker(receiver: Arc<Mutex<Receiver<QueryTask>>>) {
    loop {
        let task = match receiver.lock() {
            Ok(receiver) => receiver.recv(),
            Err(_) => return,
        };
        match task {
            Ok(task) => task.process(),
            Err(_) => return,
        }
    }
}

fn declare_handler(
    session: &ZenohSession,
    key_expr: &str,
    handler: Handler,
    outstanding: Arc<AtomicUsize>,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let sender = session.query_pool.sender()?;
    let admission = session.query_admission.clone();
    let drops = Arc::clone(&session.drops);
    let events = session.events.clone();
    let native_session = session.session.clone();
    let native_close = Arc::clone(&session.native_close);
    let declared_key: Arc<str> = key_expr.into();
    let queryable = session
        .session
        .declare_queryable(key_expr)
        .complete(true)
        .callback(move |query| {
            let submit = || -> TransportResult<()> {
                let pool_place = admission.reserve()?;
                let place =
                    HandlerPlace::acquire(&outstanding).ok_or(TransportError::Overloaded)?;
                let task = QueryTask {
                    key: Arc::clone(&declared_key),
                    query,
                    handler: handler.clone(),
                    events: events.clone(),
                    session: native_session.clone(),
                    native_close: Arc::clone(&native_close),
                    place,
                    pool_place,
                };
                match sender.try_send(task) {
                    Err(TrySendError::Full(_)) => Err(TransportError::Overloaded),
                    Ok(()) | Err(TrySendError::Disconnected(_)) => Ok(()),
                }
            };
            if submit() == Err(TransportError::Overloaded) {
                drops.drop_query();
                events.record_query_overflow(&declared_key);
            }
        })
        .wait()
        .map_err(|error| TransportError::Native(error.to_string()))?;
    Ok(Registration::with_close_action(move || {
        let _ = queryable.undeclare().wait();
    }))
}

struct QueryGuard {
    query: Option<zenoh::query::Query>,
    complete: bool,
    events: crate::events::EventRecorder,
    session: zenoh::Session,
    native_close: Arc<Mutex<NativeClose>>,
}

impl QueryGuard {
    fn new(
        query: zenoh::query::Query,
        events: crate::events::EventRecorder,
        session: zenoh::Session,
        native_close: Arc<Mutex<NativeClose>>,
    ) -> Self {
        Self {
            query: Some(query),
            complete: false,
            events,
            session,
            native_close,
        }
    }

    fn query(&self) -> &zenoh::query::Query {
        self.query.as_ref().expect("query guard owns a query")
    }

    fn finish(&mut self) {
        self.complete = true;
    }

    fn when_open(&self, call: impl FnOnce() -> TransportResult<()>) -> Option<TransportResult<()>> {
        let open = {
            let close = self
                .native_close
                .lock()
                .unwrap_or_else(PoisonError::into_inner);
            matches!(*close, NativeClose::Ready) && !self.session.is_closed()
        };
        if !open {
            return None;
        }
        Some(call())
    }

    fn reply_error(&mut self) -> bool {
        use zenoh::Wait;

        let result = self.when_open(|| {
            self.query()
                .reply_err(b"QUERY_HANDLER_FAILED")
                .wait()
                .map_err(|error| TransportError::Native(error.to_string()))
        });
        match result {
            None => {
                self.finish();
                true
            }
            Some(result) => result.is_ok(),
        }
    }
}

impl Drop for QueryGuard {
    fn drop(&mut self) {
        if self.complete {
            return;
        }
        for _ in 0..2 {
            if self.reply_error() {
                self.complete = true;
                return;
            }
        }
        let _ = self.when_open(|| {
            self.events
                .record(crate::TransportEvent::QueryableDropFailed);
            Ok(())
        });
    }
}

fn fail_query(guard: &mut QueryGuard) {
    use zenoh::Wait;

    let result = guard.when_open(|| {
        guard
            .events
            .record(crate::TransportEvent::QueryableCallbackFailed);
        guard
            .query()
            .reply_err(b"QUERY_HANDLER_FAILED")
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    });
    match result {
        None => guard.finish(),
        Some(Ok(())) => guard.finish(),
        Some(Err(_)) => {}
    }
}

fn process_single(mut guard: QueryGuard, handler: SingleHandler) {
    use zenoh::Wait;

    let reply_key = guard.query().key_expr().as_str().to_owned();
    match catch_unwind(AssertUnwindSafe(|| handler(&reply_key))) {
        Ok(Ok(Some(payload))) => {
            let replied = guard.when_open(|| {
                guard
                    .query()
                    .reply(reply_key, payload)
                    .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
                    .wait()
                    .map_err(|error| TransportError::Native(error.to_string()))
            });
            match replied {
                None | Some(Ok(())) => guard.finish(),
                Some(Err(_)) => fail_query(&mut guard),
            }
        }
        Ok(Ok(None)) => guard.finish(),
        Ok(Err(_)) | Err(_) => fail_query(&mut guard),
    }
}

fn process_multi(mut guard: QueryGuard, handler: Arc<StreamingQueryHandler>) {
    use zenoh::Wait;

    let query = guard.query();
    let key_expr = query.key_expr().as_str();
    let payload = query.payload().map(|value| value.to_bytes());
    let result = catch_unwind(AssertUnwindSafe(|| {
        handler(key_expr, payload.as_deref(), &mut |key, bytes| {
            let reply_expr = zenoh::key_expr::KeyExpr::new(key.as_str())
                .map_err(|_| TransportError::KeyRejected)?;
            if !query.key_expr().intersects(&reply_expr) {
                return Err(TransportError::KeyRejected);
            }
            let replied = guard.when_open(|| {
                query
                    .reply(reply_expr, bytes)
                    .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
                    .wait()
                    .map_err(|error| TransportError::Native(error.to_string()))
            });
            match replied {
                None => Ok(()),
                Some(result) => result,
            }
        })
    }));
    match result {
        Ok(Ok(())) => guard.finish(),
        Ok(Err(_)) | Err(_) => fail_query(&mut guard),
    }
}

impl Session for ZenohSession {
    fn is_closed(&self) -> bool {
        self.session.is_closed()
    }

    fn pause_query_admission(&self) {
        self.query_admission.set_mode(Admission::Paused);
    }

    fn resume_query_admission(&self) {
        self.query_admission.set_mode(Admission::Open);
    }

    fn stop_query_admission(&self) {
        self.query_admission.set_mode(Admission::Closed);
    }

    fn query_admission(&self) -> Option<Arc<QueryAdmission>> {
        Some(self.query_admission.clone())
    }

    fn retired(&self) -> bool {
        self.native_close
            .try_lock()
            .is_ok_and(|close| matches!(*close, NativeClose::Complete(Ok(()))))
    }

    fn wait_for_rebuild_queries(&self, deadline: Instant) -> TransportResult<()> {
        self.query_admission.drain(deadline, true)
    }

    fn finish_query_handlers(&self, deadline: Instant) -> TransportResult<()> {
        self.query_admission.finish_handlers(deadline)
    }

    fn close_for_rebuild(
        &self,
        deadline: Option<Duration>,
        force_native: bool,
    ) -> TransportResult<()> {
        let budget = deadline.unwrap_or(Duration::from_secs(5));
        let end = Instant::now() + budget;
        self.pause_query_admission();
        if !force_native {
            if !self.session.is_closed() {
                self.query_admission.drain(end, false)?;
            }
            return self.close_native(end);
        }
        let drained = if self.session.is_closed() {
            Ok(())
        } else {
            self.query_admission
                .drain(Instant::now() + budget / 2, false)
        };
        let closed = self.close_native(end);
        match (drained, closed) {
            (Err(error), Ok(())) => Err(error),
            (Err(error), Err(_)) => Err(error),
            (Ok(()), result) => result,
        }
    }

    fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let end = Instant::now() + deadline.unwrap_or(Duration::from_secs(5));
        self.pause_query_admission();
        if !self.session.is_closed() {
            self.query_admission.drain(end, false)?;
        }
        self.close_native(end)?;
        if !self
            .query_pool
            .shutdown(end.saturating_duration_since(Instant::now()))
        {
            return Err(TransportError::Timeout);
        }
        let _ = self
            .callback_lanes
            .shutdown(end.saturating_duration_since(Instant::now()));
        Ok(())
    }

    fn callback_overflow_count(&self) -> u64 {
        self.drops.callbacks()
    }

    fn query_overflow_count(&self) -> u64 {
        self.drops.queries()
    }

    fn query_status(&self) -> Vec<(usize, usize)> {
        self.query_pool.status()
    }

    fn callback_workers_still_running(&self) -> Vec<String> {
        self.callback_lanes.still_running()
    }

    fn event_count(&self, event: crate::TransportEvent) -> usize {
        self.events.count(event)
    }

    fn mark_closing(&self, reason: &str) {
        crate::diagnostics::zenoh::mark_closing(&self.closing, reason);
    }

    fn zid(&self) -> Option<String> {
        Some(crate::diagnostics::zenoh::zid(&self.session))
    }

    fn put(&self, key: &str, payload: &[u8]) -> TransportResult<()> {
        use zenoh::Wait;

        self.session
            .put(key, payload.to_vec())
            .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    }

    fn get(
        &self,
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
        &self,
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
        &self,
        key_expr: &str,
        sink: Arc<dyn crate::Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        crate::lanes::subscribe(self, key_expr, sink, generation)
    }

    fn declare_queryable(
        &self,
        key_expr: &str,
        handler: QueryableHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        self.declare_queryable_with_state(
            key_expr,
            handler,
            generation,
            Arc::new(AtomicUsize::new(0)),
        )
    }

    fn declare_queryable_with_state(
        &self,
        key_expr: &str,
        handler: QueryableHandler,
        _generation: u64,
        outstanding: Arc<AtomicUsize>,
    ) -> TransportResult<Registration> {
        declare_handler(self, key_expr, Handler::Single(handler.into()), outstanding)
    }

    fn declare_query_handler(
        &self,
        key_expr: &str,
        handler: QueryHandler,
        generation: u64,
    ) -> TransportResult<Registration> {
        self.declare_streaming_query_handler(
            key_expr,
            Box::new(move |selector, payload, reply| {
                for (key, bytes) in handler(selector, payload)? {
                    reply(key, bytes)?;
                }
                Ok(())
            }),
            generation,
        )
    }

    fn declare_streaming_query_handler(
        &self,
        key_expr: &str,
        handler: Box<StreamingQueryHandler>,
        generation: u64,
    ) -> TransportResult<Registration> {
        self.declare_streaming_query_handler_with_state(
            key_expr,
            handler,
            generation,
            Arc::new(AtomicUsize::new(0)),
        )
    }

    fn declare_streaming_query_handler_with_state(
        &self,
        key_expr: &str,
        handler: Box<StreamingQueryHandler>,
        _generation: u64,
        outstanding: Arc<AtomicUsize>,
    ) -> TransportResult<Registration> {
        declare_handler(self, key_expr, Handler::Multi(handler.into()), outstanding)
    }

    fn get_liveliness(
        &self,
        key_expr: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        crate::lanes::get_liveliness(self, key_expr, timeout)
    }

    fn declare_liveliness(&self, key: &str, _generation: u64) -> TransportResult<Registration> {
        crate::lanes::declare_liveliness(self, key)
    }

    fn observe_liveliness(
        &self,
        key_expr: &str,
        sink: Arc<dyn crate::Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<Registration> {
        crate::lanes::observe_liveliness(self, key_expr, sink, history, generation)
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
                    zenoh::sample::SampleKind::Put => crate::SampleKind::Put,
                    zenoh::sample::SampleKind::Delete => crate::SampleKind::Delete,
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
