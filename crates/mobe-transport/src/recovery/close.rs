// A rebuild retains the usual 5-second close attempt, then waits within an
// 11-second total budget. Zenoh 1.9.0 allows 10 seconds for native close. The
// extra second covers worker scheduling and shutdown of local callback workers.
// Reconfigure reserves the current session while draining it. The owner lock
// remains available to data operations and to close, which cancels the drain.
//
// The owner lock reports its holder. ``close`` waits on the query condition
// variable with the lock released, so a closer waiting there is not the holder
// and becomes it again when it wakes up.
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::{ensure_accepting, validate_rebuild, Inner, SessionOwner};
use crate::deadline::{lock_before, remaining, TrackedGuard};
use crate::{SessionFactory, SessionState, TransportError, TransportEvent, TransportResult};

pub(super) const SESSION_CLOSE_BUDGET: Duration = Duration::from_secs(5);
const REBUILD_CLOSE_BUDGET: Duration = Duration::from_secs(11);
const REBUILD_QUERY_DRAIN_BUDGET: Duration = Duration::from_secs(5);

impl Inner {
    pub(super) fn retire_session(&mut self) -> Option<super::Opened> {
        if let Some(session) = self.session.take() {
            self.retiring_session = Some(session);
        }
        self.retiring_session.clone()
    }
}

impl SessionOwner {
    pub fn close(&self, deadline: Option<Duration>) -> TransportResult<()> {
        let end = Instant::now() + deadline.unwrap_or(Duration::from_secs(5));
        let _closing = lock_before(&self.shared.closing, end)?;
        {
            let mut inner = self.shared.inner.lock_before(end)?;
            if inner.state == SessionState::Closed {
                return Ok(());
            }
            inner.state = SessionState::Closing;
            if let Some(opened) = inner.session.as_ref().or(inner.retiring_session.as_ref()) {
                opened.session.stop_query_admission();
            }
            self.shared.query_changed.notify_all();
        }
        self.shared.recovery.cancel_and_join(end)?;
        self.wait_for_producer(end)?;
        let opened = {
            let mut inner = self.shared.inner.lock_before(end)?;
            while inner.active_queries > 0 {
                let (next, _) = inner.wait_timeout(&self.shared.query_changed, remaining(end)?);
                inner = next;
            }
            inner
                .session
                .clone()
                .or_else(|| inner.retiring_session.clone())
        };
        if let Some(opened) = opened {
            opened.session.mark_closing("transport-close");
            let result = opened.session.close(Some(remaining(end)?));
            if result.is_ok() {
                self.emit_closed(&opened, "transport-close");
            }
            result?;
        }
        remaining(end)?;
        let mut inner = self.shared.inner.lock_before(end)?;
        inner.session = None;
        inner.retiring_session = None;
        inner.state = SessionState::Closed;
        inner.events.push(TransportEvent::SessionClosed);
        Ok(())
    }

    /// Wait for the candidate producer, if one is reserved, so its install
    /// events are published or its candidate discarded before admission ends.
    /// A close called from inside that attempt's own hook cannot wait for
    /// itself: it cancels the installation instead.
    fn wait_for_producer(&self, end: Instant) -> TransportResult<()> {
        loop {
            let rebuild = self
                .shared
                .inner
                .lock_before(end)?
                .foreground_rebuild
                .clone();
            let Some(rebuild) = rebuild else {
                return Ok(());
            };
            if rebuild.is_producer_thread() || rebuild.in_hooks() {
                return Ok(());
            }
            match rebuild.wait(end) {
                Err(TransportError::Timeout) => {
                    if self.shared.inner.lock_poison().foreground_rebuild.is_some() {
                        return Err(TransportError::Timeout);
                    }
                }
                _ => return Ok(()),
            }
        }
    }

    pub(super) fn wait_for_reconfigure_drain<'a>(
        &self,
        inner: TrackedGuard<'a, Inner>,
        deadline: Instant,
    ) -> TransportResult<TrackedGuard<'a, Inner>> {
        let (inner, _) = inner.wait_timeout_while(
            &self.shared.query_changed,
            remaining(deadline)?,
            |inner| inner.draining_for_reconfigure && inner.state == SessionState::Open,
        );
        remaining(deadline)?;
        Ok(inner)
    }

    pub(super) fn lock_drained_for_reconfigure(&self) -> TransportResult<TrackedGuard<'_, Inner>> {
        let end = self.lock_wait_deadline()?;
        let mut inner = self.lock_open_session(end)?;
        while inner.draining_for_reconfigure {
            drop(self.wait_for_reconfigure_drain(inner, end)?);
            inner = self.lock_open_session(end)?;
        }
        let opened = inner.session.clone().ok_or(TransportError::Closed)?;
        if opened.session.is_closed() {
            return Ok(inner);
        }
        inner.draining_for_reconfigure = true;
        opened.session.pause_query_admission();
        drop(inner);

        let drained = opened
            .session
            .wait_for_rebuild_queries(Instant::now() + REBUILD_QUERY_DRAIN_BUDGET);
        let mut inner = self.shared.inner.lock_poison();
        inner.draining_for_reconfigure = false;
        self.shared.query_changed.notify_all();
        ensure_accepting(&inner)?;
        if let Err(error) = drained {
            opened.session.resume_query_admission();
            return Err(error);
        }
        Ok(inner)
    }

    pub(super) fn finish_retiring_session(
        &self,
        factory: &dyn SessionFactory,
        session: Option<super::Opened>,
        generation: u64,
    ) -> TransportResult<Option<TransportError>> {
        let close_error = if let Some(opened) = session {
            let session = opened.session;
            let end = Instant::now() + REBUILD_CLOSE_BUDGET;
            match factory.close_for_rebuild(Arc::clone(&session), Some(SESSION_CLOSE_BUDGET)) {
                Err(TransportError::Timeout) => {
                    factory.close_for_rebuild(session, Some(remaining(end)?))?
                }
                result => result?,
            }
        } else {
            None
        };
        let mut inner = self.shared.inner.lock_poison();
        validate_rebuild(&inner, generation)?;
        inner.retiring_session = None;
        Ok(close_error)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{mpsc, Arc};
    use std::thread;

    use super::*;
    use crate::{session::ZenohSessionFactory, TransportConfig};

    #[test]
    fn close_times_out_while_waiting_for_the_initial_state_lock() {
        let owner = SessionOwner::with_factory(
            TransportConfig::default(),
            Arc::new(ZenohSessionFactory::default()),
        )
        .unwrap();
        let inner = owner.shared.inner.lock().unwrap();
        let closing = owner.clone();
        let (send, receive) = mpsc::channel();
        let worker = thread::spawn(move || {
            send.send(closing.close(Some(Duration::from_millis(25))))
                .unwrap();
        });

        let result = receive.recv_timeout(Duration::from_secs(2));
        drop(inner);
        worker.join().unwrap();
        assert_eq!(result.unwrap(), Err(TransportError::Timeout));
        owner.close(Some(Duration::from_secs(2))).unwrap();
    }

    #[test]
    fn close_finishes_while_another_threads_reconfigure_hook_is_parked() {
        let owner = SessionOwner::with_factory(
            TransportConfig::default(),
            Arc::new(ZenohSessionFactory::default()),
        )
        .unwrap();
        let (entered, entered_rx) = mpsc::channel();
        let (release, release_rx) = mpsc::channel::<()>();
        let release_rx = std::sync::Mutex::new(release_rx);
        let _registration = owner.on_rebuild(Arc::new(move || {
            entered.send(()).unwrap();
            let _ = release_rx.lock().unwrap().recv();
        }));
        let rebuilding = owner.clone();
        let worker = thread::spawn(move || {
            rebuilding.reconfigure(TransportConfig::default())
        });
        entered_rx.recv_timeout(Duration::from_secs(5)).unwrap();

        let started = Instant::now();
        let result = owner.close(Some(Duration::from_secs(5)));
        release.send(()).unwrap();
        assert_eq!(worker.join().unwrap(), Err(TransportError::Closed));
        assert_eq!(result, Ok(()));
        assert!(
            started.elapsed() < Duration::from_secs(4),
            "close waited for the parked hook: {:?}",
            started.elapsed()
        );
        assert_eq!(owner.health().state, SessionState::Closed);
    }
}

#[cfg(test)]
mod holder_tests {
    use std::sync::mpsc::{channel, Sender};
    use std::sync::{Arc, Barrier};
    use std::thread;
    use std::time::{Duration, Instant};

    use super::*;
    use crate::recovery::tests::TestFactory;
    use crate::{LockRole, SessionState, TransportConfig};

    const WAIT: Duration = Duration::from_secs(5);

    struct Held {
        release: Sender<()>,
        held: Option<thread::JoinHandle<()>>,
    }

    impl Held {
        fn release(mut self) {
            self.release.send(()).unwrap();
            self.held.take().unwrap().join().unwrap();
        }
    }

    fn owner() -> SessionOwner {
        SessionOwner::with_factory(TransportConfig::default(), Arc::new(TestFactory)).unwrap()
    }

    fn hold_the_lock(owner: &SessionOwner, name: &str) -> Held {
        let (release, released) = channel::<()>();
        let held = owner.clone();
        let (entered, entered_rx) = channel::<()>();
        let worker = thread::Builder::new()
            .name(name.to_owned())
            .spawn(move || {
                let inner = held.shared.inner.lock().unwrap();
                entered.send(()).unwrap();
                let _ = released.recv();
                drop(inner);
            })
            .unwrap();
        entered_rx.recv_timeout(WAIT).unwrap();
        Held {
            release,
            held: Some(worker),
        }
    }

    fn wait_until(what: &str, condition: impl Fn() -> bool) {
        let end = Instant::now() + WAIT;
        while !condition() {
            assert!(Instant::now() < end, "{what} was not reached in time");
            thread::sleep(Duration::from_millis(1));
        }
    }

    #[test]
    fn another_thread_holding_the_lock_is_named_until_it_releases() {
        let owner = owner();
        assert_eq!(owner.lock_holder(), None);
        let held = hold_the_lock(&owner, "lock-holder-a");

        let holder = owner
            .lock_holder()
            .expect("the holder of the lock is reported while it is held");
        assert_eq!(holder.thread, "lock-holder-a");
        assert_eq!(holder.role, LockRole::Lock);
        assert_eq!(holder.python_thread, None);
        let site = holder.acquired_at.expect("the acquire is located").to_string();
        assert!(site.contains("recovery/close.rs:"), "acquired at {site}");
        assert_eq!(
            owner.lock_holder(),
            Some(holder.clone()),
            "two readings agree while nothing changes"
        );
        thread::sleep(Duration::from_millis(40));
        let later = owner.lock_holder().unwrap();
        assert_eq!(later.since, holder.since);
        assert!(later.since.elapsed() >= Duration::from_millis(40));

        held.release();
        assert_eq!(owner.lock_holder(), None);
        owner.close(Some(WAIT)).unwrap();
    }

    #[test]
    fn a_thread_waiting_on_the_condition_variable_is_not_the_holder() {
        let owner = owner();
        let query = owner.accept_query();
        let closing = owner.clone();
        let closer = thread::Builder::new()
            .name("closer-b".to_owned())
            .spawn(move || closing.close(Some(WAIT)))
            .unwrap();

        wait_until("the closer reaching its query wait", || {
            owner.shared.inner.wait_count() > 0
        });
        assert!(!closer.is_finished(), "the closer is still waiting");
        assert!(
            owner.shared.inner.try_lock_untracked(),
            "the waiting closer released the lock, observed without touching the record"
        );
        assert_eq!(
            owner.lock_holder(),
            None,
            "a closer waiting for its queries is not holding the lock"
        );

        drop(query);
        closer.join().unwrap().unwrap();
        assert_eq!(owner.lock_holder(), None);
        assert_eq!(owner.health().state, SessionState::Closed);
    }

    #[test]
    fn a_panic_while_holding_the_lock_clears_the_record() {
        let owner = owner();
        let panicking = owner.clone();
        let worker = thread::spawn(move || {
            let _inner = panicking.shared.inner.lock().unwrap();
            panic!("inject a panic while holding the lock");
        });

        assert!(worker.join().is_err());
        assert_eq!(owner.lock_holder(), None, "an unwinding holder is forgotten");
        assert_eq!(owner.health().state, SessionState::Open);
        owner.close(Some(WAIT)).unwrap();
    }

    #[test]
    fn a_rebuild_in_progress_is_reported_when_nobody_holds_the_lock() {
        let owner = owner();
        assert_eq!(owner.lock_holder(), None);
        let rebuilding = owner.clone();
        let in_hook = Arc::new(Barrier::new(2));
        let finish = Arc::new(Barrier::new(2));
        let (reach_hook, leave_hook) = (Arc::clone(&in_hook), Arc::clone(&finish));
        owner.set_before_install_hook(Arc::new(move || {
            reach_hook.wait();
            leave_hook.wait();
        }));
        let worker = thread::Builder::new()
            .name("rebuilder-c".to_owned())
            .spawn(move || rebuilding.reconfigure(TransportConfig::default()).unwrap())
            .unwrap();
        in_hook.wait();

        let holder = owner
            .lock_holder()
            .expect("a rebuild in progress is reported");
        assert_eq!(holder.thread, "rebuilder-c");
        assert_eq!(holder.role, LockRole::Rebuild);
        assert!(
            owner.shared.inner.try_lock().is_ok(),
            "a rebuild holds the lock only while it reads or writes state"
        );
        assert_eq!(owner.lock_holder(), Some(holder));
        assert_eq!(owner.health().state, SessionState::Rebuilding);

        finish.wait();
        worker.join().unwrap();
        assert_eq!(owner.lock_holder(), None);
        owner.close(Some(WAIT)).unwrap();
    }
}

#[cfg(test)]
mod close_event_tests {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    use super::*;
    use crate::{Session, SessionFactory, TransportConfig, TransportEvent};

    struct FlakySession {
        closes: AtomicUsize,
    }

    impl Session for FlakySession {
        fn close(&self, _deadline: Option<Duration>) -> TransportResult<()> {
            if self.closes.fetch_add(1, Ordering::SeqCst) == 0 {
                Err(TransportError::Timeout)
            } else {
                Ok(())
            }
        }
    }

    struct FlakyFactory;

    impl SessionFactory for FlakyFactory {
        fn open(&self, _config: &TransportConfig) -> TransportResult<Arc<dyn Session>> {
            Ok(Arc::new(FlakySession {
                closes: AtomicUsize::new(0),
            }))
        }

        fn close(
            &self,
            session: Arc<dyn Session>,
            deadline: Option<Duration>,
        ) -> TransportResult<()> {
            session.close(deadline)
        }
    }

    #[test]
    fn closed_is_reported_once_and_only_after_a_successful_native_close() {
        let owner =
            SessionOwner::with_factory(TransportConfig::default(), Arc::new(FlakyFactory)).unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let sink_seen = Arc::clone(&seen);
        owner.set_event_sink(Arc::new(move |event| {
            if let TransportEvent::Diagnostic { name, .. } = event {
                if name == "zenoh.session.closed" {
                    sink_seen.lock().unwrap().push(name);
                }
            }
        }));
        assert!(
            owner.close(Some(Duration::from_millis(50))).is_err(),
            "the injected native close failure is reported"
        );
        assert!(
            seen.lock().unwrap().is_empty(),
            "a failed native close queues no closed event: {:?}",
            seen.lock().unwrap()
        );
        owner.close(Some(Duration::from_secs(5))).unwrap();
        let diagnostics = Arc::clone(owner.diagnostics());
        diagnostics.stop(Instant::now() + Duration::from_secs(5));
        assert_eq!(
            seen.lock().unwrap().as_slice(),
            ["zenoh.session.closed"],
            "the retry reports the same session exactly once"
        );
    }
}
