use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::sync_channel;
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use crate::session::{Registration, ZenohSession};
use crate::{SampleKind, Sink, TransportError, TransportResult, TransportSample};

pub(crate) fn subscribe(
    session: &mut ZenohSession,
    key_expr: &str,
    sink: Arc<dyn Sink>,
    generation: u64,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let (sender, receiver) = sync_channel(4096);
    let overflow_count = Arc::clone(&session.overflow_count);
    let subscriber = session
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

pub(crate) fn get_liveliness(
    session: &mut ZenohSession,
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
    session: &mut ZenohSession,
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
    session: &mut ZenohSession,
    key_expr: &str,
    sink: Arc<dyn Sink>,
    history: bool,
    generation: u64,
) -> TransportResult<Registration> {
    use zenoh::Wait;

    let (sender, receiver) = sync_channel(4096);
    let overflow_count = Arc::clone(&session.overflow_count);
    let subscriber = session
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
