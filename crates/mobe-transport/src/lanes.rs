use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{channel, sync_channel, Sender, SyncSender, TrySendError};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::session::{Registration, ZenohSession};
use crate::{SampleKind, Sink, TransportError, TransportResult, TransportSample};

const CALLBACK_LANE_COUNT: usize = 4;

struct CallbackMessage {
    sink: Arc<dyn Sink>,
    sample: zenoh::sample::Sample,
    generation: u64,
    events: crate::events::EventRecorder,
}

#[derive(Clone)]
enum CallbackSender {
    Bounded(SyncSender<CallbackMessage>),
    Unbounded(Sender<CallbackMessage>),
}

impl CallbackSender {
    fn try_send(&self, message: CallbackMessage) -> Result<(), TrySendError<CallbackMessage>> {
        match self {
            Self::Bounded(sender) => sender.try_send(message),
            Self::Unbounded(sender) => sender
                .send(message)
                .map_err(|error| TrySendError::Disconnected(error.0)),
        }
    }
}

pub(crate) struct CallbackLanes {
    senders: Mutex<Vec<CallbackSender>>,
    workers: Mutex<Vec<JoinHandle<()>>>,
    next_lane: AtomicUsize,
}

impl CallbackLanes {
    pub(crate) fn new(capacity: usize) -> TransportResult<Self> {
        let mut senders = Vec::with_capacity(CALLBACK_LANE_COUNT);
        let mut workers = Vec::with_capacity(CALLBACK_LANE_COUNT);
        for lane in 0..CALLBACK_LANE_COUNT {
            let (sender, receiver) = if capacity == 0 {
                let (sender, receiver) = channel();
                (CallbackSender::Unbounded(sender), receiver)
            } else {
                let (sender, receiver) = sync_channel(capacity);
                (CallbackSender::Bounded(sender), receiver)
            };
            let thread_name = format!("mobe-transport-callback-{lane}");
            let worker = thread::Builder::new()
                .name(thread_name)
                .spawn(move || {
                    while let Ok(message) = receiver.recv() {
                        let sink = message.sink;
                        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                            sink.send(sample_to_transport(message.sample, message.generation));
                        }));
                        if result.is_err() || sink.callback_failed() {
                            message
                                .events
                                .record(crate::TransportEvent::SubscriberCallbackFailed);
                        }
                    }
                })
                .map_err(|error| TransportError::Native(error.to_string()))?;
            senders.push(sender);
            workers.push(worker);
        }
        Ok(Self {
            senders: Mutex::new(senders),
            workers: Mutex::new(workers),
            next_lane: AtomicUsize::new(0),
        })
    }

    fn sender(&self) -> TransportResult<CallbackSender> {
        let senders = self
            .senders
            .lock()
            .map_err(|_| TransportError::Native("callback lane lock poisoned".to_owned()))?;
        if senders.is_empty() {
            return Err(TransportError::Closed);
        }
        let lane = self.next_lane.fetch_add(1, Ordering::Relaxed) % senders.len();
        Ok(senders[lane].clone())
    }

    pub(crate) fn shutdown(&self, deadline: Duration) -> bool {
        if let Ok(mut senders) = self.senders.lock() {
            senders.clear();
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
    fn callback_lane_shutdown_joins_workers() {
        let lanes =
            CallbackLanes::new(crate::TransportConfig::DEFAULT_CALLBACK_QUEUE_CAPACITY).unwrap();
        assert!(lanes.shutdown(Duration::from_secs(1)));
        assert!(lanes.shutdown(Duration::from_secs(1)));
    }
}

pub(crate) fn subscribe(
    session: &ZenohSession,
    key_expr: &str,
    sink: Arc<dyn Sink>,
    generation: u64,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let sender = session.callback_lanes.sender()?;
    let overflow_count = Arc::clone(&session.overflow_count);
    let events = session.events.clone();
    let overflow_key = key_expr.to_owned();
    let subscriber = session
        .session
        .declare_subscriber(key_expr)
        .callback(move |sample| {
            let message = CallbackMessage {
                sink: Arc::clone(&sink),
                sample,
                generation,
                events: events.clone(),
            };
            if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(message) {
                overflow_count.fetch_add(1, Ordering::Relaxed);
                events.record_overflow(crate::TransportEvent::SubscriberOverflow, &overflow_key);
            }
        })
        .wait()
        .map_err(|error| TransportError::Native(error.to_string()))?;
    Ok(Registration::with_close_action(move || {
        use zenoh::Wait;

        let _ = subscriber.undeclare().wait();
    }))
}

pub(crate) fn get_liveliness(
    session: &ZenohSession,
    key_expr: &str,
    timeout: Duration,
) -> TransportResult<Vec<TransportSample>> {
    use zenoh::Wait;

    let replies = session
        .session
        .liveliness()
        .get(key_expr)
        .timeout(timeout)
        .wait()
        .map_err(|error| TransportError::Native(error.to_string()))?;
    let mut samples = Vec::new();
    for reply in replies {
        if let Ok(sample) = reply.into_result() {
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
    }
    Ok(samples)
}

pub(crate) fn declare_liveliness(
    session: &ZenohSession,
    key: &str,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let token = session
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

pub(crate) fn observe_liveliness(
    session: &ZenohSession,
    key_expr: &str,
    sink: Arc<dyn Sink>,
    history: bool,
    generation: u64,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let sender = session.callback_lanes.sender()?;
    let overflow_count = Arc::clone(&session.overflow_count);
    let events = session.events.clone();
    let overflow_key = key_expr.to_owned();
    let subscriber = session
        .session
        .liveliness()
        .declare_subscriber(key_expr)
        .history(history)
        .callback(move |sample| {
            let message = CallbackMessage {
                sink: Arc::clone(&sink),
                sample,
                generation,
                events: events.clone(),
            };
            if let Err(std::sync::mpsc::TrySendError::Full(_)) = sender.try_send(message) {
                overflow_count.fetch_add(1, Ordering::Relaxed);
                events.record_overflow(crate::TransportEvent::SubscriberOverflow, &overflow_key);
            }
        })
        .wait()
        .map_err(|error| TransportError::Native(error.to_string()))?;
    Ok(Registration::with_close_action(move || {
        use zenoh::Wait;

        let _ = subscriber.undeclare().wait();
    }))
}

pub(crate) fn sample_to_transport(
    sample: zenoh::sample::Sample,
    generation: u64,
) -> TransportSample {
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
