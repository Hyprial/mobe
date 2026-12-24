use std::io;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use super::close::{lock_before, remaining};
use super::{ensure_accepting, lock_poison, short_error, validate_rebuild, Inner, SessionOwner};
use crate::{
    Session, SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent,
    TransportResult, TransportSample,
};

pub(super) const DEFAULT_LOCK_WAIT: Duration = Duration::from_secs(30);
const REOPEN_CLOSE_BUDGET: Duration = Duration::from_secs(5);

#[derive(Default)]
pub(super) struct ForegroundRebuild {
    result: Mutex<Option<TransportResult<()>>>,
    finished: Condvar,
}

impl ForegroundRebuild {
    fn wait(&self, end: Instant) -> TransportResult<()> {
        let mut result = lock_before(&self.result, end)?;
        if result.is_none() {
            (result, _) = self
                .finished
                .wait_timeout_while(result, remaining(end)?, |value| value.is_none())
                .unwrap_or_else(PoisonError::into_inner);
        }
        result.clone().ok_or(TransportError::Timeout)?
    }
}

impl Inner {
    pub(super) fn begin_foreground_rebuild(&mut self) -> Arc<ForegroundRebuild> {
        let rebuild = Arc::new(ForegroundRebuild::default());
        self.state = SessionState::Rebuilding;
        self.foreground_rebuild = Some(Arc::clone(&rebuild));
        rebuild
    }

    pub(super) fn finish_foreground_rebuild(&mut self, result: TransportResult<()>) {
        if let Some(rebuild) = self.foreground_rebuild.take() {
            *lock_poison(&rebuild.result) = Some(result);
            rebuild.finished.notify_all();
        }
    }
}

struct Reopen {
    factory: Arc<dyn SessionFactory>,
    config: TransportConfig,
    old_session: Arc<dyn Session>,
    generation: u64,
}

impl SessionOwner {
    pub(super) fn lock_open_session(&self, end: Instant) -> TransportResult<MutexGuard<'_, Inner>> {
        loop {
            let inner = lock_before(&self.shared.inner, end)?;
            if let Some(rebuild) = inner.foreground_rebuild.clone() {
                drop(inner);
                rebuild.wait(end)?;
                remaining(end)?;
            } else {
                ensure_accepting(&inner)?;
                return Ok(inner);
            }
        }
    }

    fn current_session(&self, end: Instant) -> TransportResult<(Arc<dyn Session>, u64)> {
        let inner = self.lock_open_session(end)?;
        let session = inner.session.as_ref().ok_or(TransportError::Closed)?;
        Ok((Arc::clone(session), inner.generation))
    }

    fn with_session<T>(
        &self,
        timeout: Duration,
        mut call: impl FnMut(&dyn Session, u64, Duration) -> TransportResult<T>,
    ) -> TransportResult<T> {
        let end = Instant::now() + timeout;
        let (session, generation) = self.current_session(end)?;
        match call(
            session.as_ref(),
            generation,
            end.saturating_duration_since(Instant::now()),
        ) {
            Err(error) if is_session_closed(&error) => {
                drop(session);
                self.reopen_after(generation, end, Self::spawn_reopen)?;
                let (current, generation) = self.current_session(end)?;
                call(current.as_ref(), generation, remaining(end)?)
            }
            result => result,
        }
    }

    fn reopen_after(
        &self,
        generation: u64,
        end: Instant,
        spawn: impl FnOnce(Self, Reopen) -> io::Result<()>,
    ) -> TransportResult<()> {
        let mut inner = lock_before(&self.shared.inner, end)?;
        if inner.draining_for_reconfigure {
            inner = self.wait_for_reconfigure_drain(inner, end)?;
        }
        if matches!(inner.state, SessionState::Closing | SessionState::Closed) {
            return Err(TransportError::Closed);
        }
        if inner.generation != generation {
            return Ok(());
        }
        if let Some(rebuild) = inner.foreground_rebuild.clone() {
            drop(inner);
            return rebuild.wait(end);
        }
        if let Some(error) = &inner.reopen_error {
            return Err(error.clone());
        }
        ensure_accepting(&inner)?;
        remaining(end)?;
        let reopen = Reopen {
            factory: Arc::clone(&inner.factory),
            config: inner.config.clone(),
            old_session: inner.retire_session().ok_or(TransportError::Closed)?,
            generation,
        };
        let rebuild = inner.begin_foreground_rebuild();
        drop(inner);
        if let Err(error) = spawn(self.clone(), reopen) {
            self.fail_reopen(
                generation,
                TransportError::Native(format!("could not start session reopen worker: {error}")),
            );
        }
        rebuild.wait(end)
    }

    fn spawn_reopen(self, reopen: Reopen) -> io::Result<()> {
        thread::Builder::new()
            .name("mobe-zenoh-reopen".to_owned())
            .spawn(move || self.run_reopen(reopen))
            .map(drop)
    }

    fn fail_reopen(&self, generation: u64, error: TransportError) {
        let mut inner = lock_poison(&self.shared.inner);
        if validate_rebuild(&inner, generation).is_err() {
            return;
        }
        inner.state = SessionState::Degraded;
        inner.recovery_attempts = 0;
        inner.recovery_last_error = Some(short_error(&error));
        inner.reopen_error = Some(error.clone());
        inner.finish_foreground_rebuild(Err(error));
        drop(inner);
        self.start_recovery_worker();
    }

    fn run_reopen(&self, reopen: Reopen) {
        let Reopen {
            factory,
            config,
            old_session,
            generation,
        } = reopen;
        let _ = factory.close(old_session, Some(REOPEN_CLOSE_BUDGET));
        self.forget_finished_sessions();
        if validate_rebuild(&lock_poison(&self.shared.inner), generation).is_err() {
            return;
        }
        let session = match factory.open(&config) {
            Ok(session) => session,
            Err(error) => {
                self.fail_reopen(generation, error);
                return;
            }
        };
        let _ = self.install_session(session, config, TransportEvent::SessionReopened, generation);
    }

    pub fn put(&self, key: &str, payload: &[u8]) -> TransportResult<()> {
        self.with_session(DEFAULT_LOCK_WAIT, |session, _, _| session.put(key, payload))
    }

    /// Put with an end time. The last check stands directly before the native
    /// send, so nothing starts after `end`. `Timeout` leaves the outcome open:
    /// a send that had already started may still go out.
    pub fn put_before(&self, key: &str, payload: &[u8], end: Instant) -> TransportResult<()> {
        let wait = end
            .saturating_duration_since(Instant::now())
            .min(DEFAULT_LOCK_WAIT);
        self.with_session(wait, |session, _, _| {
            remaining(end)?;
            session.put(key, payload)
        })?;
        remaining(end).map(drop)
    }

    pub fn get(
        &self,
        key: &str,
        timeout: Duration,
        mut errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        self.with_session(timeout, |session, generation, budget| {
            let samples = session.get(key, budget, all_replies, errors.as_deref_mut())?;
            Ok(tag_samples(samples, generation))
        })
    }

    pub fn query(
        &self,
        key: &str,
        payload: &[u8],
        timeout: Duration,
        mut errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        self.with_session(timeout, |session, generation, budget| {
            let samples =
                session.query(key, payload, budget, all_replies, errors.as_deref_mut())?;
            Ok(tag_samples(samples, generation))
        })
    }

    pub fn get_liveliness(
        &self,
        key: &str,
        timeout: Duration,
    ) -> TransportResult<Vec<TransportSample>> {
        self.with_session(timeout, |session, generation, budget| {
            let samples = session.get_liveliness(key, budget)?;
            Ok(tag_samples(samples, generation))
        })
    }
}

fn tag_samples(mut samples: Vec<TransportSample>, generation: u64) -> Vec<TransportSample> {
    for sample in &mut samples {
        sample.generation = generation;
    }
    samples
}

fn is_session_closed(error: &TransportError) -> bool {
    match error {
        TransportError::Closed => true,
        TransportError::Native(message) => {
            let message = message.to_ascii_lowercase();
            message.contains("session closed") || message.contains("session is closed")
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{atomic::AtomicBool, mpsc};

    use super::*;
    use crate::recovery::{tests::TestFactory, RecoveryClock};

    struct RecordingClock(mpsc::Sender<Duration>);

    impl RecoveryClock for RecordingClock {
        fn wait(&self, delay: Duration, _: &AtomicBool) -> bool {
            self.0.send(delay).unwrap();
            false
        }
    }

    #[test]
    fn reopen_worker_launch_failure_completes_the_wait_and_starts_recovery() {
        let (recovery_started, backoff) = mpsc::channel();
        let owner = SessionOwner::with_factory_and_clock(
            TransportConfig::default(),
            Arc::new(TestFactory),
            Arc::new(RecordingClock(recovery_started)),
        )
        .unwrap();
        let wait = Duration::from_secs(5);
        let end = Instant::now() + wait;
        let (_, generation) = owner.current_session(end).unwrap();
        let mut waiting = None;
        let result = owner.reopen_after(generation, end, |owner, _| {
            waiting = lock_poison(&owner.shared.inner).foreground_rebuild.clone();
            Err(io::Error::other("injected launch failure"))
        });

        let error = TransportError::Native(
            "could not start session reopen worker: injected launch failure".to_owned(),
        );
        assert_eq!(result, Err(error.clone()));
        assert_eq!(waiting.unwrap().wait(end), Err(error.clone()));
        assert_eq!(backoff.recv_timeout(wait).unwrap(), Duration::from_secs(1));
        let health = owner.health();
        assert_eq!(health.state, SessionState::Degraded);
        assert_eq!(health.generation, 0);
        assert_eq!(health.recovery_last_error, Some(error.to_string()));
        assert!(!owner.has_session());
        owner.close(Some(wait)).unwrap();
    }
}
