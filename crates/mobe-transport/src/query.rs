use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::session::{Registration, Session, ZenohSession};
use crate::{QueryHandler, QueryableHandler, TransportError, TransportResult, TransportSample};

const QUERY_WORKER_COUNT: usize = 4;
const QUERY_QUEUE_CAPACITY: usize = 256;

type SingleHandler = Arc<dyn Fn(&str) -> TransportResult<Option<Vec<u8>>> + Send + Sync>;
type MultiHandler =
    Arc<dyn Fn(&str, Option<&[u8]>) -> TransportResult<Vec<(String, Vec<u8>)>> + Send + Sync>;

enum QueryTask {
    Single {
        query: zenoh::query::Query,
        handler: SingleHandler,
        events: crate::events::EventRecorder,
    },
    Multi {
        query: zenoh::query::Query,
        handler: MultiHandler,
        events: crate::events::EventRecorder,
    },
}

pub(crate) struct QueryPool {
    sender: Mutex<Option<SyncSender<QueryTask>>>,
    workers: Mutex<Vec<JoinHandle<()>>>,
}

impl QueryPool {
    pub(crate) fn new() -> TransportResult<Self> {
        let (sender, receiver) = sync_channel::<QueryTask>(QUERY_QUEUE_CAPACITY);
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
            sender: Mutex::new(Some(sender)),
            workers: Mutex::new(workers),
        })
    }

    fn sender(&self) -> TransportResult<SyncSender<QueryTask>> {
        self.sender
            .lock()
            .map_err(|_| TransportError::Native("query pool lock poisoned".to_owned()))?
            .as_ref()
            .cloned()
            .ok_or(TransportError::Closed)
    }

    pub(crate) fn status(&self) -> Vec<(usize, usize)> {
        let workers = self
            .workers
            .lock()
            .map(|workers| workers.len())
            .unwrap_or(0);
        vec![(workers, QUERY_QUEUE_CAPACITY)]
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
mod tests {
    use super::*;

    #[test]
    fn query_pool_shutdown_joins_workers() {
        let pool = QueryPool::new().unwrap();
        assert!(pool.shutdown(Duration::from_secs(1)));
        assert!(pool.shutdown(Duration::from_secs(1)));
    }
}

fn query_worker(receiver: Arc<Mutex<Receiver<QueryTask>>>) {
    loop {
        let task = match receiver.lock() {
            Ok(receiver) => receiver.recv(),
            Err(_) => return,
        };
        match task {
            Ok(QueryTask::Single {
                query,
                handler,
                events,
            }) => process_single(query, handler, events),
            Ok(QueryTask::Multi {
                query,
                handler,
                events,
            }) => process_multi(query, handler, events),
            Err(_) => return,
        }
    }
}

struct QueryGuard {
    query: Option<zenoh::query::Query>,
    complete: bool,
    events: crate::events::EventRecorder,
}

impl QueryGuard {
    fn new(query: zenoh::query::Query, events: crate::events::EventRecorder) -> Self {
        Self {
            query: Some(query),
            complete: false,
            events,
        }
    }

    fn query(&self) -> &zenoh::query::Query {
        self.query.as_ref().expect("query guard owns a query")
    }

    fn finish(&mut self) {
        self.complete = true;
    }

    fn reply_error(&self) -> bool {
        use zenoh::Wait;

        self.query()
            .reply_err(b"QUERY_HANDLER_FAILED")
            .wait()
            .is_ok()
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
        self.events
            .record(crate::TransportEvent::QueryableDropFailed);
    }
}

fn fail_query(guard: &mut QueryGuard) {
    guard
        .events
        .record(crate::TransportEvent::QueryableCallbackFailed);
    if guard.reply_error() {
        guard.finish();
    }
}

fn process_single(
    query: zenoh::query::Query,
    handler: SingleHandler,
    events: crate::events::EventRecorder,
) {
    use zenoh::Wait;

    let mut guard = QueryGuard::new(query, events);
    let reply_key = guard.query().key_expr().as_str().to_owned();
    match handler(&reply_key) {
        Ok(Some(payload)) => {
            if guard
                .query()
                .reply(reply_key, payload)
                .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
                .wait()
                .is_ok()
            {
                guard.finish();
            } else {
                fail_query(&mut guard);
            }
        }
        Ok(None) => guard.finish(),
        Err(_) => fail_query(&mut guard),
    }
}

fn process_multi(
    query: zenoh::query::Query,
    handler: MultiHandler,
    events: crate::events::EventRecorder,
) {
    use zenoh::Wait;

    let mut guard = QueryGuard::new(query, events);
    let query_key = guard.query().key_expr().as_str().to_owned();
    let payload = guard
        .query()
        .payload()
        .map(|value| value.to_bytes().to_vec());
    let replies = match handler(&query_key, payload.as_deref()) {
        Ok(replies) => replies,
        Err(_) => {
            fail_query(&mut guard);
            return;
        }
    };
    for (reply_key, reply_payload) in replies {
        let reply_expr = match zenoh::key_expr::KeyExpr::new(reply_key.as_str()) {
            Ok(reply_expr) => reply_expr,
            Err(_) => {
                fail_query(&mut guard);
                return;
            }
        };
        if !guard.query().key_expr().intersects(&reply_expr) {
            fail_query(&mut guard);
            return;
        }
        if guard
            .query()
            .reply(reply_key, reply_payload)
            .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
            .wait()
            .is_err()
        {
            fail_query(&mut guard);
            return;
        }
    }
    guard.finish();
}

impl Session for ZenohSession {
    fn close(&mut self, deadline: Option<Duration>) -> TransportResult<()> {
        use zenoh::Wait;

        let budget = deadline.unwrap_or(Duration::from_secs(5));
        let started = Instant::now();
        self.session
            .close()
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        let remaining = budget.saturating_sub(started.elapsed());
        if !self.query_pool.shutdown(remaining) {
            return Err(TransportError::Timeout);
        }
        let remaining = budget.saturating_sub(started.elapsed());
        if !self.callback_lanes.shutdown(remaining) {
            return Err(TransportError::Timeout);
        }
        Ok(())
    }

    fn callback_overflow_count(&self) -> u64 {
        self.overflow_count
            .load(std::sync::atomic::Ordering::Acquire)
    }

    fn query_status(&self) -> Vec<(usize, usize)> {
        self.query_pool.status()
    }

    fn event_count(&self, event: crate::TransportEvent) -> usize {
        self.events.count(event)
    }

    fn set_event_sink(&mut self, sink: Arc<dyn Fn(crate::TransportEvent) + Send + Sync>) {
        self.events.set_sink(sink);
    }

    fn set_endpoint_peers(&mut self, _peers: Vec<(String, String)>) {}

    fn link_diagnostic_counters(&self) -> crate::LinkCounters {
        self.link_counters
            .lock()
            .map(|counters| counters.clone())
            .unwrap_or_default()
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
        sink: Arc<dyn crate::Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        crate::lanes::subscribe(self, key_expr, sink, generation)
    }

    fn declare_queryable(
        &mut self,
        key_expr: &str,
        handler: QueryableHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::atomic::Ordering;
        use zenoh::Wait;

        let handler: SingleHandler = handler.into();
        let sender = self.query_pool.sender()?;
        let overflow_count = Arc::clone(&self.overflow_count);
        let events = self.events.clone();
        let overflow_key = key_expr.to_owned();
        let queryable = self
            .session
            .declare_queryable(key_expr)
            .complete(true)
            .callback(move |query| {
                let task = QueryTask::Single {
                    query,
                    handler: Arc::clone(&handler),
                    events: events.clone(),
                };
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(task) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                    events.record_overflow(crate::TransportEvent::QueryableOverflow, &overflow_key);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            let _ = queryable.undeclare().wait();
        }))
    }

    fn declare_query_handler(
        &mut self,
        key_expr: &str,
        handler: QueryHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::atomic::Ordering;
        use zenoh::Wait;

        let handler: MultiHandler = handler.into();
        let sender = self.query_pool.sender()?;
        let overflow_count = Arc::clone(&self.overflow_count);
        let events = self.events.clone();
        let overflow_key = key_expr.to_owned();
        let queryable = self
            .session
            .declare_queryable(key_expr)
            .complete(true)
            .callback(move |query| {
                let task = QueryTask::Multi {
                    query,
                    handler: Arc::clone(&handler),
                    events: events.clone(),
                };
                if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(task) {
                    overflow_count.fetch_add(1, Ordering::Relaxed);
                    events.record_overflow(crate::TransportEvent::QueryableOverflow, &overflow_key);
                }
            })
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))?;
        Ok(Registration::with_close_action(move || {
            use zenoh::Wait;

            let _ = queryable.undeclare().wait();
        }))
    }

    fn get_liveliness(
        &mut self,
        key_expr: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        crate::lanes::get_liveliness(self, key_expr, timeout)
    }

    fn declare_liveliness(&mut self, key: &str, _generation: u64) -> TransportResult<Registration> {
        crate::lanes::declare_liveliness(self, key)
    }

    fn observe_liveliness(
        &mut self,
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
