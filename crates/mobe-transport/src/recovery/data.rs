use std::io;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use super::{
    ensure_accepting, lock_poison, short_error, validate_rebuild, Declaration, Inner,
    ReplayDeclaration, SessionOwner,
};
use crate::deadline::{lock_before, remaining, TrackedGuard};
use crate::{
    Session, SessionFactory, SessionState, TransportConfig, TransportError, TransportEvent,
    TransportResult, TransportSample,
};

#[derive(Default)]
pub(super) struct ForegroundRebuild {
    result: Mutex<Option<TransportResult<()>>>,
    finished: Condvar,
    producer: Mutex<Option<std::thread::ThreadId>>,
    in_hooks: std::sync::atomic::AtomicBool,
}

impl ForegroundRebuild {
    pub(super) fn set_producer(&self) {
        *lock_poison(&self.producer) = Some(std::thread::current().id());
    }

    pub(super) fn is_producer_thread(&self) -> bool {
        *lock_poison(&self.producer) == Some(std::thread::current().id())
    }

    /// A producer running a user hook may be waiting on this very close,
    /// directly or through the authority's control lane, so no close may
    /// wait for it. The install is cancelled by the Closing state instead.
    pub(super) fn in_hooks(&self) -> bool {
        self.in_hooks.load(Ordering::Acquire)
    }

    pub(super) fn mark_hooks(&self) {
        self.in_hooks.store(true, Ordering::Release);
    }

    pub(super) fn wait(&self, end: Instant) -> TransportResult<()> {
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

    pub(super) fn begin_foreground_rebuild(&mut self) -> Arc<ForegroundRebuild> {
        let rebuild = Arc::new(ForegroundRebuild::default());
        self.enter_rebuilding();
        rebuild.set_producer();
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
    old_session: Option<super::Opened>,
    generation: u64,
    rebuild: Arc<ForegroundRebuild>,
}

impl SessionOwner {
    pub(super) fn lock_wait_deadline(&self) -> TransportResult<Instant> {
        let timeout = f64::from_bits(self.shared.lock_wait_seconds.load(Ordering::Relaxed));
        Instant::now()
            .checked_add(Duration::from_secs_f64(timeout))
            .ok_or(TransportError::Timeout)
    }

    pub(super) fn lock_open_session(&self, end: Instant) -> TransportResult<TrackedGuard<'_, Inner>> {
        loop {
            let inner = self.shared.inner.lock_before(end)?;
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
        spawn: impl FnOnce(Self, Reopen) -> io::Result<()>,
    ) -> TransportResult<()> {
        let mut inner = self.shared.inner.lock_before(end)?;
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
        let rebuild = inner.begin_foreground_rebuild();
        let reopen = Reopen {
            factory: Arc::clone(&inner.factory),
            config: inner.config.clone(),
            old_session: inner.retire_session(),
            generation,
            rebuild: Arc::clone(&rebuild),
        };
        drop(inner);
        if let Err(error) = spawn(self.clone(), reopen) {
            self.fail_foreground_rebuild(
                generation,
                TransportError::Native(format!("could not start session reopen worker: {error}")),
            )?;
        }
        rebuild.wait(end)
    }

    fn spawn_reopen(self, reopen: Reopen) -> io::Result<()> {
        thread::Builder::new()
            .name("mobe-zenoh-reopen".to_owned())
            .spawn(move || self.run_reopen(reopen))
            .map(drop)
    }

    pub(super) fn fail_foreground_rebuild(
        &self,
        generation: u64,
        error: TransportError,
    ) -> TransportResult<()> {
        let mut inner = self.shared.inner.lock_poison();
        if inner.generation != generation {
            return validate_rebuild(&inner, generation);
        }
        if matches!(inner.state, SessionState::Closing | SessionState::Closed) {
            inner.finish_foreground_rebuild(Err(error));
            return Ok(());
        }
        inner.state = SessionState::Degraded;
        inner.recovery_attempts = 0;
        inner.recovery_last_error = Some(short_error(&error));
        inner.reopen_error = Some(error.clone());
        inner.finish_foreground_rebuild(Err(error));
        drop(inner);
        self.start_recovery_worker();
        Ok(())
    }

    fn run_reopen(&self, reopen: Reopen) {
        let Reopen {
            factory,
            config,
            old_session,
            generation,
            rebuild,
        } = reopen;
        rebuild.set_producer();
        let _attempt = self.shared.rebuild.begin();
        if let Some(opened) = old_session.as_ref() {
            opened.session.mark_closing("reconfigure");
        }
        let closed = self.finish_retiring_session(factory.as_ref(), old_session.clone(), generation);
        if let Some(opened) = old_session.as_ref() {
            self.emit_closed(opened, "reconfigure");
        }
        let session = match closed.and_then(|_| factory.open(&config)) {
            Ok(session) => session,
            Err(error) => {
                let _ = self.fail_foreground_rebuild(generation, error);
                return;
            }
        };
        let _ = self.install_session(
            session,
            config,
            TransportEvent::SessionReopened,
            generation,
            Some(super::Announce::Reconfigure("reconfigure")),
        );
    }

    pub fn put(&self, key: &str, payload: &[u8]) -> TransportResult<()> {
        self.with_session(None, |session, _, _| session.put(key, payload))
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
            waiting = owner.shared.inner.lock_poison().foreground_rebuild.clone();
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

#[cfg(test)]
mod reopen_event_tests {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::{LockRole, TransportEvent};

    #[derive(Default)]
    struct FlapFactory {
        opens: AtomicUsize,
    }

    struct FlapSession {
        usable: bool,
    }

    impl FlapSession {
        fn zid(&self) -> String {
            if self.usable { "new" } else { "old" }.to_owned()
        }
    }

    impl Session for FlapSession {
        fn put(&self, _key: &str, _payload: &[u8]) -> TransportResult<()> {
            if self.usable {
                Ok(())
            } else {
                Err(TransportError::Closed)
            }
        }

        fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
            Ok(())
        }

        fn zid(&self) -> Option<String> {
            Some(FlapSession::zid(self))
        }
    }

    impl SessionFactory for FlapFactory {
        fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
            let usable = self.opens.fetch_add(1, Ordering::SeqCst) > 0;
            Ok(Arc::new(FlapSession { usable }))
        }

        fn close(
            &self,
            session: Arc<dyn Session>,
            deadline: Option<Duration>,
        ) -> TransportResult<()> {
            session.close(deadline)
        }
    }

    fn owner() -> (SessionOwner, Arc<Mutex<Vec<TransportEvent>>>) {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink_seen = Arc::clone(&seen);
        let diagnostics = crate::diagnostics::DiagnosticHub::new(Some(Arc::new(
            move |event| {
                sink_seen.lock().unwrap().push(event);
            },
        )))
        .unwrap();
        let owner = SessionOwner::with_factory_and_diagnostics(
            TransportConfig::default(),
            Arc::new(FlapFactory::default()),
            diagnostics,
        )
        .unwrap();
        (owner, seen)
    }

    fn names(seen: &Arc<Mutex<Vec<TransportEvent>>>) -> Vec<&'static str> {
        seen.lock()
            .unwrap()
            .iter()
            .filter_map(|event| match event {
                TransportEvent::Diagnostic { name, .. } => Some(*name),
                _ => None,
            })
            .collect()
    }

    fn wait_for(what: &str, condition: impl Fn() -> bool) {
        let end = Instant::now() + Duration::from_secs(10);
        while !condition() {
            assert!(Instant::now() < end, "{what} was not reached in time");
            thread::sleep(Duration::from_millis(1));
        }
    }

    #[test]
    fn an_operation_triggered_reopen_emits_the_reconfigure_sequence() {
        let (owner, seen) = owner();
        owner.put("key", b"payload").unwrap();
        wait_for("the rebuilt event", || {
            names(&seen).contains(&"zenoh.session.rebuilt")
        });
        let diagnostics = Arc::clone(owner.diagnostics());
        diagnostics.stop(Instant::now() + Duration::from_secs(5));
        assert_eq!(
            names(&seen),
            vec![
                "zenoh.session.opened",
                "zenoh.session.closed",
                "zenoh.session.opened",
                "zenoh.session.rebuilt"
            ],
            "Python's reopen_native_once is a reconfigure and reports as one"
        );
        let reasons = seen
            .lock()
            .unwrap()
            .iter()
            .filter_map(|event| match event {
                TransportEvent::Diagnostic { name, fields } if *name == "zenoh.session.closed" => {
                    Some(fields.clone())
                }
                _ => None,
            })
            .collect::<Vec<_>>();
        assert_eq!(reasons.len(), 1, "the old session is closed and reported once");
        assert!(reasons[0].contains(&(
            "reason",
            crate::DiagnosticValue::Text("reconfigure".to_owned())
        )));
    }

    #[test]
    fn the_reopen_worker_is_named_as_the_rebuilder() {
        let (owner, seen) = owner();
        let recorded = Arc::new(Mutex::new(None));
        let in_hook = Arc::clone(&recorded);
        let reading = owner.clone();
        owner.set_before_install_hook(Arc::new(move || {
            *in_hook.lock().unwrap() = reading.lock_holder();
        }));
        owner.put("key", b"payload").unwrap();
        wait_for("the rebuilt event", || {
            names(&seen).contains(&"zenoh.session.rebuilt")
        });
        let holder = recorded.lock().unwrap().clone();
        let holder = holder.expect("the rebuild is recorded while the worker installs");
        assert_eq!(
            holder.thread, "mobe-zenoh-reopen",
            "the worker rebuilding is named, not the waiting caller"
        );
        assert_eq!(holder.role, LockRole::Rebuild);
        let diagnostics = Arc::clone(owner.diagnostics());
        diagnostics.stop(Instant::now() + Duration::from_secs(5));
    }
}
