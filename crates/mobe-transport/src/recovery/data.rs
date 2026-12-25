use std::io;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use super::{
    ensure_accepting, ensure_not_closing, lock_poison, Announce, Declaration, Inner, RebuildGuard,
    ReplayDeclaration, Reservation, SessionOwner,
};
use crate::deadline::{remaining, TrackedGuard};
use crate::{Session, TransportError, TransportResult, TransportSample};

impl Inner {
    /// Operations wait for a foreground rebuild only. During background
    /// recovery and ``recover`` they fail at once, as in Python.
    fn foreground_rebuild(&self) -> Option<Arc<Reservation>> {
        self.rebuild.clone().filter(|rebuild| rebuild.foreground)
    }

    fn install_declaration(&mut self, replay: ReplayDeclaration) -> TransportResult<u64> {
        let session = self
            .session
            .as_ref()
            .ok_or(TransportError::Closed)?
            .session
            .as_ref();
        let registration = replay(session)?;
        let id = self.next_declaration_id;
        self.next_declaration_id += 1;
        self.declarations.push(Declaration {
            id,
            replay,
            registration: Some(registration),
        });
        Ok(id)
    }
}

type Job = Box<dyn FnOnce() + Send>;

pub(crate) fn still_before(end: Instant) -> TransportResult<()> {
    remaining(end).map(drop)
}

impl SessionOwner {
    pub(super) fn lock_wait_deadline(&self) -> TransportResult<Instant> {
        let timeout = f64::from_bits(self.shared.lock_wait_seconds.load(Ordering::Relaxed));
        Instant::now()
            .checked_add(Duration::from_secs_f64(timeout))
            .ok_or(TransportError::Timeout)
    }

    pub(super) fn lock_open_session(
        &self,
        end: Instant,
    ) -> TransportResult<TrackedGuard<'_, Inner>> {
        loop {
            let inner = self.shared.inner.lock_before(end)?;
            ensure_not_closing(&inner)?;
            if let Some(rebuild) = inner.foreground_rebuild() {
                drop(inner);
                rebuild.wait(end)?;
                remaining(end)?;
            } else {
                ensure_accepting(&inner)?;
                return Ok(inner);
            }
        }
    }

    pub(super) fn register_declaration(&self, replay: ReplayDeclaration) -> TransportResult<u64> {
        let end = self.lock_wait_deadline()?;
        let mut inner = self.lock_open_session(end)?;
        match inner.install_declaration(Arc::clone(&replay)) {
            Err(error) if is_session_closed(&error) => {
                let generation = inner.generation;
                drop(inner);
                self.reopen_after(generation, end, Self::spawn_reopen)?;
                self.lock_open_session(end)?.install_declaration(replay)
            }
            result => result,
        }
    }

    fn current_session(&self, end: Instant) -> TransportResult<(Arc<dyn Session>, u64)> {
        let inner = self.lock_open_session(end)?;
        let opened = inner.session.as_ref().ok_or(TransportError::Closed)?;
        Ok((Arc::clone(&opened.session), inner.generation))
    }

    fn with_session<T>(
        &self,
        timeout: Option<Duration>,
        mut call: impl FnMut(&dyn Session, u64, Duration) -> TransportResult<T>,
    ) -> TransportResult<T> {
        let lock_end = self.lock_wait_deadline()?;
        let end = timeout.map_or(lock_end, |timeout| Instant::now() + timeout);
        let lock_end = lock_end.min(end);
        let (session, generation) = self.current_session(lock_end)?;
        match call(
            session.as_ref(),
            generation,
            end.saturating_duration_since(Instant::now()),
        ) {
            Err(error) if is_session_closed(&error) => {
                drop(session);
                self.reopen_after(generation, lock_end, Self::spawn_reopen)?;
                let (current, generation) = self.current_session(lock_end)?;
                call(current.as_ref(), generation, remaining(end)?)
            }
            result => result,
        }
    }

    fn reopen_after(
        &self,
        generation: u64,
        end: Instant,
        spawn: impl FnOnce(Job) -> io::Result<()>,
    ) -> TransportResult<()> {
        let mut inner = self.shared.inner.lock_before(end)?;
        if inner.draining_for_reconfigure {
            inner = self.wait_for_reconfigure_drain(inner, end)?;
        }
        ensure_not_closing(&inner)?;
        if inner.generation != generation {
            return Ok(());
        }
        if let Some(rebuild) = inner.foreground_rebuild() {
            drop(inner);
            return rebuild.wait(end);
        }
        if let Some(error) = &inner.reopen_error {
            return Err(error.clone());
        }
        ensure_accepting(&inner)?;
        remaining(end)?;
        let guard = RebuildGuard::begin(&self.shared, &mut inner, true);
        drop(inner);
        let rebuild = Arc::clone(&guard.reservation);
        let slot = Arc::new(Mutex::new(Some(guard)));
        let worker_slot = Arc::clone(&slot);
        let launched = spawn(Box::new(move || {
            let guard = lock_poison(&worker_slot).take();
            if let Some(guard) = guard {
                let _attempt = guard.shared.rebuild.begin();
                let _ = guard.reopen("reconfigure", Announce::Reconfigure("reconfigure"));
            }
        }));
        if let Err(error) = launched {
            let guard = lock_poison(&slot).take();
            if let Some(guard) = guard {
                let message = format!("could not start session reopen worker: {error}");
                let _ = guard.fail(TransportError::Native(message), true);
            }
        }
        rebuild.wait(end)
    }

    fn spawn_reopen(job: Job) -> io::Result<()> {
        thread::Builder::new()
            .name("mobe-zenoh-reopen".to_owned())
            .spawn(job)
            .map(drop)
    }

    pub fn put(&self, key: &str, payload: &[u8]) -> TransportResult<()> {
        self.with_session(None, |session, _, _| session.put(key, payload))
    }

    /// [`Self::send_before`], and `Timeout` when the send ended after `end`. That
    /// leaves the outcome open: a send that had already started may still go out.
    pub fn put_before(&self, key: &str, payload: &[u8], end: Instant) -> TransportResult<()> {
        self.send_before(key, payload, end)?;
        still_before(end)
    }

    /// Put with an end time. The last check stands directly before the native
    /// send, so nothing starts after `end`.
    pub(crate) fn send_before(
        &self,
        key: &str,
        payload: &[u8],
        end: Instant,
    ) -> TransportResult<()> {
        let budget = end.saturating_duration_since(Instant::now());
        self.with_session(Some(budget), |session, _, _| {
            remaining(end)?;
            session.put(key, payload)
        })
    }

    pub fn get(
        &self,
        key: &str,
        timeout: Duration,
        mut errors: Option<&mut Vec<String>>,
        all_replies: bool,
    ) -> TransportResult<Vec<TransportSample>> {
        self.with_session(Some(timeout), |session, generation, budget| {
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
        self.with_session(Some(timeout), |session, generation, budget| {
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
        if timeout.is_zero() {
            return Err(TransportError::Timeout);
        }
        self.with_session(Some(timeout), |session, generation, budget| {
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
        TransportError::Noted { error, .. } => is_session_closed(error),
        _ => false,
    }
}

#[cfg(test)]
mod tests;
