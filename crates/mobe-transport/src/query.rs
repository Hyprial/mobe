use crate::session::{Registration, Session, ZenohSession};
use crate::{QueryHandler, QueryableHandler, TransportError, TransportResult, TransportSample};
use std::time::Duration;

impl Session for ZenohSession {
    fn close(&mut self, _deadline: Option<Duration>) -> TransportResult<()> {
        use zenoh::Wait;

        self.session
            .close()
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    }

    fn callback_overflow_count(&self) -> u64 {
        self.overflow_count
            .load(std::sync::atomic::Ordering::Acquire)
    }

    fn put(&mut self, key: &str, payload: &[u8]) -> TransportResult<()> {
        use zenoh::Wait;

        self.session
            .put(key, payload.to_vec())
            .encoding(zenoh::bytes::Encoding::APPLICATION_OCTET_STREAM)
            .wait()
            .map_err(|error| TransportError::Native(error.to_string()))
    }

    fn subscribe(
        &mut self,
        key_expr: &str,
        sink: std::sync::Arc<dyn crate::Sink>,
        generation: u64,
    ) -> TransportResult<Registration> {
        crate::lanes::subscribe(self, key_expr, sink, generation)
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
        sink: std::sync::Arc<dyn crate::Sink>,
        history: bool,
        generation: u64,
    ) -> TransportResult<Registration> {
        crate::lanes::observe_liveliness(self, key_expr, sink, history, generation)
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

    fn declare_queryable(
        &mut self,
        key_expr: &str,
        handler: QueryableHandler,
        _generation: u64,
    ) -> TransportResult<Registration> {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::sync::mpsc::sync_channel;
        use std::sync::Arc;
        use std::thread;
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
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::sync::mpsc::sync_channel;
        use std::sync::Arc;
        use std::thread;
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
